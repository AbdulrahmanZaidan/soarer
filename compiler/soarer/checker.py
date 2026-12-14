"""Semantic analysis for Soarer: name resolution, type inference and checking,
monomorphization of generic tasks, closure capture analysis, error-propagation
analysis and memory-safety checks.

The checker annotates (copies of) the AST in place.  Generic tasks — including
tasks with untyped parameters — are instantiated once per distinct set of
argument types and each instance gets its own deep copy of the body.
"""
from __future__ import annotations

import copy
import math
from contextlib import contextmanager

from . import syntax as A
from .diagnostics import CompileError, Reporter, did_you_mean
from .symbols import AliasInfo, FnInst, ModuleInfo, ModuleRef, OverloadSet, Scope, Var
from .typesys import (
    BOOL, CHAR, CSTR, ERR, F32, FLOAT, I8, I16, I32, INT, NEVER, PRIM_NAMES, STR, U8, U16, U32, U64, VOID,
    ArrayT, ChannelT, ErrorT, FuncT, FutureT, GenT, WeakT, ListT, MapT, NominalT, OptT, Prim, PtrT, RangeT, SetT,
    StrT, TupleT, TypeInfo, TypeVar, UnionT, ViewT, VecT, vec_type, vec_name_too_wide, has_tvars, int_range, is_enum, is_float, is_int,
    is_numeric, is_object, is_shape, resolve, zonk,
)

BUILTIN_TRAITS = {"Number", "Integer", "Float", "Comparable", "Hashable", "Printable", "Copy", "Any"}
BUILTIN_FUNCS = {"len", "str", "int", "float", "char", "typeof", "spawn", "panic", "assert", "exit",
                 "channel", "i8", "i16", "i32", "i64", "u8", "u16", "u32", "u64", "f32", "f64", "byte",
                 "unreachable", "mutex", "atomic", "wait_all"}
MUTATING_METHODS = {"push", "pop", "insert", "remove", "clear", "extend", "reverse", "add", "set", "sort",
                    "swap", "resize", "reserve", "fill"}


def _decl_key(decl):
    return id(decl)


# Constant folding works on what the runtime computes: 64-bit integers and IEEE doubles.
# An integer result that does not fit in an i64 is not a constant (the generated code then
# computes it, with the usual overflow check), and neither is anything the runtime would
# compute differently, such as a shift by 64 or more.  Integer literals up to the u64 maximum
# are still constants as they are written.
I64_MIN, I64_MAX = -(1 << 63), (1 << 63) - 1


def _fits_i64(v):
    return v if I64_MIN <= v <= I64_MAX else None


def _const_int_binary(op, a, b):
    if op in ("==", "!=", "<", ">", "<=", ">="):
        return {"==": a == b, "!=": a != b, "<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]
    if _fits_i64(a) is None or _fits_i64(b) is None:
        return None
    if op in ("/", "%"):
        if b == 0:
            return None
        q = abs(a) // abs(b)
        if (a < 0) != (b < 0):
            q = -q
        return _fits_i64(q if op == "/" else a - b * q)  # truncating, like the generated code
    if op in ("<<", ">>"):
        if not 0 <= b < 64:
            return None
        return _fits_i64(a << b) if op == "<<" else a >> b
    if op == "**":
        if b < 0 or b > 64 and a not in (-1, 0, 1):
            return None
        return _fits_i64(a ** b)
    f = {"+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b,
         "&": lambda: a & b, "|": lambda: a | b, "^": lambda: a ^ b}.get(op)
    return _fits_i64(f()) if f else None


def _const_float_binary(op, a, b):
    if op in ("==", "!=", "<", ">", "<=", ">="):
        return {"==": a == b, "!=": a != b, "<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]
    if op in ("/", "%") and b == 0:
        return None
    if op == "**":
        r = a ** b
        return r if isinstance(r, float) else None  # a negative base with a fractional power
    f = {"+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b, "/": lambda: a / b,
         "%": lambda: math.fmod(a, b)}.get(op)
    return f() if f else None


class Checker:
    def __init__(self, reporter: Reporter, target_os="macos", debug=True):
        self.r = reporter
        self.modules: dict[str, ModuleInfo] = {}
        self.instances = {}
        self.all_fns: list[FnInst] = []
        self.lambdas: list[FnInst] = []
        self.lit_tvars = []
        self.trail = []
        self.fn: FnInst | None = None
        self.scope: Scope | None = None
        self.module: ModuleInfo | None = None
        self.error_type = None
        self.virtual = {}  # TypeInfo id -> {method name: True}, in the order they were found
        self.vimpls = {}  # (class key, name) -> FnInst, or None when there is none
        self.trait_impls = {}  # (class key, trait key) -> (cls, trait, [FnInst])
        self.classes = {}  # key -> NominalT (objects that are constructed / referenced)
        self.nominals = []  # all instantiated NominalT
        self.target_os = target_os
        self.debug = debug
        self.main_fn = None
        self.init_fns = []
        self.globals: list[Var] = []
        self.unresolved_check = []  # (Var or node, what)
        self.unresolved_show = []   # (type, span) of each value `show` prints
        self.const_strings = set()
        self.foreign_libs = set()
        self.generic_depth = 0

    # ================================================================ helpers
    def error(self, msg, span, help=None, notes=None):
        self.r.error(msg, span, help=help, notes=notes)

    def warn(self, msg, span, help=None, code=None):
        self.r.warning(msg, span, help=help, code=code)

    @contextmanager
    def ctx(self, fn, scope, module):
        saved = (self.fn, self.scope, self.module, self.lit_tvars)
        self.fn, self.scope, self.module = fn, scope, module
        self.lit_tvars = []
        try:
            yield
        finally:
            self.default_lits()
            self.fn, self.scope, self.module, self.lit_tvars = saved

    def lit_tv(self, kind, span):
        tv = TypeVar(kind, span)
        self.lit_tvars.append(tv)
        return tv

    def default_lits(self):
        for tv in self.lit_tvars:
            r = resolve(tv)
            if isinstance(r, TypeVar) and r.kind is not None:
                r.ref = INT if r.kind == "int" else FLOAT
        self.lit_tvars = []

    def default_type(self, t):
        """Default literal type variables inside t (used when binding variables)."""
        r = resolve(t)
        if isinstance(r, TypeVar):
            if r.kind is not None:
                r.ref = INT if r.kind == "int" else FLOAT
            return
        for c in r.children():
            self.default_type(c)

    # ================================================================ unify
    def bind(self, tv: TypeVar, t) -> bool:
        if isinstance(t, TypeVar):
            if tv.kind or t.kind:
                kinds = {tv.kind, t.kind} - {None}
                newk = "float" if "float" in kinds else "int"
                self.trail.append(("kind", t, t.kind))
                t.kind = newk
            self.trail.append(("ref", tv, tv.ref))
            tv.ref = t
            return True
        if tv.kind == "int" and not (isinstance(t, Prim) and t.is_numeric):
            return False
        if tv.kind == "float" and not (isinstance(t, Prim) and t.is_float):
            return False
        if self.occurs(tv, t):
            return False
        self.trail.append(("ref", tv, tv.ref))
        tv.ref = t
        return True

    def occurs(self, tv, t):
        t = resolve(t)
        if t is tv:
            return True
        return any(self.occurs(tv, c) for c in t.children())

    def unify(self, a, b) -> bool:
        a, b = resolve(a), resolve(b)
        if a is b:
            return True
        if isinstance(a, ErrorT) or isinstance(b, ErrorT):
            return True
        if isinstance(a, TypeVar):
            return self.bind(a, b)
        if isinstance(b, TypeVar):
            return self.bind(b, a)
        if type(a) is not type(b):
            return False
        if isinstance(a, Prim):
            return a.name == b.name
        if isinstance(a, StrT):
            return True
        if isinstance(a, (ListT, SetT, RangeT, ViewT)):
            return self.unify(a.elem, b.elem)
        if isinstance(a, (OptT, FutureT, ChannelT, GenT, WeakT)):
            return self.unify(a.inner, b.inner)
        if isinstance(a, PtrT):
            return self.unify(a.pointee, b.pointee)
        if isinstance(a, MapT):
            return self.unify(a.k, b.k) and self.unify(a.v, b.v)
        if isinstance(a, ArrayT):
            return a.n == b.n and self.unify(a.elem, b.elem)
        if isinstance(a, VecT):
            return a.key() == b.key()
        if isinstance(a, TupleT):
            return len(a.elems) == len(b.elems) and all(self.unify(x, y) for x, y in zip(a.elems, b.elems))
        if isinstance(a, FuncT):
            return len(a.params) == len(b.params) and all(self.unify(x, y) for x, y in zip(a.params, b.params)) \
                and self.unify(a.ret, b.ret)
        if isinstance(a, UnionT):
            return a.key() == b.key()
        if isinstance(a, NominalT):
            return a.info is b.info and len(a.args) == len(b.args) and \
                all(self.unify(x, y) for x, y in zip(a.args, b.args))
        return False

    def undo_to(self, mark):
        while len(self.trail) > mark:
            kind, tv, old = self.trail.pop()
            if kind == "ref":
                tv.ref = old
            else:
                tv.kind = old

    def try_unify(self, a, b) -> bool:
        mark = len(self.trail)
        if self.unify(a, b):
            return True
        self.undo_to(mark)
        return False

    # ================================================================ conversions
    def conversion(self, src, dst, foreign=False):
        """Return a list of conversion steps [(kind, type)] or None.  May bind tvars."""
        src, dst = resolve(src), resolve(dst)
        if isinstance(src, ErrorT) or isinstance(dst, ErrorT) or src is NEVER:
            return []
        if isinstance(dst, OptT) and not isinstance(src, (OptT, TypeVar)):
            inner = self.conversion(src, dst.inner, foreign)
            if inner is not None:
                return inner + [("opt", dst)]
            return None
        if self.try_unify(src, dst):
            return []
        if isinstance(src, TypeVar) and src.kind in ("int", "float") and isinstance(dst, UnionT):
            # a number literal stored into a union picks the first numeric option that fits
            for o in dst.options:
                if self.try_unify(src, o):
                    return [("union", dst)]
            return None
        if isinstance(src, TypeVar) or isinstance(dst, TypeVar):
            return None
        if isinstance(src, Prim) and isinstance(dst, Prim) and self.widens(src, dst):
            return [("num", dst)]
        if isinstance(src, OptT) and isinstance(dst, OptT):
            # empty literal of unknown inner type already unified above
            return None
        if isinstance(src, NominalT) and isinstance(dst, NominalT):
            if src.info.kind == "object" and dst.info.kind == "object":
                self.ensure_fields(src)
                if src.is_subclass_of(dst):
                    return [("upcast", dst)]
            if src.info.kind == "object" and dst.info.kind == "trait" and self.implements(src, dst):
                self.record_trait_impl(src, dst)
                return [("trait", dst)]
        if isinstance(dst, WeakT) and isinstance(src, NominalT) and src.info.kind == "object":
            di = resolve(dst.inner)
            if self.try_unify(src, di):
                return [("weak", dst)]
            if isinstance(di, NominalT) and di.info.kind == "object":
                self.ensure_fields(src)
                if src.is_subclass_of(di):
                    return [("weak", dst)]
        if isinstance(src, StrT) and dst is CSTR:
            return [("cstr", dst)]
        if isinstance(src, ListT) and isinstance(dst, ViewT) and self.try_unify(src.elem, dst.elem):
            return [("view", dst)]
        if isinstance(src, PtrT) and isinstance(dst, PtrT):
            if resolve(dst.pointee) is VOID or resolve(src.pointee) is VOID and foreign:
                return [("ptrcast", dst)]
        if isinstance(src, UnionT) is False and isinstance(dst, UnionT):
            for o in dst.options:
                if self.try_unify(src, o):
                    return [("union", dst)]
            for o in dst.options:
                c = self.conversion(src, o, foreign)
                if c is not None:
                    return c + [("union", dst)]
        return None

    def widens(self, s: Prim, d: Prim) -> bool:
        if s.kind == "int" and d.kind == "int":
            return d.bits >= s.bits
        if s.kind == "uint" and d.kind == "uint":
            return d.bits >= s.bits
        if s.kind == "uint" and d.kind == "int":
            return d.bits > s.bits
        if s.kind in ("int", "uint") and d.kind == "float":
            return True
        if s.kind == "float" and d.kind == "float":
            return d.bits >= s.bits
        return False

    def can_coerce(self, src, dst) -> bool:
        mark = len(self.trail)
        ok = self.conversion(src, dst) is not None
        self.undo_to(mark)
        return ok

    def coerce(self, e: A.Expr, dst, what="value", foreign=False):
        steps = self.conversion(e.ty, dst, foreign)
        if steps is None:
            self.mismatch(e, dst, what)
            return e
        for kind, t in steps:
            c = A.Convert(e.span, e, kind)
            c.ty = t
            e = c
        return e

    def mismatch(self, e, dst, what="value"):
        src = resolve(e.ty)
        dst = resolve(dst)
        if isinstance(src, ErrorT) or isinstance(dst, ErrorT):
            return
        help = None
        if dst is STR and isinstance(src, Prim):
            help = 'convert it with `str(...)` or use interpolation: "${...}"'
        elif isinstance(dst, Prim) and dst.is_int and isinstance(src, Prim) and src.is_float:
            help = "convert explicitly with `as`, e.g. `x as int` (truncates toward zero)"
        elif isinstance(dst, Prim) and isinstance(src, Prim) and src.is_numeric and dst.is_numeric:
            help = f"this conversion may lose information; convert explicitly with `as {dst}`"
        elif isinstance(src, OptT) and self.can_coerce(src.inner, dst):
            help = "this value may be `empty`; provide a fallback with `?? value` or check `when x is not empty`"
        elif isinstance(dst, Prim) and dst.is_numeric and src is STR:
            help = "parse text into a number with `int(text)` or `float(text)`"
        elif isinstance(src, TypeVar):
            help = "add a type annotation so the type can be inferred"
        self.error(f"type mismatch: expected `{dst}` but this {what} is `{src}`", e.span, help=help)

    # ================================================================ modules
    def lookup_symbol(self, name, module=None):
        module = module or self.module
        s = module.symbols.get(name)
        if s is not None:
            return s
        found = None
        for m in module.imports:
            s = m.symbols.get(name)
            if s is not None and not name.startswith("_") and not isinstance(s, ModuleRef):
                if found is None:
                    found = s
                elif found is not s:
                    if isinstance(found, OverloadSet) and isinstance(s, OverloadSet):
                        merged = OverloadSet(name)
                        merged.decls = found.decls + [d for d in s.decls if d not in found.decls]
                        found = merged
        return found

    def visible_names(self):
        names = set()
        s = self.scope
        while s is not None:
            names.update(s.vars.keys())
            s = s.parent
        names.update(self.module.symbols.keys())
        for m in self.module.imports:
            names.update(k for k in m.symbols.keys() if not k.startswith("_"))
        names.update(BUILTIN_FUNCS)
        return sorted(names)  # sorted: ties in did_you_mean then go the same way every run

    def collect(self, mod: ModuleInfo):
        self.module = mod
        mod.top = []
        for s in mod.ast.body:
            self.collect_stmt(mod, s)

    def define(self, mod, name, sym, span):
        old = mod.symbols.get(name)
        if old is not None:
            if isinstance(old, OverloadSet) and isinstance(sym, OverloadSet):
                return
            self.error(f"`{name}` is already defined in this module", span)
            return
        mod.symbols[name] = sym

    def collect_stmt(self, mod, s):
        if isinstance(s, A.FuncDecl):
            s.module = mod
            if self.skip_by_attr(s.attrs):
                return
            os_ = mod.symbols.get(s.name)
            if not isinstance(os_, OverloadSet):
                os_ = OverloadSet(s.name)
                self.define(mod, s.name, os_, s.name_span)
            os_.decls.append(s)
        elif isinstance(s, A.ForeignBlock):
            if self.skip_by_attr(s.attrs):
                return
            if s.lib:
                self.foreign_libs.add(s.lib)
            for f in s.funcs:
                f.foreign_lib = s.lib or ""
                self.collect_stmt(mod, f)
        elif isinstance(s, (A.TypeDecl, A.EnumDecl)):
            s.module = mod
            if self.skip_by_attr(s.attrs):
                return
            kind = s.kind if isinstance(s, A.TypeDecl) else "enum"
            info = TypeInfo(kind, s.name, s, mod)
            for m in s.methods:
                m.module = mod
                m.owner = s
                info.methods.setdefault(m.name, []).append(m)
            if isinstance(s, A.TypeDecl):
                info.type_params = [tp.name for tp in s.type_params]
                info.subs = []
                info.base_info = None
                info.attrs = {a.name: a for a in s.attrs}
            self.define(mod, s.name, info, s.name_span)
        elif isinstance(s, A.AliasDecl):
            s.module = mod
            self.define(mod, s.name, AliasInfo(s, mod), s.span)
        elif isinstance(s, A.UseDecl):
            pass  # linked by the driver
        else:
            mod.top.append(s)

    def skip_by_attr(self, attrs):
        for a in attrs:
            if a.name == "on":
                oses = [x.value for x in a.args if isinstance(x, A.StrLit)]
                if self.target_os not in oses:
                    return True
        return False

    def link_classes(self):
        for mod in self.modules.values():
            for name, info in mod.symbols.items():
                if isinstance(info, TypeInfo) and info.kind == "object" and info.module is mod:
                    for b in info.decl.bases[:1]:
                        if isinstance(b, A.TName):
                            bm = mod if b.module is None else self.modules.get(b.module, mod)
                            bi = self.lookup_symbol(b.name, bm)
                            if isinstance(bi, TypeInfo) and bi.kind == "object":
                                info.base_info = bi
                                bi.subs.append(info)

    # ================================================================ type resolution
    def std_hint(self, name):
        """If `name` is defined in a standard-library module that is not imported, say so."""
        mod = getattr(self, "std_index", {}).get(name)
        if mod is None or mod == self.module.name or any(m.name == mod for m in self.module.imports):
            return None
        return f"`{name}` is in the `{mod}` module; add `use {mod}` at the top of the file"

    def cur_subst(self):
        """Type parameters visible in the task being checked (lambdas see their parents')."""
        out = {}
        f = self.fn
        chain = []
        while f is not None:
            chain.append(f)
            f = f.parent
        for f in reversed(chain):
            if f.owner is not None and getattr(f.owner, "subst", None):
                out.update(f.owner.subst)
            if f.subst:
                out.update({k: v for k, v in f.subst.items() if not k.startswith("$")})
        return out

    def resolve_type(self, te, subst=None, module=None) -> object:
        module = module or self.module
        if not subst:
            subst = self.cur_subst() if self.fn is not None else {}
        if te is None:
            return ERR
        if isinstance(te, A.TName):
            if te.module is None:
                if te.name in subst and not te.args:
                    return subst[te.name]
                if te.name in PRIM_NAMES and not te.args:
                    return PRIM_NAMES[te.name]
                vt = vec_type(te.name) if not te.args else None
                if vt is not None:
                    return vt
                if vec_name_too_wide(te.name):
                    self.error(f"`{te.name}` is wider than 128 bits, the widest vector Soarer has", te.span,
                               help="vectors are at most 128 bits (f32x4, f64x2, i32x4, u8x16 ...); "
                                    "use two of them for wider data")
                    return ERR
                if te.name == "str":
                    return STR
                builtin_generic = {"view": ViewT, "Future": FutureT, "Channel": ChannelT, "Generator": GenT,
                                   "Weak": WeakT}
                if te.name in builtin_generic:
                    if len(te.args) != 1:
                        self.error(f"`{te.name}` takes one type argument, e.g. `{te.name}<int>`", te.span)
                        return ERR
                    inner = self.resolve_type(te.args[0], subst, module)
                    if te.name == "Weak":
                        ri = resolve(inner)
                        if not (isinstance(ri, NominalT) and ri.info.kind == "object") and \
                                not isinstance(ri, (ErrorT, TypeVar)):
                            self.error(f"`Weak` refers to objects; `{ri}` is not an object type", te.args[0].span,
                                       help="shapes, numbers and other values are copied, so they need no weak "
                                            "reference")
                            return ERR
                    return builtin_generic[te.name](inner)
                if te.name == "rawptr":
                    return PtrT(VOID)
                sym = self.lookup_symbol(te.name, module)
            else:
                m = self.lookup_symbol(te.module, module)
                if not isinstance(m, ModuleRef):
                    self.error(f"unknown module `{te.module}`", te.span)
                    return ERR
                sym = m.mod.symbols.get(te.name)
            if isinstance(sym, TypeInfo):
                args = [self.resolve_type(a, subst, module) for a in te.args]
                if len(args) != len(sym.type_params):
                    if sym.type_params and not args:
                        self.error(f"`{sym.name}` needs type arguments: `{sym.name}<{', '.join(sym.type_params)}>`",
                                   te.span)
                    else:
                        self.error(f"`{sym.name}` takes {len(sym.type_params)} type argument(s) but {len(args)} were given",
                                   te.span)
                    return ERR
                return self.nominal(sym, args)
            if isinstance(sym, AliasInfo):
                d = sym.decl
                args = [self.resolve_type(a, subst, module) for a in te.args]
                sub2 = dict(zip([tp.name for tp in d.type_params], args))
                return self.resolve_type(d.target, sub2, sym.module)
            if te.name in BUILTIN_TRAITS:
                self.error(f"`{te.name}` is a constraint and can only be used to bound type parameters",
                           te.span, help=f"write `task f<T: {te.name}>(x: T)`")
                return ERR
            sugg = did_you_mean(te.name, list(PRIM_NAMES) + ["str"] +
                                [k for k, v in module.symbols.items() if isinstance(v, (TypeInfo, AliasInfo))] +
                                [k for m in module.imports for k, v in m.symbols.items()
                                 if isinstance(v, (TypeInfo, AliasInfo))])
            hint = {"string": "str", "String": "str", "boolean": "bool", "Bool": "bool", "Int": "int",
                    "integer": "int", "double": "float", "Float": "float", "long": "int", "number": "float"}
            help = f"did you mean `{hint.get(te.name) or sugg}`?" if (hint.get(te.name) or sugg) else None
            help = self.std_hint(te.name) or help
            self.error(f"unknown type `{te.name}`", te.span, help=help)
            return ERR
        if isinstance(te, A.TList):
            return ListT(self.resolve_type(te.elem, subst, module))
        if isinstance(te, A.TArray):
            n = self.const_eval(te.size)
            if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= I64_MAX:
                self.error("array size must be a non-negative constant integer", te.size.span)
                n = 0
            return ArrayT(self.resolve_type(te.elem, subst, module), n)
        if isinstance(te, A.TMap):
            k = self.resolve_type(te.key, subst, module)
            self.check_hashable(k, te.key.span)
            return MapT(k, self.resolve_type(te.val, subst, module))
        if isinstance(te, A.TSet):
            k = self.resolve_type(te.elem, subst, module)
            self.check_hashable(k, te.elem.span)
            return SetT(k)
        if isinstance(te, A.TTuple):
            return TupleT([self.resolve_type(e, subst, module) for e in te.elems])
        if isinstance(te, A.TOptional):
            inner = self.resolve_type(te.inner, subst, module)
            if isinstance(resolve(inner), OptT):
                return inner
            return OptT(inner)
        if isinstance(te, A.TPtr):
            return PtrT(self.resolve_type(te.pointee, subst, module))
        if isinstance(te, A.TFunc):
            ps = [self.resolve_type(p, subst, module) for p in te.params]
            ret = self.resolve_type(te.ret, subst, module) if te.ret else VOID
            return FuncT(ps, ret)
        if isinstance(te, A.TUnion):
            opts = []
            for o in te.options:
                t = self.resolve_type(o, subst, module)
                if t not in opts:
                    opts.append(t)
            if len(opts) == 1:
                return opts[0]
            return UnionT(opts)
        self.error("unsupported type syntax", te.span)
        return ERR

    def check_hashable(self, t, span):
        t = resolve(t)
        if isinstance(t, (Prim, StrT)) and t is not VOID or is_enum(t) and not t.info.has_payload \
                or isinstance(t, (TypeVar, ErrorT)):
            return
        self.error(f"`{t}` cannot be used as a map key or set element", span,
                   help="keys must be integers, floats, chars, bools, strings or plain enumerations")

    def nominal(self, info: TypeInfo, args) -> NominalT:
        key = tuple(a.key() if not has_tvars(a) else ("tv", id(a)) for a in args)
        nt = info.instances.get(key)
        if nt is None:
            nt = NominalT(info, args)
            if not any(has_tvars(a) for a in args):
                info.instances[key] = nt
                self.nominals.append(nt)
        return nt

    def ensure_fields(self, nt: NominalT):
        if nt.resolved:
            return
        nt.resolved = True
        info = nt.info
        subst = dict(zip(info.type_params, nt.args))
        nt.subst = subst
        nt.fields = []
        nt.field_defaults = []
        if info.kind == "enum":
            self.ensure_enum(nt)
            return
        decl = info.decl
        if any(has_tvars(a) for a in nt.args):
            return
        for i, b in enumerate(decl.bases):
            bt = resolve(self.resolve_type(b, subst, info.module))
            if not isinstance(bt, NominalT):
                continue
            if bt.info.kind == "object":
                if info.kind != "object" or i != 0:
                    self.error("only objects can inherit from an object, and the base must be listed first", b.span)
                    continue
                if bt.info is info or self.inherits_info(bt.info, info):
                    self.error("an object cannot inherit from itself", b.span)
                    continue
                self.ensure_fields(bt)
                nt.base = bt
                bt.subclasses.append(nt)
                nt.fields.extend(bt.fields)
                nt.field_defaults.extend(bt.field_defaults)
            elif bt.info.kind == "trait":
                nt.traits.append(bt)
            else:
                self.error(f"`{bt}` is a {bt.info.kind}; only objects and traits can be listed after `from`", b.span)
        new_fn = FnInst(None, f"{nt}.<defaults>", info.module)
        new_fn.kind = "new"
        new_fn.owner = nt
        nt.new_fn = new_fn
        if info.kind == "trait":
            return
        if info.kind == "shape":
            nt._resolving = True
        scope = Scope(info.module.scope, "fn", fn=new_fn)
        for f in decl.fields:
            if any(f.name == x[0] for x in nt.fields):
                self.error(f"field `{f.name}` is already defined (possibly in a base object)", f.span)
                continue
            ty = self.resolve_type(f.type, subst, info.module) if f.type else None
            dflt = None
            if f.default is not None:
                dflt = copy.deepcopy(f.default)
                with self.ctx(new_fn, scope, info.module):
                    self.check_expr(dflt, ty)
                    if ty is None:
                        self.default_type(dflt.ty)
                        ty = dflt.ty
                        if isinstance(resolve(ty), OptT) and has_tvars(ty):
                            self.error(f"cannot infer the type of field `{f.name}`", f.span,
                                       help=f"annotate it, e.g. `{f.name}: Player? = empty`")
                    else:
                        dflt = self.coerce(dflt, ty, "default value")
            if info.kind == "shape" and isinstance(resolve(ty), NominalT) and resolve(ty).info is info:
                self.error(f"shape `{info.name}` cannot contain itself by value", f.span,
                           help="use an object (reference type) or a list for recursive data")
                ty = ERR
            nt.fields.append((f.name, ty, dflt, f.fixed))
            nt.field_defaults.append(dflt)
        nt._resolving = False

    def inherits_info(self, a, b):
        while a is not None:
            if a is b:
                return True
            a = getattr(a, "base_info", None)
        return False

    def ensure_enum(self, nt):
        info = nt.info
        decl = info.decl
        if getattr(info, "_enum_done", False):
            nt.variant_fields = info.variant_fields
            return
        info._enum_done = True
        if decl.base is not None:
            bt = self.resolve_type(decl.base, {}, info.module)
            if isinstance(bt, Prim) and bt.is_int:
                info.base_int = bt
            else:
                self.error("the underlying type of a `choices` must be an integer type", decl.base.span)
        nxt = 0
        seen = {}
        info.variants = []
        info.variant_fields = []
        for v in decl.variants:
            if v.name in seen:
                self.error(f"choice `{v.name}` is defined twice", v.span)
            val = nxt
            if v.value is not None:
                c = self.const_eval(v.value)
                if not isinstance(c, int) or isinstance(c, bool):
                    self.error("choice values must be constant integers", v.value.span)
                else:
                    val = c
            lo, hi = int_range(info.base_int)
            if not lo <= val <= hi:
                self.error(f"choice `{v.name}` has the value {val}, which does not fit in `{info.base_int}` "
                           f"(range {lo} to {hi})", v.value.span if v.value is not None else v.span)
            seen[v.name] = val
            nxt = val + 1
            fields = None
            if v.fields is not None:
                info.has_payload = True
                fields = []
                for p in v.fields:
                    if p.type is None:
                        self.error(f"payload field `{p.name}` needs a type", p.span)
                        fields.append((p.name, ERR))
                    else:
                        fields.append((p.name, self.resolve_type(p.type, {}, info.module)))
            info.variants.append((v.name, val, fields))
            info.variant_fields.append(fields)
        nt.variant_fields = info.variant_fields

    def implements(self, t: NominalT, trait: NominalT) -> bool:
        self.ensure_fields(t)
        c = t
        while c is not None:
            for tr in c.traits:
                if tr == trait or self.implements(tr, trait) if isinstance(tr, NominalT) and tr.info.kind == "trait" and tr != trait else tr == trait:
                    return True
            c = c.base
        return False

    def satisfies(self, t, bound) -> bool:
        t = resolve(t)
        if isinstance(bound, str):
            if bound == "Any":
                return True
            if bound == "Number":
                return is_numeric(t)
            if bound == "Integer":
                return is_int(t)
            if bound == "Float":
                return is_float(t)
            if bound == "Comparable":
                return is_numeric(t) or t is STR or t is CHAR or (isinstance(t, NominalT) and
                                                                    bool(self.find_method(t, "op<")))
            if bound == "Hashable":
                return isinstance(t, (Prim, StrT)) or is_enum(t)
            if bound in ("Printable", "Copy"):
                return True
            return False
        if isinstance(t, NominalT):
            return self.implements(t, bound)
        return False

    # ================================================================ methods
    def find_method(self, nt: NominalT, name):
        """Return list[(FuncDecl, owner NominalT)] for name, searching base classes and trait defaults."""
        self.ensure_fields(nt)
        c = nt
        while c is not None:
            ds = c.info.methods.get(name)
            if ds:
                return [(d, c) for d in ds]
            c = c.base
        # trait default methods
        c = nt
        while c is not None:
            for tr in c.traits:
                ds = tr.info.methods.get(name)
                if ds:
                    with_body = [(d, nt) for d in ds if d.body is not None]
                    if with_body:
                        return with_body
                    if nt.info.kind == "trait":
                        return [(d, tr) for d in ds]
                for sub in tr.traits if tr.resolved else []:
                    ds = sub.info.methods.get(name)
                    if ds:
                        return [(d, nt) for d in ds if d.body is not None] or []
            c = c.base
        if nt.info.kind == "trait":
            self.ensure_fields(nt)
            for tr in nt.traits:
                r = self.find_method(tr, name)
                if r:
                    return r
        return []

    def all_method_names(self, nt):
        names = set()
        c = nt
        while c is not None:
            names.update(c.info.methods.keys())
            for tr in c.traits:
                names.update(tr.info.methods.keys())
            c = c.base
        return sorted(names)

    def is_virtual(self, nt: NominalT, name) -> bool:
        """True if some subclass of nt's class overrides `name`."""
        if nt.info.kind != "object":
            return False
        def overridden(info):
            for s in info.subs:
                if name in s.methods or overridden(s):
                    return True
            return False
        return overridden(nt.info)

    def record_virtual(self, nt: NominalT, name, sig_types):
        """Instantiate every override reachable from nt so vtables can be filled."""
        root = nt
        while root.base is not None and self.find_method_in(root.base, name):
            root = root.base
        self.virtual.setdefault(root.info.id, {})[name] = True
        todo = [nt]
        while todo:
            c = todo.pop()
            self.ensure_fields(c)
            self.vtable_impl(c, name)
            for sub_info in c.info.subs:
                # instantiate subclass with same args where possible (non-generic subclasses)
                if sub_info.type_params:
                    continue
                st = self.nominal(sub_info, [])
                self.ensure_fields(st)
                todo.append(st)

    def find_method_in(self, nt, name):
        return nt.info.methods.get(name)

    def vtable_impl(self, cls: NominalT, name):
        key = (cls.key(), name)
        if key in self.vimpls:
            return self.vimpls[key]
        ms = self.find_method(cls, name)
        self.vimpls[key] = None  # remembered when it fails too, so finish_vtables comes to an end
        if not ms:
            return None
        decl, owner = ms[0]
        if any(p.type is None for p in decl.params) or decl.type_params:
            self.error(f"method `{name}` is overridden in a subclass, so its parameters need explicit types",
                       decl.name_span)
            return None
        fi = self.instantiate(decl, dict(owner.subst), owner)
        self.vimpls[key] = fi
        return fi

    def record_trait_impl(self, cls: NominalT, trait: NominalT):
        key = (cls.key(), trait.key())
        if key in self.trait_impls:
            return
        self.trait_impls[key] = (cls, trait, None)
        impls = []
        for name, req, owner_tr in self.trait_requirements(trait):
            ms = self.find_method(cls, name)
            if not ms:
                self.error(f"`{cls}` does not implement `{name}` required by trait `{trait}`", req.name_span)
                impls.append(None)
                continue
            decl, owner = ms[0]
            if any(p.type is None for p in decl.params) or decl.type_params:
                self.error(f"`{cls}.{name}` is used through trait `{trait}`, so its parameters need explicit types",
                           decl.name_span)
                impls.append(None)
                continue
            impls.append(self.instantiate(decl, dict(owner.subst), owner))
        self.trait_impls[key] = (cls, trait, impls)

    def trait_requirements(self, trait: NominalT):
        """Ordered list of (name, decl, trait) for every method callable through the trait."""
        self.ensure_fields(trait)
        out = []
        seen = set()
        for tr in [trait] + list(trait.traits):
            for name, ds in tr.info.methods.items():
                if name not in seen:
                    seen.add(name)
                    out.append((name, ds[0], tr))
        return out

    # ================================================================ const eval
    def const_eval(self, e):
        if isinstance(e, A.IntLit):
            return e.value if I64_MIN <= e.value < (1 << 64) else None
        if isinstance(e, A.FloatLit):
            return e.value
        if isinstance(e, A.BoolLit):
            return e.value
        if isinstance(e, A.StrLit):
            return e.value
        if isinstance(e, A.CharLit):
            return e.value
        if isinstance(e, A.Name):
            v = self.scope.lookup(e.name) if self.scope else None
            if v is None and self.module is not None:
                v = self.lookup_symbol(e.name)
            if isinstance(v, Var) and v.const_value is not None:
                return v.const_value
            return None
        if isinstance(e, A.Unary):
            v = self.const_eval(e.operand)
            if v is None:
                return None
            if e.op == "-" and isinstance(v, int) and not isinstance(v, bool):
                return _fits_i64(-v)
            if e.op == "-" and isinstance(v, float):
                return -v
            if e.op == "not" and isinstance(v, bool):
                return not v
            if e.op == "~" and isinstance(v, int) and not isinstance(v, bool):
                return _fits_i64(~v)
            return None
        if isinstance(e, A.Binary):
            a = self.const_eval(e.left)
            b = self.const_eval(e.right)
            if a is None or b is None:
                return None
            try:
                if isinstance(a, bool) or isinstance(b, bool):
                    if e.op == "and":
                        return a and b
                    if e.op == "or":
                        return a or b
                    if e.op == "==":
                        return a == b
                    if e.op == "!=":
                        return a != b
                    return None
                if isinstance(a, str) and isinstance(b, str):
                    if e.op == "+":
                        return a + b
                    if e.op == "==":
                        return a == b
                    if e.op == "!=":
                        return a != b
                    return None
                if isinstance(a, str) or isinstance(b, str):
                    return None
                if isinstance(a, int) and isinstance(b, int):
                    return _const_int_binary(e.op, a, b)
                return _const_float_binary(e.op, float(a), float(b))
            except (ArithmeticError, ValueError):
                return None
        return None

    # ================================================================ program
    def check_program(self, order: list[ModuleInfo]):
        for m in order:
            self.modules[m.name] = m
        for m in order:
            m.scope = Scope(None, "module")
            m.scope.module = m
        for m in order:
            self.collect(m)
        self.link_classes()
        prelude = self.modules.get("prelude")
        if prelude is not None:
            info = prelude.symbols.get("Error")
            if isinstance(info, TypeInfo):
                self.error_type = self.nominal(info, [])
        # module initializers then main
        for m in order:
            fi = FnInst(None, "main" if m.is_main else f"{m.name}.<init>", m)
            fi.kind = "main" if m.is_main else "init"
            fi.is_main = m.is_main
            fi.is_init = not m.is_main
            fi.body = m.top
            m.init_fn = fi
            m.scope.fn = fi
            self.all_fns.append(fi)
            with self.ctx(fi, m.scope, m):
                self.check_stmts(fi.body)
                self.run_deferred(fi)
            fi.checked = True
            if m.is_main:
                self.main_fn = fi
            else:
                self.init_fns.append(fi)
        # check every non-generic task that was never called (diagnostics + exports)
        for m in order:
            for name, sym in list(m.symbols.items()):
                if isinstance(sym, OverloadSet):
                    for d in sym.decls:
                        if not d.type_params and all(p.type is not None for p in d.params):
                            fi = self.instantiate(d, {}, None)
                            if any(a.name == "export" for a in d.attrs):
                                fi.exported = True
                elif isinstance(sym, TypeInfo) and sym.module is m and not sym.type_params \
                        and sym.kind in ("object", "shape"):
                    nt = self.nominal(sym, [])
                    self.ensure_fields(nt)
                    for mname, ds in sym.methods.items():
                        for d in ds:
                            if not d.type_params and all(p.type is not None for p in d.params):
                                self.instantiate(d, dict(nt.subst), nt)
        self.lint_cycles(order)
        self.check_default_recursion(order)
        # vtables: make sure every class has implementations for virtual slots
        self.finish_vtables()
        self.compute_may_fail()
        self.final_checks()
        self.r.check()

    def finish_vtables(self):
        changed = True
        while changed:
            changed = False
            for nt in list(self.nominals):
                if nt.info.kind != "object" or not nt.resolved:
                    continue
                c = nt
                while c is not None:
                    for name in self.virtual.get(c.info.id, ()):
                        if (nt.key(), name) not in self.vimpls:
                            self.vtable_impl(nt, name)
                            changed = True
                    c = c.base

    def compute_may_fail(self):
        fns = [f for f in self.all_fns]
        for f in fns:
            f.may_fail = f.fails_directly or f.calls_unknown
        changed = True
        while changed:
            changed = False
            for f in fns:
                if not f.may_fail and any(c.may_fail for c in f.callees):
                    f.may_fail = True
                    changed = True

    def final_checks(self):
        for v, what in self.unresolved_check:
            t = zonk(v.ty)
            if has_tvars(t):
                if isinstance(resolve(t), ListT):
                    help = f"give it a type, e.g. `{v.name}: [int] = []`, or add an element"
                elif isinstance(resolve(t), MapT):
                    help = f"give it a type, e.g. `{v.name}: {{str: int}} = {{}}`"
                elif isinstance(resolve(t), OptT):
                    help = f"give it a type, e.g. `{v.name}: Player? = empty`"
                elif isinstance(resolve(t), FuncT):
                    help = "annotate the parameters, e.g. `(x: int) => x * 2`, or call it somewhere"
                else:
                    help = "add a type annotation"
                self.error(f"cannot infer the type of {what} `{v.name}` (`{t}`)", v.span, help=help)
        for t, span in self.unresolved_show:
            t = zonk(t)
            if has_tvars(t):
                self.error(f"cannot infer the type of this value to show it (`{t}`)", span,
                           help="give it a type first, e.g. `xs: [int] = []` and then `show xs`")

    def run_deferred(self, fi):
        self.default_lits()
        for f in fi.deferred:
            f()
        fi.deferred = []

    # ================================================================ instantiation
    def inst_key(self, decl, subst, owner, static):
        return (_decl_key(decl), owner.key() if owner is not None else None,
                tuple(sorted((k, zonk(v).key()) for k, v in subst.items())), static)

    def instantiate(self, decl: A.FuncDecl, subst: dict, owner=None, static=False) -> FnInst:
        key = self.inst_key(decl, subst, owner, static)
        fi = self.instances.get(key)
        if fi is not None:
            return fi
        mod = decl.module
        name = decl.name if owner is None else f"{owner}.{decl.name}"
        fi = FnInst(decl, name, mod)
        fi.subst = dict(subst)
        fi.owner = owner
        fi.static = static
        fi.is_drop = decl.name == "drop" and owner is not None
        attrs = {a.name: a for a in decl.attrs}
        fi.unsafe = "unsafe" in attrs
        fi.exported = "export" in attrs
        if "inline" in attrs:
            fi.inline = True
        if "noinline" in attrs:
            fi.inline = False
        self.instances[key] = fi
        self.all_fns.append(fi)
        for i, p in enumerate(decl.params):
            if p.name == "...":
                fi.c_variadic = True
                continue
            if p.type is not None:
                t = self.resolve_type(p.type, subst, mod)
            else:
                t = subst.get(f"${i}", ERR)
            if p.variadic:
                t = ListT(t)
            v = Var(p.name, t, "param", mutable=True, span=p.span, fn=fi)
            v.is_ref = p.is_ref
            fi.params.append(v)
        if decl.ret is not None:
            fi.ret = self.resolve_type(decl.ret, subst, mod)
        elif decl.body is None:
            fi.ret = VOID
        else:
            fi.ret = TypeVar(origin=decl.name_span)
        if decl.foreign_lib is not None:
            fi.foreign = True
            fi.fails_directly = "fails" in attrs  # the C function may set the error flag
            fi.cname = decl.name
            if "cname" in attrs and attrs["cname"].args:
                a0 = attrs["cname"].args[0]
                if isinstance(a0, A.StrLit):
                    fi.cname = a0.value
                else:
                    self.error("`@cname` needs the C name as a string, e.g. `@cname(\"sqrtf\")`", a0.span)
            for p, v in zip(decl.params, fi.params):
                if p.type is None:
                    self.error(f"parameter `{p.name}` of foreign task `{decl.name}` needs a type", p.span)
            fi.checked = True
            return fi
        if decl.body is None:
            fi.checked = True
            return fi
        self.check_fn_body(fi)
        return fi

    def check_fn_body(self, fi: FnInst):
        decl = fi.decl
        mod = decl.module
        fi.in_progress = True
        scope = Scope(mod.scope, "fn", fn=fi)
        if fi.owner is not None and not fi.static:
            me = Var("me", fi.owner, "me", mutable=False, span=decl.name_span, fn=fi)
            fi.me_var = me
            scope.vars["me"] = me
        for v in fi.params:
            if v.name in scope.vars:
                self.error(f"parameter `{v.name}` is declared twice", v.span)
            scope.vars[v.name] = v
        fi.body = copy.deepcopy(decl.body)
        self.generic_depth += 1
        if self.generic_depth > 200:
            self.error(f"generic instantiation of `{decl.name}` is nested too deeply (possible infinite recursion)",
                       decl.name_span)
            raise CompileError("instantiation depth")
        try:
            with self.ctx(fi, scope, mod):
                self.check_stmts(fi.body)
                r = resolve(fi.ret)
                if isinstance(r, TypeVar):
                    self.unify(r, VOID)
                r = resolve(fi.ret)
                if r is not VOID and r is not NEVER and not isinstance(r, ErrorT) and not fi.is_generator:
                    if not self.terminates(fi.body):
                        self.error(f"task `{decl.name}` can reach its end without giving a value of type `{r}`",
                                   decl.name_span, help="add a `give` at the end of the task")
                self.run_deferred(fi)
                self.lint_unused(fi)
        finally:
            self.generic_depth -= 1
        fi.in_progress = False
        fi.checked = True
        if fi.is_generator:
            fi.ret = GenT(fi.yield_type or VOID)

    BACK_REF_NAMES = ("parent", "owner", "prev", "previous", "back", "container", "outer")

    def lint_cycles(self, order):
        """Warn about back-reference fields (`parent`, `owner`, `prev`, ...) that hold an
        object strongly while that object can hold this one: such pairs form reference
        cycles that reference counting never frees."""
        def strong_objects(t, seen):
            t = resolve(t)
            out = set()
            if isinstance(t, NominalT) and t.info.kind == "object":
                return {t.info}
            if isinstance(t, (ListT, SetT, ArrayT)):
                return strong_objects(t.elem, seen)
            if isinstance(t, MapT):
                return strong_objects(t.k, seen) | strong_objects(t.v, seen)
            if isinstance(t, OptT):
                return strong_objects(t.inner, seen)
            if isinstance(t, TupleT):
                for x in t.elems:
                    out |= strong_objects(x, seen)
            if isinstance(t, NominalT) and t.info.kind == "shape" and t.info not in seen:
                seen.add(t.info)
                self.ensure_fields(t)
                for f in t.fields:
                    out |= strong_objects(f[1], seen)
            return out

        def reach(info, nt):
            """object types reachable from `info` through strong fields"""
            found, todo = set(), [nt]
            while todo:
                cur = todo.pop()
                self.ensure_fields(cur)
                for f in cur.fields:
                    for o in strong_objects(f[1], set()):
                        if o not in found:
                            found.add(o)
                            if not o.type_params:
                                todo.append(self.nominal(o, []))
            return found

        for m in order:
            if m.name in self.STD_MODULES_NO_LINT:
                continue
            for sym in list(m.symbols.values()):
                if not (isinstance(sym, TypeInfo) and sym.module is m and sym.kind == "object" and not sym.type_params):
                    continue
                nt = self.nominal(sym, [])
                self.ensure_fields(nt)
                for fname, ftype, *_ in nt.fields:
                    if fname not in self.BACK_REF_NAMES:
                        continue
                    targets = strong_objects(ftype, set())
                    for o in targets:
                        if o.type_params:
                            continue
                        if sym in reach(o, self.nominal(o, [])) or o is sym:
                            decl = next((fd for fd in sym.decl.fields if fd.name == fname), None)
                            span = decl.span if decl is not None else sym.decl.name_span
                            self.warn(f"`{sym.name}.{fname}` and the objects it refers to can refer back to this "
                                      f"`{sym.name}`: that reference cycle is never freed", span,
                                      help=f"make it a weak reference: `{fname}: Weak<{o.name}>`", code="cycle")
                            break

    STD_MODULES_NO_LINT = ()

    def check_default_recursion(self, order):
        """A field default that builds its own type (directly or through other defaults)
        would build objects endlessly: `object Node ... boss = Node("x")`."""
        def ctor_calls(node, out):
            if isinstance(node, list):
                for x in node:
                    ctor_calls(x, out)
                return out
            if not hasattr(node, "__dataclass_fields__"):
                return out
            if isinstance(node, A.Lambda):
                return out  # runs later, if at all
            if isinstance(node, A.Call) and getattr(node, "ckind", None) == "ctor":
                out.append(node)
            for name in node.__dataclass_fields__:
                if name != "span":
                    v = getattr(node, name, None)
                    if isinstance(v, (list, tuple)) or hasattr(v, "__dataclass_fields__"):
                        ctor_calls(list(v) if isinstance(v, tuple) else v, out)
            return out

        def given(call):
            if getattr(call, "init", None) is not None:
                return set()
            return {i for i, v in enumerate(getattr(call, "field_vals", None) or []) if v is not None}

        def visit(nt, gv, stack, depth):
            if depth > 50:
                return None
            self.ensure_fields(nt)
            for i, f in enumerate(nt.fields):
                if i in gv or f[2] is None:
                    continue
                for c in ctor_calls(f[2], []):
                    ct = resolve(getattr(c, "ty", None))
                    if not isinstance(ct, NominalT) or ct.info.kind not in ("object", "shape"):
                        continue
                    if ct.info in stack:
                        return f, c
                    r = visit(ct, given(c), stack | {ct.info}, depth + 1)
                    if r:
                        return r
            return None

        for m in order:
            for sym in list(m.symbols.values()):
                if not (isinstance(sym, TypeInfo) and sym.module is m and sym.kind in ("object", "shape")
                        and not sym.type_params):
                    continue
                r = visit(self.nominal(sym, []), set(), {sym}, 0)
                if r:
                    f, c = r
                    self.error(f"the default value of field `{f[0]}` builds another `{resolve(c.ty)}`, whose "
                               f"defaults build another, endlessly", c.span,
                               help="give the field no default and set it after construction, or make it "
                                    f"optional (`{f[0]}: {resolve(f[1])}? = empty`)")

    def lint_unused(self, fi):
        for v in fi.locals:
            if not v.used and not v.name.startswith("_") and v.kind == "local" and v.span is not None:
                self.warn(f"variable `{v.name}` is never used", v.span,
                          help=f"remove it, or rename it to `_{v.name}` to silence this warning", code="unused")

    def terminates(self, stmts) -> bool:
        if not stmts:
            return False
        s = stmts[-1]
        if isinstance(s, (A.Give, A.Fail)):
            return True
        if isinstance(s, A.ExprStmt) and resolve(getattr(s.expr, "ty", VOID)) is NEVER:
            return True
        if isinstance(s, A.When):
            return s.otherwise is not None and all(self.terminates(b) for _, b in s.branches) \
                and self.terminates(s.otherwise)
        if isinstance(s, A.Match):
            return getattr(s, "exhaustive", False) and all(self.terminates(a.body) for a in s.arms)
        if isinstance(s, A.LoopWhile):
            return s.cond is None and not self.has_stop(s.body)
        if isinstance(s, A.Attempt):
            return self.terminates(s.body) and self.terminates(s.recover)
        if isinstance(s, (A.Unsafe, A.Block)):
            return self.terminates(s.body)
        return False

    def has_stop(self, stmts) -> bool:
        for s in stmts:
            if isinstance(s, A.Stop):
                return True
            if isinstance(s, A.When):
                if any(self.has_stop(b) for _, b in s.branches) or (s.otherwise and self.has_stop(s.otherwise)):
                    return True
            elif isinstance(s, A.Match):
                if any(isinstance(a.body, list) and self.has_stop(a.body) for a in s.arms):
                    return True
            elif isinstance(s, (A.Attempt,)):
                if self.has_stop(s.body) or self.has_stop(s.recover):
                    return True
            elif isinstance(s, (A.Unsafe, A.Block)):
                if self.has_stop(s.body):
                    return True
        return False

    # ================================================================ scopes & vars
    def push_scope(self, kind="block"):
        self.scope = Scope(self.scope, kind)
        return self.scope

    def pop_scope(self):
        self.scope = self.scope.parent

    def declare(self, name, ty, span, mutable=True, kind=None):
        if kind is None:
            kind = "global" if self.scope.kind == "module" else "local"
        v = Var(name, ty, kind, mutable, span, fn=None if kind == "global" else self.fn)
        if kind == "global":
            v.module = self.module
            self.globals.append(v)
        else:
            self.fn.locals.append(v)
        old = self.scope.vars.get(name)
        if old is not None and old.kind != "narrow" and kind != "global":
            pass
        self.scope.vars[name] = v
        if has_tvars(ty):
            self.unresolved_check.append((v, "variable"))
        return v

    def lookup_var(self, name, span=None, mark_used=True):
        v = self.scope.lookup(name)
        if v is None:
            sym = self.lookup_symbol(name)
            if isinstance(sym, Var):
                v = sym
        if v is None:
            return None
        if mark_used:
            v.used = True
            v.root().used = True
        self.note_capture(v)
        self.note_global(v)
        return v

    def note_global(self, v):
        """Record that a top-level variable is used outside its module's top-level code
        (by a task, method, lambda or test). Only variables that are not can be compiled
        as locals of the program's main function, which LLVM optimises much better."""
        if not isinstance(v, Var):
            return
        root = v.root()
        if root.kind != "global":
            return
        m = root.module
        if m is None or self.fn is None or self.fn is not getattr(m, "init_fn", None):
            root.outside_use = True

    def note_capture(self, v: Var):
        root = v.root()
        if root.kind == "global" or root.fn is None or self.fn is None:
            return
        if root.fn is self.fn:
            return
        # walk lambda chain
        f = self.fn
        chain = []
        while f is not None and f is not root.fn:
            if not f.is_lambda:
                return  # should not happen (would be a scope error)
            chain.append(f)
            f = f.parent
        if f is None:
            return
        root.captured = True
        for lf in chain:
            if root not in lf.captures:
                lf.captures.append(root)
        if isinstance(resolve(root.ty), PtrT) and not self.in_unsafe():
            self.error(f"a closure cannot capture the raw pointer `{root.name}` outside an `unsafe` block",
                       v.span, help="raw pointers must not outlive the value they point to")

    def in_unsafe(self):
        return (self.fn is not None and self.fn.unsafe) or (self.scope is not None and self.scope.in_kind("unsafe", stop_at_fn=False))

    # ================================================================ statements
    def check_stmts(self, stmts):
        i = 0
        while i < len(stmts):
            s = stmts[i]
            try:
                self.check_stmt(s)
            except CompileError:
                raise
            self.default_lits()
            # guard narrowing: `when x is empty give/stop/...` narrows x for the rest of the block
            if isinstance(s, A.When) and len(s.branches) == 1 and s.otherwise is None:
                _, false_narrows = self.narrowings(s.branches[0][0])
                if false_narrows and self.exits_block(s.branches[0][1]):
                    for v, t, kind in false_narrows:
                        self.apply_narrow(v, t, kind)
                        self.scope.vars[v.name].soft = self.scope
            if isinstance(s, (A.Give, A.Fail, A.Stop, A.Skip)) and i + 1 < len(stmts):
                nxt = stmts[i + 1]
                self.warn("this code can never run", nxt.span, code="unreachable",
                          help=f"it comes after `{type(s).__name__.lower()}`")
            i += 1

    def check_block(self, stmts, kind="block"):
        self.push_scope(kind)
        try:
            self.check_stmts(stmts)
        finally:
            self.pop_scope()

    def check_stmt(self, s):
        m = getattr(self, "st_" + type(s).__name__, None)
        if m is None:
            self.error(f"internal: unsupported statement {type(s).__name__}", s.span)
            return
        m(s)

    def st_ExprStmt(self, s):
        e = s.expr
        if isinstance(e, A.Lambda):
            self.warn("this lambda is never used", e.span, code="unused")
        if isinstance(e, (A.EmptyLit, A.ListLit, A.MapLit)) or (
                isinstance(e, A.Binary) and e.op == "??"):
            self.check_expr(e)
            self.default_type(e.ty)
            if has_tvars(e.ty):
                self.error("this expression has no effect and its type cannot be inferred", e.span)
                return
            self.warn("the result of this expression is not used", e.span, code="unused")
            return
        self.check_expr(e)
        if isinstance(e, (A.Binary, A.Name, A.IntLit, A.StrLit, A.FloatLit, A.Member)) and \
                not isinstance(resolve(e.ty), ErrorT):
            help = None
            if isinstance(e, A.Binary) and e.op == "==":
                help = "did you mean `=` to assign?"
            self.warn("the result of this expression is not used", e.span, help=help, code="unused")

    def st_Show(self, s):
        for a in s.args:
            t = self.check_expr(a)
            if resolve(t) is VOID:
                self.error("this expression has no value to show", a.span)
            else:
                self.unresolved_show.append((t, a.span))

    def st_Ask(self, s):
        if s.prompt is not None:
            self.check_expr(s.prompt)
        t = s.target
        if isinstance(t, A.Name) and (s.type is not None or (self.lookup_var(t.name, mark_used=False) is None and
                                                             not self.me_field(t.name))):
            ty = self.resolve_type(s.type) if s.type is not None else STR
            r = resolve(ty)
            kind = "str" if r is STR else "int" if isinstance(r, Prim) and r.is_int else \
                "float" if isinstance(r, Prim) and r.is_float else None
            if kind is None:
                if not isinstance(r, ErrorT):
                    self.error(f"`ask` can read into text or numbers, not `{r}`", s.type.span)
                kind, ty = "str", STR
            v = self.declare(t.name, ty, t.span)
            v.used = True
            t.ty = ty
            t.ref = ("var", v)
            s.kind = kind
            return
        ty = self.check_lvalue(t)
        r = resolve(ty)
        if r is STR:
            s.kind = "str"
        elif isinstance(r, Prim) and r.is_int:
            s.kind = "int"
        elif isinstance(r, Prim) and r.is_float:
            s.kind = "float"
        elif not isinstance(r, ErrorT):
            self.error(f"`ask` can read into text or numbers, not `{r}`", t.span)
            s.kind = "str"

    def me_field(self, name):
        fi = self.fn
        while fi is not None and fi.is_lambda:
            fi = fi.parent
        if fi is None or fi.owner is None or fi.static or fi.me_var is None:
            return None
        nt = fi.owner
        if nt.info.kind not in ("object", "shape"):
            return None
        self.ensure_fields(nt)
        idx = nt.field_index(name)
        if idx < 0:
            return None
        return (fi.me_var, nt, idx)

    def st_Assign(self, s):
        t = s.target
        if s.op is not None:
            return self.check_compound(s)
        if isinstance(t, A.Name):
            v = self.scope.lookup(t.name)
            if v is None:
                sym = self.lookup_symbol(t.name)
                if isinstance(sym, Var):
                    v = sym
                elif sym is not None and not isinstance(sym, ModuleRef) and s.annot is None and not s.fixed \
                        and self.module.symbols.get(t.name) is sym:
                    # names imported from other modules (e.g. the prelude's `count`) may be shadowed
                    what = "task" if isinstance(sym, OverloadSet) else "type"
                    self.error(f"cannot assign to `{t.name}` because it is a {what}", t.span,
                               help="choose a different variable name")
                    return
            if v is not None:
                self.note_global(v)
            field = None if v is not None else self.me_field(t.name)
            declaring = s.annot is not None or s.fixed or (v is None and field is None)
            if declaring:
                if v is not None and v.kind != "narrow" and self.scope.vars.get(t.name) is v and (s.annot or s.fixed):
                    self.error(f"`{t.name}` is already declared in this block", t.span,
                               notes=[("previous declaration here", v.span)])
                ty = None
                if s.annot is not None:
                    ty = self.resolve_type(s.annot)
                if s.value is None:
                    if ty is None:
                        self.error("a declaration needs a type or a value", t.span)
                        ty = ERR
                    if s.fixed:
                        self.error("a `fixed` constant needs a value", t.span)
                    s.value = None
                else:
                    vt = self.check_expr(s.value, ty)
                    if ty is None:
                        self.default_type(vt)
                        ty = vt
                        r = resolve(ty)
                        if r is VOID:
                            self.error(f"cannot assign `{t.name}`: the right-hand side does not produce a value",
                                       s.value.span)
                            ty = ERR
                        elif r is NEVER:
                            ty = ERR
                    else:
                        s.value = self.coerce(s.value, ty, "value")
                    if isinstance(resolve(ty), RangeT) and False:
                        pass
                v = self.declare(t.name, ty, t.span, mutable=not s.fixed)
                v.is_fixed = s.fixed
                if s.fixed and s.value is not None:
                    c = self.const_eval(s.value)
                    if c is not None and isinstance(resolve(ty), (Prim, StrT)):
                        v.const_value = c
                if isinstance(s.value, A.AddressOf):
                    v.safe_ptr = True
                if v.kind == "global" and isinstance(resolve(ty), PtrT) and not self.in_unsafe():
                    pass
                s.declares = True
                s.var = v
                t.ty = ty
                t.ref = ("var", v)
                return
            if field is not None:
                me, nt, idx = field
                self.note_capture(me)
                fname, fty, _, fixed = nt.fields[idx]
                if fixed:
                    self.error(f"field `{fname}` is fixed and cannot be changed", t.span)
                if nt.info.kind == "shape" and self.fn_root().kind == "fn" and False:
                    pass
                self.check_expr(s.value, fty)
                s.value = self.coerce(s.value, fty)
                t.ty = fty
                t.ref = ("field", me, nt, idx)
                s.declares = False
                return
            v.used = v.used  # assignment is not a use
            if not v.mutable and v.kind != "narrow":
                notes = [("declared here", v.span)] if v.span else []
                if v.kind == "param":
                    self.error(f"cannot assign to parameter `{t.name}`", t.span,
                               help=f"declare it with `ref` to modify the caller's variable, or copy it: `{t.name}2 = {t.name}`",
                               notes=notes)
                elif v.kind == "me":
                    self.error("cannot assign to `me`", t.span)
                else:
                    self.error(f"cannot assign to `{t.name}` because it is `fixed`", t.span, notes=notes,
                               help="remove `fixed` from the declaration to make it a variable")
            if v.kind == "param" and not v.is_ref:
                pass
            self.note_capture(v)
            self.record_write(v, s.span)
            target_ty = v.ty if v.kind != "narrow" else v.root().ty
            self.check_expr(s.value, target_ty)
            if v.kind == "narrow":
                if self.can_coerce(s.value.ty, v.ty):
                    # the code generator wraps the value back into the variable's own type
                    s.value = self.coerce(s.value, v.ty)
                else:
                    if getattr(v, "soft", None) is self.scope:
                        # narrowed by an earlier early exit in this same block: it may be
                        # empty again from here on
                        self.scope.vars[t.name] = v.base
                        t.ref = ("var", v.root())
                        t.ty = v.root().ty
                        v = v.root()
                    else:
                        self.error(f"`{t.name}` is known to be `{v.ty}` here; this value may be `empty`",
                                   s.value.span)
                    s.value = self.coerce(s.value, target_ty)
            else:
                s.value = self.coerce(s.value, target_ty)
            if isinstance(resolve(target_ty), PtrT):
                if isinstance(s.value, A.AddressOf):
                    pass
                elif not getattr(self.ptr_source_var(s.value), "safe_ptr", False):
                    v.root().safe_ptr = False
            v.assigned_after_decl = True
            v.root().assigned_after_decl = True
            t.ty = v.ty
            t.ref = ("var", v)
            s.declares = False
            s.var = v
            return
        # member / index / deref targets
        if s.value is None or s.annot is not None:
            self.error("only a new variable can have a type annotation", t.span,
                       help="write `name: Type = value`, or assign without the type")
            if s.value is not None:
                self.check_expr(s.value)
            return
        ty = self.check_lvalue(t)
        self.check_expr(s.value, ty)
        s.value = self.coerce(s.value, ty)
        if isinstance(resolve(ty), PtrT) and not self.in_unsafe() and not isinstance(t, A.Deref):
            self.error("storing a raw pointer in a field or collection requires an `unsafe` block", s.span,
                       help="raw pointers in safe code may only live in local variables")
        s.declares = False

    def ptr_source_var(self, e):
        if isinstance(e, A.Name) and getattr(e, "ref", (None,))[0] == "var":
            return e.ref[1].root()
        return None

    def fn_root(self):
        f = self.fn
        while f is not None and f.is_lambda:
            f = f.parent
        return f

    def record_write(self, v, span):
        f = self.fn
        if f is not None and f.is_lambda:
            root = v.root()
            if root.fn is not f:
                f.writes = getattr(f, "writes", {})  # a dict: ordered, so errors come in a fixed order
                f.writes[root] = True

    def check_compound(self, s):
        t = s.target
        ty = self.check_lvalue(t)
        if isinstance(t, A.Name):
            ref = getattr(t, "ref", None)
            v = ref[1] if ref is not None and ref[0] == "var" else None
            if v is not None:
                if not v.mutable:
                    self.error(f"cannot modify `{t.name}` because it is `fixed`", t.span)
                self.record_write(v, s.span)
        b = A.Binary(s.span, s.op, t, s.value)
        rt = self.check_binary(b, compound=True)
        s.value = b.right
        s.bin = b
        if not isinstance(resolve(rt), ErrorT) and not self.can_coerce(rt, ty):
            self.error(f"the result of `{s.op}=` is `{rt}`, which cannot be stored back into `{ty}`", s.span,
                       help=f"convert explicitly, e.g. `x = (x {s.op} y) as {ty}`")
        s.result_ty = rt
        s.declares = False

    def check_lvalue(self, t) -> object:
        """Type-check an assignable expression; returns its type."""
        if isinstance(t, A.Name):
            v = self.lookup_var(t.name, mark_used=False)
            if v is not None:
                v.root().assigned_after_decl = True
                t.ty = v.ty
                t.ref = ("var", v)
                return v.ty
            f = self.me_field(t.name)
            if f is not None:
                me, nt, idx = f
                self.note_capture(me)
                t.ty = nt.fields[idx][1]
                t.ref = ("field", me, nt, idx)
                if nt.fields[idx][3]:
                    self.error(f"field `{t.name}` is fixed and cannot be changed", t.span)
                return t.ty
            self.error(f"unknown variable `{t.name}`", t.span, help=self.suggest(t.name))
            t.ty = ERR
            return ERR
        if isinstance(t, A.Member):
            ty = self.check_expr(t)
            if getattr(t, "mkind", None) == "field":
                owner = t.owner_type
                fixed = owner.fields[t.index][3]
                if fixed:
                    self.error(f"field `{t.name}` is fixed and cannot be changed", t.name_span or t.span)
                if owner.info.kind == "shape" and not self.is_lvalue_base(t.obj):
                    self.error("cannot assign to a field of a temporary value", t.span,
                               help="store the value in a variable first")
            elif getattr(t, "mkind", None) == "tuple":
                if not self.is_lvalue_base(t.obj):
                    self.error("cannot assign to a part of a temporary tuple", t.span)
            elif getattr(t, "mkind", None) == "gvar":
                pass
            elif not isinstance(resolve(ty), ErrorT):
                self.error(f"`{t.name}` cannot be assigned to", t.span)
            if getattr(t, "mkind", None) == "field":
                self.mark_base_write(t.obj)
            return ty
        if isinstance(t, A.Index):
            ty = self.check_expr(t)
            k = getattr(t, "ikind", None)
            if k == "str":
                self.error("strings are immutable; build a new string instead", t.span)
            elif k in ("slice_list", "slice_str", "slice_view"):
                self.error("cannot assign to a slice", t.span)
            elif k in ("array", "vec") and not self.is_lvalue_base(t.obj):
                self.error("cannot assign into a temporary array" if k == "array" else
                           "cannot assign a lane of a temporary vector", t.span,
                           help=None if k == "array" else "store the vector in a variable first, or use `.with(lane, x)`")
            elif k == "op":
                ms = self.find_method(resolve(t.obj.ty), "op[]=")
                if not ms:
                    self.error(f"`{resolve(t.obj.ty)}` supports reading with `[]` but not assignment",
                               t.span, help="define `task []=(index, value)` to allow assignment")
                else:
                    t.ikind = "op_set"
                    decl, owner = ms[0]
                    t.set_fn = self.instantiate(decl, dict(owner.subst), owner) if not decl.type_params and \
                        all(p.type for p in decl.params) else None
            if k in ("array", "vec"):
                self.mark_base_write(t.obj)
            return ty
        if isinstance(t, A.Deref):
            return self.check_expr(t)
        if isinstance(t, A.TupleLit):
            self.error("use `a, b = ...` (without parentheses) to assign several values", t.span)
            return ERR
        self.check_expr(t)
        self.error("this expression cannot be assigned to", t.span,
                   help="you can assign to variables, fields (`a.b`), elements (`a[i]`) and `value ptr`")
        return ERR

    def weak_clear_target(self, obj):
        """`w.clear()` stores into `w`, so `w` must be something an assignment could store
        into: a variable, a field, or a list or array element."""
        if isinstance(obj, A.Name) and getattr(obj, "ref", (None,))[0] == "var":
            v = obj.ref[1]
            if not v.mutable:
                self.error(f"cannot clear `{obj.name}` because it is `fixed`", obj.span,
                           help="remove `fixed` from the declaration to make it a variable")
                return
            v.root().assigned_after_decl = True
            self.note_capture(v)
            self.record_write(v, obj.span)
            return
        if isinstance(obj, A.Name) and getattr(obj, "ref", (None,))[0] == "field":
            _, me, nt, idx = obj.ref
            self.note_capture(me)
            if nt.fields[idx][3]:
                self.error(f"field `{obj.name}` is fixed and cannot be changed", obj.span)
            return
        if isinstance(obj, A.Member) and getattr(obj, "mkind", None) == "field":
            owner = obj.owner_type
            if owner.fields[obj.index][3]:
                self.error(f"field `{obj.name}` is fixed and cannot be changed", obj.name_span or obj.span)
            elif owner.info.kind == "shape" and not self.is_lvalue_base(obj.obj):
                self.error("cannot clear a field of a temporary value", obj.span,
                           help="store the value in a variable first")
            self.mark_base_write(obj.obj)
            return
        if isinstance(obj, A.Index) and getattr(obj, "ikind", None) in ("list", "array"):
            if obj.ikind == "array" and not self.is_lvalue_base(obj.obj):
                self.error("cannot clear an element of a temporary array", obj.span)
            self.mark_base_write(obj.obj)
            return
        self.error("`clear()` needs a variable, field or element that holds the weak reference",
                   obj.span, help="store the reference in a variable first")

    def mark_base_write(self, e):
        while isinstance(e, (A.Member, A.Index)):
            e = e.obj
        if isinstance(e, A.Name) and getattr(e, "ref", (None,))[0] == "var":
            v = e.ref[1]
            if is_shape(v.ty) or isinstance(resolve(v.ty), (ArrayT, TupleT, VecT)):
                self.record_write(v, e.span)

    def is_lvalue_base(self, e):
        if isinstance(e, (A.Name, A.Me)):
            return True
        if isinstance(e, A.Member):
            if getattr(e, "mkind", None) == "field" and e.owner_type.info.kind == "object":
                return True
            return self.is_lvalue_base(e.obj)
        if isinstance(e, A.Index):
            return getattr(e, "ikind", None) in ("list", "array", "vec", "view", "ptr", "map") and \
                (getattr(e, "ikind", None) not in ("array", "vec") or self.is_lvalue_base(e.obj))
        if isinstance(e, A.Deref):
            return True
        return False

    def st_Destructure(self, s):
        n = len(s.targets)
        vt = self.check_expr(s.value)
        r = resolve(vt)
        if not isinstance(r, TupleT):
            if not isinstance(r, ErrorT):
                self.error(f"cannot unpack `{r}` into {n} variables; a tuple is needed", s.value.span)
            r = TupleT([ERR] * n)
        if len(r.elems) != n:
            self.error(f"cannot unpack a tuple of {len(r.elems)} values into {n} variables", s.span)
        s.vars = []
        for i, t in enumerate(s.targets):
            et = r.elems[i] if i < len(r.elems) else ERR
            self.default_type(et)
            if isinstance(t, A.Name) and t.name == "_":
                s.vars.append(None)
                continue
            if isinstance(t, A.Name):
                v = self.lookup_var(t.name, mark_used=False)
                if v is None and not self.me_field(t.name):
                    v = self.declare(t.name, et, t.span)
                    t.ty = et
                    t.ref = ("var", v)
                    s.vars.append(("decl", t))
                    continue
            ty = self.check_lvalue(t)
            if isinstance(t, A.Name) and t.ref[0] == "var":
                if not t.ref[1].mutable:
                    self.error(f"cannot assign to `{t.name}`", t.span)
                self.record_write(t.ref[1], t.span)
            if not self.can_coerce(et, ty):
                self.error(f"type mismatch: cannot store `{et}` into `{ty}`", t.span)
            s.vars.append(("set", t))
        s.tuple_ty = r

    def check_cond(self, e):
        t = self.check_expr(e, BOOL)
        r = resolve(t)
        if r is BOOL or isinstance(r, ErrorT):
            return
        if isinstance(r, TypeVar) and r.kind is None:
            self.unify(r, BOOL)
            return
        help = None
        if isinstance(r, Prim) and r.is_numeric:
            help = "conditions must be `bool`; compare explicitly, e.g. `x != 0`"
        elif isinstance(r, OptT):
            help = "check for a value with `x is not empty`"
        elif isinstance(r, (ListT, StrT, MapT, SetT)):
            help = "check the size explicitly, e.g. `items.len > 0`"
        self.error(f"condition must be `bool`, but this is `{r}`", e.span, help=help)

    def narrowings(self, cond):
        """Return (true_branch, false_branch) narrowings as lists of (var, type, kind)."""
        t, f = [], []
        if isinstance(cond, A.IsExpr) and isinstance(cond.expr, A.Name) and getattr(cond.expr, "ref", (None,))[0] == "var":
            v = cond.expr.ref[1]
            if v.kind in ("local", "param", "narrow", "global") and not v.root().captured:
                vt = resolve(v.ty)
                if cond.target is None and isinstance(vt, OptT):
                    f.append((v, vt.inner, "opt"))
                elif cond.target is not None and getattr(cond, "target_ty", None) is not None:
                    tt = cond.target_ty
                    if isinstance(vt, OptT) and resolve(vt.inner) == tt:
                        t.append((v, tt, "opt"))
                    elif isinstance(vt, NominalT) and vt.info.kind in ("object", "trait") or \
                            isinstance(vt, OptT) or isinstance(vt, UnionT):
                        t.append((v, tt, "cast"))
        elif isinstance(cond, A.Binary) and cond.op in ("==", "!=") and isinstance(cond.right, A.EmptyLit) and \
                isinstance(cond.left, A.Name) and getattr(cond.left, "ref", (None,))[0] == "var":
            v = cond.left.ref[1]
            vt = resolve(v.ty)
            if v.kind in ("local", "param", "narrow", "global") and isinstance(vt, OptT) and not v.root().captured:
                (f if cond.op == "==" else t).append((v, vt.inner, "opt"))
        elif isinstance(cond, A.Unary) and cond.op == "not":
            a, b = self.narrowings(cond.operand)
            t, f = b, a
        elif isinstance(cond, A.Binary) and cond.op == "and":
            a1, _ = self.narrowings(cond.left)
            a2, _ = self.narrowings(cond.right)
            t = a1 + a2
        elif isinstance(cond, A.Binary) and cond.op == "or":
            _, b1 = self.narrowings(cond.left)
            _, b2 = self.narrowings(cond.right)
            f = b1 + b2
        return t, f

    def apply_narrow(self, v, ty, kind):
        nv = Var(v.name, ty, "narrow", mutable=v.root().mutable, span=v.span, fn=v.root().fn)
        nv.base = v
        nv.narrow = kind
        nv.used = True
        self.scope.vars[v.name] = nv

    def exits_block(self, body):
        """Whether a block always leaves its enclosing block (give/fail/stop/skip)."""
        if not body:
            return False
        last = body[-1]
        if isinstance(last, (A.Give, A.Fail, A.Stop, A.Skip)):
            return True
        return self.terminates(body)

    def st_When(self, s):
        for i, (cond, body) in enumerate(s.branches):
            self.check_cond(cond)
            tn, _ = self.narrowings(cond)
            self.push_scope()
            for v, t, k in tn:
                self.apply_narrow(v, t, k)
            try:
                self.check_stmts(body)
            finally:
                self.pop_scope()
        if s.otherwise is not None:
            self.push_scope()
            if len(s.branches) == 1:
                _, fn_ = self.narrowings(s.branches[0][0])
                for v, t, k in fn_:
                    self.apply_narrow(v, t, k)
            try:
                self.check_stmts(s.otherwise)
            finally:
                self.pop_scope()

    def loop_body(self, body, setup=None):
        self.fn.loop_depth += 1
        self.push_scope("loop")
        try:
            if setup:
                setup()
            self.check_stmts(body)
        finally:
            self.pop_scope()
            self.fn.loop_depth -= 1

    def st_LoopTimes(self, s):
        t = self.check_expr(s.count, INT)
        if not is_int(t) and not isinstance(resolve(t), ErrorT):
            self.error(f"`loop ... times` needs an integer count, not `{resolve(t)}`", s.count.span)
        else:
            s.count = self.coerce(s.count, INT) if self.can_coerce(t, INT) else s.count
        self.loop_body(s.body)

    def st_LoopRange(self, s):
        self.check_expr(s.start)
        self.check_expr(s.stop)
        ty = self.numeric_common(s.start, s.stop, s.span)
        if s.step is not None:
            self.check_expr(s.step, ty)
            ty = self.numeric_common(s.start, s.step, s.span)
            s.stop = self.coerce(s.stop, ty)
        self.default_type(ty)
        ty = resolve(ty)
        if not (isinstance(ty, Prim) and ty.is_numeric) and not isinstance(ty, ErrorT):
            if ty is CHAR:
                pass
            else:
                self.error(f"`loop ... from ... to` needs numbers, not `{ty}`", s.start.span)
        s.start = self.coerce(s.start, ty)
        s.stop = self.coerce(s.stop, ty)
        if s.step is not None:
            s.step = self.coerce(s.step, ty)
            c = self.const_eval(s.step)
            if c == 0:
                self.error("the loop step cannot be zero", s.step.span)
            s.step_const = c
        else:
            s.step_const = None
        s.elem = ty

        def setup():
            v = self.declare(s.var, ty, s.var_span, mutable=False, kind="local")
            v.used = True
            s.vvar = v
        self.loop_body(s.body, setup)

    def st_LoopWhile(self, s):
        if s.cond is not None:
            self.check_cond(s.cond)
        tn = []
        if s.cond is not None and not s.until:
            tn, _ = self.narrowings(s.cond)

        def setup():
            for v, t, k in tn:
                self.apply_narrow(v, t, k)
        self.loop_body(s.body, setup)

    def iter_info(self, it, span, nvars):
        """Return (kind, [var types]) for iterating `it`."""
        t = resolve(it.ty)
        if isinstance(t, ListT) or isinstance(t, ViewT) or isinstance(t, ArrayT):
            k = "list" if isinstance(t, ListT) else ("view" if isinstance(t, ViewT) else "array")
            return k, ([t.elem] if nvars == 1 else [INT, t.elem])
        if isinstance(t, RangeT):
            if nvars != 1:
                self.error("a range gives one value per step", span)
            return "range", [t.elem]
        if t is STR:
            return "str", ([CHAR] if nvars == 1 else [INT, CHAR])
        if isinstance(t, MapT):
            if nvars == 1:
                return "map", [t.k]
            return "map", [t.k, t.v]
        if isinstance(t, SetT):
            return "set", [t.elem]
        if isinstance(t, GenT):
            return "gen", [t.inner]
        if isinstance(t, ChannelT):
            return "chan", [t.inner]
        if isinstance(t, NominalT) and t.info.kind in ("object", "shape"):
            ms = self.find_method(t, "next")
            if ms:
                decl, owner = ms[0]
                fi = self.instantiate(decl, dict(owner.subst), owner)
                rt = resolve(fi.ret)
                if isinstance(rt, OptT):
                    return ("iter", fi), [rt.inner]
                self.error("an iterator's `next()` must give an optional value (`T?`), ending with `empty`",
                           decl.name_span)
                return None, [ERR] * nvars
        if isinstance(t, ErrorT):
            return None, [ERR] * nvars
        self.error(f"cannot iterate over `{t}`", it.span,
                   help="`each` works with lists, arrays, ranges (`1..10`), text, maps, sets, generators and "
                        "objects with a `next()` task")
        return None, [ERR] * nvars

    def st_Each(self, s):
        self.check_expr(s.iterable)
        if len(s.vars) > 2:
            self.error("`each` takes at most two variables", s.span)
        kind, tys = self.iter_info(s.iterable, s.span, len(s.vars))
        if isinstance(resolve(s.iterable.ty), MapT) is False and len(s.vars) == 2 and kind in ("set", "gen", "chan", "range") or \
                (isinstance(kind, tuple) and len(s.vars) == 2):
            self.error("this collection gives one value per step; use a single loop variable", s.span)
            tys = tys[:1] + [ERR]
        s.kind = kind
        if s.parallel:
            return self.check_parallel_each(s, tys)

        def setup():
            s.vvars = []
            for (name, sp), t in zip(s.vars, tys):
                v = self.declare(name, t, sp, mutable=False, kind="local")
                v.used = True
                s.vvars.append(v)
        self.loop_body(s.body, setup)

    def check_parallel_each(self, s, tys):
        if s.kind not in ("list", "range", "array", "view"):
            self.error("`parallel each` works over lists, arrays, views and integer ranges", s.span)
        if s.kind == "range" and not is_int(tys[0]):
            self.error("`parallel loop` needs an integer range", s.span)
        self.check_no_escape(s.body, "parallel each")
        params = []
        names = s.vars
        if len(names) == 1 and s.kind != "range":
            params = [A.Param(names[0][1], "__idx", None), A.Param(names[0][1], names[0][0], None)]
            ptys = [INT, tys[0]]
        elif len(names) == 2:
            params = [A.Param(n[1], n[0], None) for n in names]
            ptys = tys
        else:
            params = [A.Param(names[0][1], names[0][0], None)]
            ptys = tys
        lam = A.Lambda(s.span, params, s.body, None, True)
        self.check_lambda(lam, FuncT(ptys, VOID), parallel=True)
        s.lam = lam
        writes = getattr(lam.fn, "writes", {})
        for v in writes:
            self.error(f"`{v.name}` is assigned inside `parallel each`, which is a data race", s.span,
                       help="each iteration may run on a different thread; write to `results[i]` instead, "
                            "or use an atomic or a mutex")
        for v in getattr(lam.fn, "mutated", {}):
            self.error(f"`{v.name}` is modified inside `parallel each` (e.g. push/insert), which is a data race",
                       s.span, help="collect results per index into a pre-sized list, or use a mutex/channel")

    def check_no_escape(self, body, what):
        def walk(stmts, loop_depth):
            for st in stmts:
                if isinstance(st, A.Give):
                    self.error(f"`give` cannot be used inside `{what}`", st.span)
                elif isinstance(st, (A.Stop, A.Skip)) and loop_depth == 0:
                    self.error(f"`{type(st).__name__.lower()}` cannot jump out of `{what}`", st.span)
                elif isinstance(st, A.When):
                    for _, b in st.branches:
                        walk(b, loop_depth)
                    if st.otherwise:
                        walk(st.otherwise, loop_depth)
                elif isinstance(st, (A.LoopTimes, A.LoopRange, A.LoopWhile, A.Each)):
                    walk(st.body, loop_depth + 1)
                elif isinstance(st, (A.Unsafe, A.Block)):
                    walk(st.body, loop_depth)
                elif isinstance(st, A.Attempt):
                    walk(st.body, loop_depth)
                    walk(st.recover, loop_depth)
                elif isinstance(st, A.Match):
                    for a in st.arms:
                        if isinstance(a.body, list):
                            walk(a.body, loop_depth)
        walk(body, 0)

    def st_Give(self, s):
        fi = self.fn
        if fi.kind in ("main", "init"):
            if s.value is not None:
                t = self.check_expr(s.value, INT)
                if not is_int(t):
                    self.error("`give` at the top level ends the program; it can only give an exit code (int)",
                               s.value.span)
                else:
                    s.value = self.coerce(s.value, INT)
            return
        if fi.kind == "new":
            self.error("`give` is not allowed here", s.span)
            return
        if fi.is_generator:
            if s.value is not None:
                self.error("a generator ends with a plain `give` (values are produced with `yield`)", s.span)
            return
        rt = fi.ret
        if s.value is None:
            r = resolve(rt)
            if isinstance(r, TypeVar):
                self.unify(r, VOID)
            elif r is not VOID and not isinstance(r, ErrorT):
                self.error(f"this task must give a value of type `{r}`", s.span)
            return
        t = self.check_expr(s.value, rt if not isinstance(resolve(rt), TypeVar) else None)
        r = resolve(rt)
        if isinstance(r, TypeVar):
            self.default_type(t)
            if resolve(t) is VOID:
                self.error("this expression has no value to give", s.value.span)
            elif not self.unify(r, t):
                self.error(f"this task gives values of different types: `{zonk(r)}` and `{zonk(t)}`",
                           s.value.span, help="add an explicit return type with `-> type`")
        else:
            if r is VOID:
                self.error("this task does not declare a return type, so `give` cannot have a value",
                           s.value.span, help="add `-> type` after the parameters")
                return
            s.value = self.coerce(s.value, rt, "value")
        if isinstance(resolve(t), PtrT) and not fi.unsafe and not self.in_unsafe() and not fi.is_lambda:
            src = self.ptr_source_var(s.value)
            if isinstance(s.value, A.AddressOf) or (src is not None and src.safe_ptr):
                self.error("cannot give away a pointer to a local variable; it would dangle", s.value.span,
                           help="return the value itself, or allocate it inside `unsafe` with `alloc`")

    def st_Stop(self, s):
        if self.fn.loop_depth == 0:
            self.error("`stop` can only be used inside a loop", s.span)

    def st_Skip(self, s):
        if self.fn.loop_depth == 0:
            self.error("`skip` can only be used inside a loop", s.span)

    def st_Match(self, s):
        st = self.check_expr(s.subject)
        self.default_type(st)
        st = resolve(st)
        for arm in s.arms:
            self.push_scope()
            try:
                self.check_arm_patterns(arm, st)
                self.check_stmts(arm.body)
            finally:
                self.pop_scope()
        s.exhaustive = self.check_exhaustive(s.arms, st, s.span, required=False)

    def check_arm_patterns(self, arm, st):
        for p in arm.patterns:
            names = []
            self.check_pattern(p, st, names)
            if len(arm.patterns) > 1 and names:
                self.error("patterns with alternatives (`a, b =>`) cannot bind names", p.span)
        if arm.guard is not None:
            self.check_cond(arm.guard)

    def check_pattern(self, p, ty, names):
        ty = resolve(ty)
        if isinstance(p, A.PWild):
            return
        if isinstance(p, A.PEmpty):
            if not isinstance(ty, (OptT, PtrT)) and not isinstance(ty, ErrorT):
                self.error(f"`empty` can only match optional values, not `{ty}`", p.span)
            return
        if isinstance(p, A.PBind):
            if p.type is not None:
                tt = self.resolve_type(p.type)
                p.bind_ty = tt
                if isinstance(ty, UnionT):
                    if ty.tag_of(tt) < 0:
                        self.error(f"`{tt}` is not one of the types in `{ty}`", p.span)
                elif isinstance(ty, OptT) and resolve(ty.inner) == tt:
                    pass
                elif isinstance(ty, NominalT) and ty.info.kind in ("object", "trait"):
                    pass
                else:
                    self.error(f"a typed pattern needs a union, optional or object subject, not `{ty}`", p.span)
                v = self.declare(p.name, tt, p.span, mutable=False, kind="local")
                v.used = True
                p.var = v
                names.append(p.name)
                return
            if is_enum(ty):
                for i, (vn, vv, vf) in enumerate(ty.info.variants):
                    if vn == p.name:
                        p.variant = i
                        if vf:
                            self.error(f"choice `{vn}` carries data; match it as `{vn}(...)`", p.span)
                        return
            c = self.lookup_var(p.name, mark_used=False)
            if c is not None and c.const_value is not None:
                p.const = c
                return
            if p.name[0].isupper() and is_enum(ty):
                self.error(f"`{ty}` has no choice named `{p.name}`", p.span,
                           help=self.suggest_from(p.name, [v[0] for v in ty.info.variants]))
                return
            bt = ty.inner if isinstance(ty, OptT) else ty
            v = self.declare(p.name, bt, p.span, mutable=False, kind="local")
            v.used = True
            p.var = v
            p.unwrap = isinstance(ty, OptT)
            names.append(p.name)
            return
        if isinstance(p, A.PValue):
            exp = ty if not isinstance(ty, OptT) else ty.inner
            self.check_expr(p.value, exp)
            p.value = self.coerce(p.value, exp, "pattern")
            p.unwrap = isinstance(ty, OptT)
            r = resolve(exp)
            if not (isinstance(r, (Prim, StrT)) or is_enum(r)) and not isinstance(r, ErrorT):
                self.error(f"cannot match `{r}` against a value pattern", p.span)
            return
        if isinstance(p, A.PRange):
            exp = ty
            self.check_expr(p.lo, exp)
            self.check_expr(p.hi, exp)
            p.lo = self.coerce(p.lo, exp, "pattern")
            p.hi = self.coerce(p.hi, exp, "pattern")
            if not (is_numeric(exp) or resolve(exp) is CHAR) and not isinstance(resolve(exp), ErrorT):
                self.error(f"range patterns need numbers or characters, not `{exp}`", p.span)
            return
        if isinstance(p, A.PVariant):
            if not is_enum(ty):
                if not isinstance(ty, ErrorT):
                    self.error(f"`{p.name}(...)` patterns need a `choices` value, not `{ty}`", p.span)
                return
            if p.enum is not None and p.enum != ty.info.name:
                self.error(f"pattern names `{p.enum}` but the value is `{ty}`", p.span)
            idx = next((i for i, v in enumerate(ty.info.variants) if v[0] == p.name), -1)
            if idx < 0:
                self.error(f"`{ty}` has no choice named `{p.name}`", p.span,
                           help=self.suggest_from(p.name, [v[0] for v in ty.info.variants]))
                return
            p.variant = idx
            fields = ty.info.variants[idx][2]
            if p.subpats is not None:
                if fields is None:
                    self.error(f"choice `{p.name}` carries no data", p.span)
                    return
                if len(p.subpats) != len(fields):
                    self.error(f"choice `{p.name}` has {len(fields)} field(s) but the pattern lists {len(p.subpats)}",
                               p.span)
                for sp, (fn, ft) in zip(p.subpats, fields):
                    self.check_pattern(sp, ft, names)
            return
        if isinstance(p, A.PTuple):
            if not isinstance(ty, TupleT) or len(ty.elems) != len(p.items):
                if not isinstance(ty, ErrorT):
                    self.error(f"tuple pattern with {len(p.items)} items does not match `{ty}`", p.span)
                return
            for sp, et in zip(p.items, ty.elems):
                self.check_pattern(sp, et, names)
            return

    def pattern_covers_all(self, p):
        return isinstance(p, A.PWild) or (isinstance(p, A.PBind) and getattr(p, "var", None) is not None and
                                          not getattr(p, "unwrap", False) and p.type is None)

    def check_exhaustive(self, arms, ty, span, required):
        ty = resolve(ty)
        unguarded = [a for a in arms if a.guard is None]
        for a in unguarded:
            if any(self.pattern_covers_all(p) for p in a.patterns):
                return True
        if is_enum(ty):
            covered = set()
            for a in unguarded:
                for p in a.patterns:
                    if getattr(p, "variant", None) is not None and (
                            not isinstance(p, A.PVariant) or p.subpats is None or
                            all(self.pattern_covers_all(sp) for sp in p.subpats)):
                        covered.add(p.variant)
                    if isinstance(p, A.PValue) and isinstance(p.value, A.Member) and \
                            getattr(p.value, "mkind", None) == "enum":
                        covered.add(p.value.vindex)
            missing = [v[0] for i, v in enumerate(ty.info.variants) if i not in covered]
            if not missing:
                return True
            if required or len(missing) < len(ty.info.variants):
                self.error(f"match does not cover every choice of `{ty}`: missing {', '.join(f'`{m}`' for m in missing)}",
                           span, help="add the missing arms or a `default =>` arm")
            return False
        if ty is BOOL:
            vals = set()
            for a in unguarded:
                for p in a.patterns:
                    if isinstance(p, A.PValue) and isinstance(p.value, A.BoolLit):
                        vals.add(p.value.value)
            if vals == {True, False}:
                return True
        if isinstance(ty, OptT):
            has_empty = any(isinstance(p, A.PEmpty) for a in unguarded for p in a.patterns)
            has_bind = any(isinstance(p, A.PBind) and getattr(p, "unwrap", False) for a in unguarded for p in a.patterns)
            if has_empty and has_bind:
                return True
        if required:
            self.error("this `match` gives a value, so it must cover every case", span,
                       help="add a `default => ...` arm")
        return False

    def st_Attempt(self, s):
        self.fn.attempt_depth += 1
        try:
            self.check_block(s.body, "attempt")
        finally:
            self.fn.attempt_depth -= 1
        self.push_scope()
        try:
            et = self.error_type or STR
            if s.err_name:
                v = self.declare(s.err_name, et, s.span, mutable=False, kind="local")
                v.used = True
                s.err_var = v
            else:
                s.err_var = None
            self.check_stmts(s.recover)
        finally:
            self.pop_scope()

    def st_Defer(self, s):
        def walk(st):
            if isinstance(st, (A.Give, A.Stop, A.Skip)):
                self.error(f"`{type(st).__name__.lower()}` cannot be used inside `defer`", st.span)
            for attr in ("body", "recover", "otherwise"):
                b = getattr(st, attr, None)
                if isinstance(b, list):
                    for x in b:
                        walk(x)
            if isinstance(st, A.When):
                for _, b in st.branches:
                    for x in b:
                        walk(x)
        walk(s.stmt)
        if isinstance(s.stmt, A.Block):
            self.check_block(s.stmt.body)
        else:
            self.push_scope()
            self.check_stmt(s.stmt)
            self.pop_scope()

    def st_Parallel(self, s):
        s.lambdas = []
        branch_caps = []
        for st in s.body:
            if isinstance(st, A.Assign) and getattr(st, "op", None) is None and isinstance(st.target, A.Name) \
                    and self.lookup_var(st.target.name, mark_used=False) is None:
                self.error("variables declared inside `parallel` are not visible afterwards; declare them before the block",
                           st.span, help=f"e.g. `{st.target.name} = ...` before `parallel`, then assign inside")
            self.check_no_escape([st], "parallel")
            lam = A.Lambda(st.span, [], [st], None, True)
            self.check_lambda(lam, FuncT([], VOID), parallel=True)
            s.lambdas.append(lam)
            writes = dict(getattr(lam.fn, "writes", {}))
            writes.update(getattr(lam.fn, "mutated", {}))
            branch_caps.append((list(lam.fn.captures), list(writes)))
        for i, (caps_i, w_i) in enumerate(branch_caps):
            for j, (caps_j, w_j) in enumerate(branch_caps):
                if i < j:
                    race = [v for v in w_i if v in caps_j]
                    race += [v for v in w_j if v in caps_i and v not in race]
                    for v in race:
                        self.error(f"data race: `{v.name}` is modified in one `parallel` branch and used in another",
                                   s.body[j].span, help="give each branch its own variable, or use an atomic/mutex")

    def st_Unsafe(self, s):
        self.check_block(s.body, "unsafe")

    def st_Block(self, s):
        self.check_block(s.body)

    def st_Free(self, s):
        t = self.check_expr(s.expr)
        if not self.in_unsafe():
            self.error("`free` is only allowed inside an `unsafe` block", s.span,
                       help="wrap manual memory management in `unsafe ... end`")
        if not isinstance(resolve(t), PtrT) and not isinstance(resolve(t), ErrorT):
            self.error(f"`free` needs a pointer from `alloc`, not `{resolve(t)}`", s.expr.span)

    def make_error_value(self, e):
        """Turn `fail "text"` into an Error object construction."""
        t = resolve(e.ty)
        if t is STR:
            if self.error_type is None:
                return e
            call = A.Call(e.span, A.Name(e.span, "Error"), [A.Arg(e.span, e, "message")])
            call.callee._prechecked = True
            self.check_expr(call)
            return call
        if is_object(t) and self.error_type is not None:
            self.ensure_fields(t)
            if t.is_subclass_of(self.error_type):
                return self.coerce(e, self.error_type)
        if not isinstance(t, ErrorT):
            self.error(f"`fail` needs a message (str) or an `Error` object, not `{t}`", e.span,
                       help='write `fail "what went wrong"` or define `object MyError from Error`')
        return e

    def st_Fail(self, s):
        self.check_expr(s.value, STR if isinstance(s.value, (A.StrLit, A.Interp)) else None)
        s.value = self.make_error_value(s.value)
        if self.fn.attempt_depth == 0:
            self.fn.fails_directly = True

    def st_Yield(self, s):
        fi = self.fn
        if fi.is_lambda and not fi.parallel and not getattr(fi, "expr_lambda", False):
            if not fi.is_generator:
                fi.is_generator = True
                rt = resolve(fi.ret)
                if isinstance(rt, GenT):
                    fi.yield_type = rt.inner
                elif isinstance(rt, TypeVar):
                    fi.yield_type = TypeVar(origin=s.span)
                    self.unify(rt, GenT(fi.yield_type))
                else:
                    fi.yield_type = TypeVar(origin=s.span)
                    self.error("a task that uses `yield` must declare `-> Generator<T>` or omit the return type",
                               s.span)
            t = self.check_expr(s.value, fi.yield_type)
            self.default_type(t)
            s.value = self.coerce(s.value, fi.yield_type)
            return
        if fi.kind != "fn" or fi.is_lambda:
            self.error("`yield` can only be used inside a task", s.span)
            self.check_expr(s.value)
            return
        if not fi.is_generator:
            fi.is_generator = True
            fi.yield_type = TypeVar(origin=s.span)
            if not isinstance(resolve(fi.ret), TypeVar):
                rt = resolve(fi.ret)
                if isinstance(rt, GenT):
                    fi.yield_type = rt.inner
                else:
                    self.error("a task that uses `yield` must declare `-> Generator<T>` or omit the return type",
                               s.span)
            else:
                self.unify(fi.ret, VOID)
        t = self.check_expr(s.value, fi.yield_type)
        self.default_type(t)
        s.value = self.coerce(s.value, fi.yield_type)

    def st_Wait(self, s):
        e = A.WaitExpr(s.span, s.expr)
        self.check_expr(e)
        s.wexpr = e

    def st_FuncDecl(self, s):
        # nested task: a named local closure
        if s.type_params:
            self.error("nested tasks cannot have type parameters; move it to the top level", s.name_span)
        lam = A.Lambda(s.span, s.params, s.body, s.ret, True)
        ptys = []
        for p in s.params:
            ptys.append(self.resolve_type(p.type) if p.type else TypeVar(origin=p.span))
        rt = self.resolve_type(s.ret) if s.ret else TypeVar(origin=s.name_span)
        ft = FuncT(ptys, rt)
        v = self.declare(s.name, ft, s.name_span, mutable=False, kind="local")
        v.used = True
        self.check_lambda(lam, ft, named=s.name)
        s.var = v
        s.lam = lam

    def st_TypeDecl(self, s):
        self.error(f"`{s.kind}` declarations must be at the top level of a file", s.name_span)

    def st_EnumDecl(self, s):
        self.error("`choices` declarations must be at the top level of a file", s.name_span)

    def st_AliasDecl(self, s):
        self.error("`alias` declarations must be at the top level of a file", s.span)

    def st_UseDecl(self, s):
        self.error("`use` must be at the top level of a file", s.span)

    def st_ForeignBlock(self, s):
        self.error("`foreign` blocks must be at the top level of a file", s.span)

    # ================================================================ expressions
    def check_expr(self, e, expected=None):
        if getattr(e, "_checked", False):
            return e.ty
        m = getattr(self, "ex_" + type(e).__name__)
        t = m(e, expected)
        e.ty = t if t is not None else ERR
        e._checked = True
        return e.ty

    def ex_IntLit(self, e, exp):
        r = resolve(exp) if exp is not None else None
        if isinstance(r, Prim) and r.is_numeric:
            if r.is_int:
                lo, hi = int_range(r)
                if not (lo <= e.value <= hi):
                    self.error(f"the number {e.value} does not fit in `{r}` (range {lo} to {hi})", e.span)
            return r
        if isinstance(r, OptT) and isinstance(resolve(r.inner), Prim) and resolve(r.inner).is_numeric:
            return self.ex_IntLit(e, r.inner)
        if not (-(1 << 63) <= e.value < (1 << 64)):
            self.error("integer literal is too large", e.span)
        return self.lit_tv("int", e.span)

    def ex_FloatLit(self, e, exp):
        r = resolve(exp) if exp is not None else None
        if isinstance(r, Prim) and r.is_float:
            return r
        return self.lit_tv("float", e.span)

    def ex_BoolLit(self, e, exp):
        return BOOL

    def ex_CharLit(self, e, exp):
        return CHAR

    def ex_StrLit(self, e, exp):
        return STR

    def ex_Interp(self, e, exp):
        for p in e.parts:
            if not isinstance(p, str):
                t = self.check_expr(p)
                self.default_type(t)
                if resolve(t) is VOID:
                    self.error("this expression has no value to put in text", p.span)
        return STR

    def ex_EmptyLit(self, e, exp):
        r = resolve(exp) if exp is not None else None
        if isinstance(r, (OptT, PtrT)):
            return r
        return OptT(TypeVar(origin=e.span))

    def ex_Me(self, e, exp):
        f = self.fn_root()
        v = self.scope.lookup("me")
        if v is None or f is None or f.static:
            if f is not None and f.static:
                self.error("`me` is not available when a task is called on the type itself", e.span)
            else:
                self.error("`me` can only be used inside the tasks of an object or shape", e.span)
            return ERR
        self.note_capture(v)
        v.used = True
        e.ref = ("var", v)
        return v.ty

    def suggest(self, name):
        s = did_you_mean(name, self.visible_names())
        return f"did you mean `{s}`?" if s else None

    def suggest_from(self, name, names):
        s = did_you_mean(name, names)
        return f"did you mean `{s}`?" if s else None

    def ex_Name(self, e, exp):
        v = self.lookup_var(e.name, e.span)
        if v is not None:
            e.ref = ("var", v)
            if v.const_value is not None and not isinstance(v.const_value, str):
                e.const = v.const_value
            return v.ty
        f = self.me_field(e.name)
        if f is not None:
            me, nt, idx = f
            self.note_capture(me)
            e.ref = ("field", me, nt, idx)
            return nt.fields[idx][1]
        sym = self.lookup_symbol(e.name)
        if sym is None and not e.name.startswith("_"):
            # module-level variables of imported modules (e.g. `PI` after `use math`)
            for m in self.module.imports:
                gv = m.scope.vars.get(e.name) if m.scope is not None else None
                if gv is not None:
                    gv.used = True
                    e.ref = ("var", gv)
                    if gv.const_value is not None and not isinstance(gv.const_value, str):
                        e.const = gv.const_value
                    return gv.ty
        if isinstance(sym, OverloadSet):
            return self.function_value(e, sym, exp)
        if isinstance(sym, TypeInfo):
            if sym.kind == "enum":
                self.error(f"`{e.name}` is a `choices` type; pick one choice, e.g. `{e.name}.{sym.decl.variants[0].name if sym.decl.variants else 'X'}`", e.span)
            else:
                self.error(f"`{e.name}` is a type, not a value", e.span,
                           help=f"create a value with `{e.name}(...)`")
            return ERR
        if isinstance(sym, ModuleRef):
            self.error(f"`{e.name}` is a module; use `{e.name}.something`", e.span)
            return ERR
        # unqualified enum choice when the expected type is an enum
        r = resolve(exp) if exp is not None else None
        if is_enum(r):
            for i, (vn, vv, vf) in enumerate(r.info.variants):
                if vn == e.name and vf is None:
                    e.ref = ("enum", r, i)
                    return r
        if e.name in BUILTIN_FUNCS:
            self.error(f"built-in `{e.name}` can only be called, e.g. `{e.name}(x)`", e.span,
                       help=f"for limits use `{e.name}.min` / `{e.name}.max`" if e.name in PRIM_NAMES else None)
            return ERR
        help = self.suggest(e.name)
        if e.name in ("true", "True", "TRUE"):
            help = "booleans are written `true` and `false`"
        elif e.name in ("null", "nil", "None", "undefined"):
            help = "Soarer uses `empty` for missing values"
        elif e.name in ("this", "self"):
            help = "inside tasks of an object, the current instance is `me`"
        help = self.std_hint(e.name) or help
        self.error(f"unknown name `{e.name}`", e.span, help=help)
        return ERR

    def function_value(self, e, sym, exp):
        r = resolve(exp) if exp is not None else None
        cands = sym.decls
        if len(cands) > 1 and isinstance(r, FuncT):
            cands = [d for d in cands if len(d.params) == len(r.params)]
        if len(cands) != 1:
            self.error(f"`{sym.name}` is overloaded; cannot pick one as a value here", e.span,
                       help="wrap it in a lambda, e.g. `x => f(x)`")
            return ERR
        d = cands[0]
        subst = {}
        if d.type_params or any(p.type is None for p in d.params):
            if isinstance(r, FuncT) and len(r.params) == len(d.params) and not any(has_tvars(p) for p in r.params):
                for i, (p, pt) in enumerate(zip(d.params, r.params)):
                    if p.type is None:
                        subst[f"${i}"] = zonk(pt)
                    elif isinstance(p.type, A.TName) and p.type.name in [tp.name for tp in d.type_params]:
                        subst[p.type.name] = zonk(pt)
                if any(tp.name not in subst for tp in d.type_params):
                    self.error(f"cannot use generic task `{d.name}` as a value here", e.span,
                               help="wrap it in a lambda with typed parameters")
                    return ERR
            else:
                self.error(f"task `{d.name}` has untyped (generic) parameters, so its type is not known here",
                           e.span, help="wrap it in a lambda, e.g. `(x: int) => f(x)`, or give the parameters types")
                return ERR
        fi = self.instantiate(d, subst)
        if fi.foreign:
            e.ref = ("fn", fi)
            return FuncT([p.ty for p in fi.params], fi.ret)
        e.ref = ("fn", fi)
        self.note_call(fi, unknown=True)
        return FuncT([p.ty for p in fi.params], fi.ret)

    def ex_ListLit(self, e, exp):
        r = resolve(exp) if exp is not None else None
        if isinstance(r, ArrayT):
            e.is_array = True
            if len(e.items) != r.n and not (len(e.items) == 1 and False):
                self.error(f"array of size {r.n} needs {r.n} values but {len(e.items)} were given", e.span)
            for i, it in enumerate(e.items):
                self.check_expr(it, r.elem)
                e.items[i] = self.coerce(it, r.elem)
            return r
        if isinstance(r, ViewT):
            r = ListT(r.elem)
        if isinstance(r, OptT) and isinstance(resolve(r.inner), ListT):
            r = resolve(r.inner)
        elem = r.elem if isinstance(r, ListT) else None
        if not e.items:
            return ListT(elem if elem is not None else TypeVar(origin=e.span))
        if elem is None:
            first = self.check_expr(e.items[0])
            elem = first
            # find a common type (e.g. [1, 2.5])
            for it in e.items[1:]:
                t = self.check_expr(it, elem)
                if not self.can_coerce(t, elem) and self.can_coerce(elem, t):
                    elem = t
        for i, it in enumerate(e.items):
            self.check_expr(it, elem)
            e.items[i] = self.coerce(it, elem, "list element")
        self.default_type(elem)
        return ListT(elem)

    def ex_MapLit(self, e, exp):
        r = resolve(exp) if exp is not None else None
        if isinstance(r, OptT):
            r = resolve(r.inner)
        if not e.keys:
            if isinstance(r, SetT):
                e.is_set = True
                return r
            if isinstance(r, MapT):
                return r
            return MapT(TypeVar(origin=e.span), TypeVar(origin=e.span))
        kt = r.k if isinstance(r, MapT) else None
        vt = r.v if isinstance(r, MapT) else None
        if kt is None:
            kt = self.check_expr(e.keys[0])
            self.default_type(kt)
        if vt is None:
            vt = self.check_expr(e.vals[0])
            for it in e.vals[1:]:
                t = self.check_expr(it, vt)
                if not self.can_coerce(t, vt) and self.can_coerce(vt, t):
                    vt = t
            self.default_type(vt)
        self.check_hashable(kt, e.keys[0].span)
        for i in range(len(e.keys)):
            self.check_expr(e.keys[i], kt)
            e.keys[i] = self.coerce(e.keys[i], kt, "key")
            self.check_expr(e.vals[i], vt)
            e.vals[i] = self.coerce(e.vals[i], vt, "value")
        return MapT(kt, vt)

    def ex_SetLit(self, e, exp):
        r = resolve(exp) if exp is not None else None
        et = r.elem if isinstance(r, SetT) else None
        if et is None:
            et = self.check_expr(e.items[0])
            self.default_type(et)
        self.check_hashable(et, e.items[0].span)
        for i, it in enumerate(e.items):
            self.check_expr(it, et)
            e.items[i] = self.coerce(it, et, "set element")
        return SetT(et)

    def ex_TupleLit(self, e, exp):
        r = resolve(exp) if exp is not None else None
        if not e.items:
            return TupleT([])
        tys = []
        for i, it in enumerate(e.items):
            et = r.elems[i] if isinstance(r, TupleT) and i < len(r.elems) else None
            t = self.check_expr(it, et)
            if et is not None:
                e.items[i] = self.coerce(it, et)
                tys.append(et)
            else:
                self.default_type(t)
                tys.append(t)
        return TupleT(tys)

    def ex_Unary(self, e, exp):
        if e.op == "not":
            self.check_cond(e.operand)
            return BOOL
        t = self.check_expr(e.operand, exp)
        r = resolve(t)
        if isinstance(r, VecT):
            if e.op == "-" and r.elem.kind != "uint" or e.op == "~" and r.elem.is_int:
                return r
            self.error(f"operator `{e.op}` cannot be applied to `{r}`", e.span)
            return ERR
        if e.op == "-":
            if is_numeric(r):
                if isinstance(r, Prim) and r.kind == "uint":
                    self.error(f"cannot negate an unsigned `{r}`", e.span)
                return t
            if isinstance(r, NominalT):
                fi = self.operator_method(r, "op-", [], e.span)
                if fi is not None:
                    e.method = fi
                    return fi.ret
            if isinstance(r, TypeVar):
                self.fn.deferred.append(lambda: self.recheck_unary(e))
                return t
        if e.op == "~":
            if is_int(r):
                return t
            if isinstance(r, NominalT):
                fi = self.operator_method(r, "op~", [], e.span)
                if fi is not None:
                    e.method = fi
                    return fi.ret
        if not isinstance(r, ErrorT):
            self.error(f"operator `{e.op}` cannot be applied to `{r}`", e.span)
        return ERR

    def recheck_unary(self, e):
        r = resolve(e.operand.ty)
        if not is_numeric(r) and not isinstance(r, ErrorT):
            self.error(f"operator `{e.op}` cannot be applied to `{zonk(r)}`", e.span)

    def operator_method(self, nt, name, args, span):
        ms = self.find_method(nt, name)
        for decl, owner in ms:
            ps = [p for p in decl.params]
            if len(ps) != len(args):
                continue
            ok = True
            subst = dict(owner.subst)
            for i, (p, a) in enumerate(zip(ps, args)):
                if p.type is None:
                    subst[f"${i}"] = zonk(a.ty)
                    self.default_type(a.ty)
                    subst[f"${i}"] = zonk(a.ty)
                else:
                    pt = self.resolve_type(p.type, subst, decl.module)
                    if not self.can_coerce(a.ty, pt):
                        ok = False
                        break
            if ok:
                fi = self.instantiate(decl, subst, owner)
                for i, p in enumerate(fi.params):
                    args[i] = self.coerce(args[i], p.ty)
                self.note_call(fi)
                return fi
        return None

    def free_operator(self, name, left, right):
        sym = self.lookup_symbol("op" + name)
        if not isinstance(sym, OverloadSet):
            return None
        for d in sym.decls:
            if len(d.params) != 2 or any(p.type is None for p in d.params) or d.type_params:
                continue
            pts = [self.resolve_type(p.type, {}, d.module) for p in d.params]
            if self.can_coerce(left.ty, pts[0]) and self.can_coerce(right.ty, pts[1]):
                fi = self.instantiate(d, {})
                self.note_call(fi)
                return fi
        return None

    def numeric_common(self, a, b, span, op=None):
        ta, tb = resolve(a.ty), resolve(b.ty)
        if isinstance(ta, ErrorT) or isinstance(tb, ErrorT):
            return ERR
        if isinstance(ta, TypeVar) and isinstance(tb, TypeVar):
            self.unify(ta, tb)
            return ta
        if isinstance(ta, TypeVar):
            if ta.kind == "float" and isinstance(tb, Prim) and tb.is_int:
                self.unify(ta, FLOAT)
                return FLOAT
            if self.try_unify(ta, tb):
                return tb
            return ERR
        if isinstance(tb, TypeVar):
            if tb.kind == "float" and isinstance(ta, Prim) and ta.is_int:
                self.unify(tb, FLOAT)
                return FLOAT
            if self.try_unify(tb, ta):
                return ta
            return ERR
        if ta == tb:
            return ta
        if isinstance(ta, Prim) and isinstance(tb, Prim) and ta.is_numeric and tb.is_numeric:
            if ta.is_float or tb.is_float:
                if ta.is_float and tb.is_float:
                    return ta if ta.bits >= tb.bits else tb
                return ta if ta.is_float else tb
            if self.widens(ta, tb):
                return tb
            if self.widens(tb, ta):
                return ta
            self.error(f"cannot mix `{ta}` and `{tb}` in arithmetic", span,
                       help=f"convert one side explicitly, e.g. `x as {tb}`")
            return ERR
        return ERR

    def ex_Binary(self, e, exp):
        return self.check_binary(e, exp)

    def check_binary(self, e, exp=None, compound=False):
        op = e.op
        if op in ("and", "or"):
            self.check_cond(e.left)
            # narrowing from the left side applies to the right side of `and`
            tn, fn_ = self.narrowings(e.left)
            self.push_scope()
            for v, t, k in (tn if op == "and" else fn_):
                self.apply_narrow(v, t, k)
            try:
                self.check_cond(e.right)
            finally:
                self.pop_scope()
            return BOOL
        if op == "??":
            lt = self.check_expr(e.left)
            r = resolve(lt)
            if isinstance(r, TypeVar) and r.kind is None:
                rt = self.check_expr(e.right)
                self.unify(r, OptT(rt))
                r = resolve(lt)
            if not isinstance(r, OptT):
                if not isinstance(r, ErrorT):
                    self.error(f"`??` needs an optional value on the left, but this is `{r}`", e.left.span,
                               help="`??` provides a fallback for values that may be `empty`")
                self.check_expr(e.right)
                return ERR
            rt = self.check_expr(e.right, r.inner)
            if isinstance(resolve(rt), OptT):
                e.right = self.coerce(e.right, r)
                return r
            e.right = self.coerce(e.right, r.inner)
            return r.inner
        lt = self.check_expr(e.left, exp if op in ("+", "-", "*", "/", "%", "**", "&", "|", "^") else None)
        rexp = lt if is_numeric(lt) or resolve(lt) in (STR, CHAR) or is_enum(lt) else None
        if op in ("<<", ">>"):
            rexp = None
        if op == "in":
            rexp = None
        if isinstance(e.right, A.EmptyLit):
            rexp = lt
        rt = self.check_expr(e.right, rexp)
        l, r = resolve(lt), resolve(rt)
        if isinstance(l, ErrorT) or isinstance(r, ErrorT):
            return ERR if op not in ("==", "!=", "<", ">", "<=", ">=", "in") else BOOL
        # operator overloading
        if isinstance(l, NominalT) and l.info.kind in ("object", "shape") or \
                isinstance(r, NominalT) and r.info.kind in ("object", "shape"):
            res = self.overloaded_binary(e, l, r)
            if res is not None:
                return res
        if isinstance(l, VecT) or isinstance(r, VecT):
            return self.vec_binary(e, op, l, r)
        if op in ("+", "-", "*", "/", "%", "**"):
            if is_numeric(l) and is_numeric(r):
                ct = self.numeric_common(e.left, e.right, e.span, op)
                if isinstance(resolve(ct), ErrorT):
                    if not self.r.error_count:
                        self.error(f"operator `{op}` cannot combine `{l}` and `{r}`", e.span)
                    return ERR
                e.left = self.coerce(e.left, ct)
                e.right = self.coerce(e.right, ct)
                return ct
            if op == "+" and l is STR and r is STR:
                return STR
            if op == "+" and isinstance(l, ListT) and isinstance(r, ListT) and self.unify(l.elem, r.elem):
                return l
            if op in ("+", "-") and isinstance(l, PtrT) and is_int(r):
                if not self.in_unsafe():
                    self.error("pointer arithmetic is only allowed inside `unsafe`", e.span)
                e.right = self.coerce(e.right, INT)
                return l
            if isinstance(l, TypeVar) and l.kind is None or isinstance(r, TypeVar) and r.kind is None:
                self.unify(l, r)
                self.fn.deferred.append(lambda: self.recheck_binary(e))
                return lt
            help = None
            if op == "+" and (l is STR or r is STR):
                help = 'use interpolation to build text: "Score: $score"  or convert with str(x)'
            self.error(f"operator `{op}` cannot be applied to `{l}` and `{r}`", e.span, help=help)
            return ERR
        if op in ("&", "|", "^", "<<", ">>"):
            if op in ("<<", ">>") and is_int(l) and is_int(r):
                self.default_type(rt)
                e.right = self.coerce(e.right, l) if self.can_coerce(r, l) else self.cast_node(e.right, l)
                return lt
            if is_int(l) and is_int(r):
                ct = self.numeric_common(e.left, e.right, e.span, op)
                e.left = self.coerce(e.left, ct)
                e.right = self.coerce(e.right, ct)
                return ct
            if l is BOOL and r is BOOL and op in ("&", "|", "^"):
                return BOOL
            if isinstance(l, SetT) and isinstance(r, SetT) and op in ("|", "&") and self.unify(l, r):
                return l
            self.error(f"bitwise operator `{op}` needs integers, not `{l}` and `{r}`", e.span,
                       help="use `and` / `or` for logic" if l is BOOL or r is BOOL else None)
            return ERR
        if op in ("==", "!="):
            if isinstance(e.right, A.EmptyLit) or isinstance(e.left, A.EmptyLit):
                other = l if isinstance(e.right, A.EmptyLit) else r
                if not isinstance(other, (OptT, PtrT, TypeVar)):
                    self.error(f"comparing a `{other}` with `empty` is always {op == '!='}; "
                               f"only optional values (`T?`) can be empty", e.span)
                e.cmp = "empty"
                return BOOL
            if is_numeric(l) and is_numeric(r):
                ct = self.numeric_common(e.left, e.right, e.span)
                e.left = self.coerce(e.left, ct)
                e.right = self.coerce(e.right, ct)
                return BOOL
            if self.try_unify(l, r) or self.can_coerce(r, l):
                if not self.try_unify(l, r):
                    e.right = self.coerce(e.right, l)
                if isinstance(l, FuncT):
                    self.error("tasks cannot be compared", e.span)
                return BOOL
            if self.can_coerce(l, r):
                e.left = self.coerce(e.left, r)
                return BOOL
            if isinstance(l, OptT) and self.can_coerce(r, l.inner):
                e.right = self.coerce(e.right, l)
                return BOOL
            self.error(f"cannot compare `{l}` with `{r}`", e.span)
            return BOOL
        if op in ("<", ">", "<=", ">="):
            if is_numeric(l) and is_numeric(r):
                ct = self.numeric_common(e.left, e.right, e.span)
                e.left = self.coerce(e.left, ct)
                e.right = self.coerce(e.right, ct)
                return BOOL
            if (l is STR and r is STR) or (l is CHAR and r is CHAR) or (is_enum(l) and l == r and not l.info.has_payload):
                return BOOL
            if isinstance(l, TypeVar) or isinstance(r, TypeVar):
                self.unify(l, r)
                self.fn.deferred.append(lambda: self.recheck_binary(e))
                return BOOL
            self.error(f"cannot order `{l}` and `{r}` with `{op}`", e.span)
            return BOOL
        if op == "in":
            if isinstance(r, (ListT, ArrayT, SetT, ViewT)):
                e.left = self.coerce(e.left, r.elem)
                return BOOL
            if isinstance(r, MapT):
                e.left = self.coerce(e.left, r.k)
                return BOOL
            if isinstance(r, RangeT):
                e.left = self.coerce(e.left, r.elem)
                return BOOL
            if r is STR:
                if l is CHAR or l is STR:
                    return BOOL
                self.error("`in` on text needs a `str` or `char` on the left", e.left.span)
                return BOOL
            self.error(f"`in` needs a collection on the right, not `{r}`", e.right.span)
            return BOOL
        self.error(f"unknown operator `{op}`", e.span)
        return ERR

    def cast_node(self, e, ty):
        c = A.Cast(e.span, e, None)
        c.ty = ty
        c._checked = True
        c.ckind = "num"
        return c

    def recheck_binary(self, e):
        l = resolve(e.left.ty)
        if e.op in ("+", "-", "*", "/", "%", "**"):
            if is_numeric(l) or (e.op == "+" and l in (STR,)) or (e.op == "+" and isinstance(l, ListT)):
                return
            if isinstance(l, NominalT):
                fi = self.operator_method(l, "op" + e.op, [e.right], e.span)
                if fi is not None:
                    e.method = fi
                    return
        elif e.op in ("<", ">", "<=", ">="):
            if is_numeric(l) or l in (STR, CHAR):
                return
        if not isinstance(l, (ErrorT,)):
            self.error(f"operator `{e.op}` cannot be applied to `{zonk(l)}`", e.span,
                       help="add type annotations to the lambda parameters")

    def overloaded_binary(self, e, l, r):
        op = e.op
        name = {"!=": "==", ">": "<", "<=": "<", ">=": "<"}.get(op, op)
        swap = op in (">", "<=")
        negate = op in ("!=", "<=", ">=")
        recv, other = (e.right, e.left) if swap else (e.left, e.right)
        rt = resolve(recv.ty)
        if isinstance(rt, NominalT) and rt.info.kind in ("object", "shape"):
            args = [other]
            fi = self.operator_method(rt, "op" + name, args, e.span)
            if fi is not None:
                if swap:
                    e.left = args[0]
                else:
                    e.right = args[0]
                e.method = fi
                e.swap = swap
                e.negate = negate
                return BOOL if name in ("==", "<") else fi.ret
        fi = self.free_operator(name, recv, other)
        if fi is not None:
            e.method = fi
            e.swap = swap
            e.negate = negate
            e.free_op = True
            return BOOL if name in ("==", "<") else fi.ret
        if op in ("==", "!="):
            lt, rt2 = resolve(e.left.ty), resolve(e.right.ty)
            if isinstance(e.right, A.EmptyLit):
                return None
            if lt == rt2 or self.can_coerce(rt2, lt):
                e.right = self.coerce(e.right, lt)
                if is_shape(lt):
                    e.cmp = "struct"
                elif is_object(lt):
                    e.cmp = "identity"
                return BOOL
            if self.can_coerce(lt, rt2):
                e.left = self.coerce(e.left, rt2)
                e.cmp = "identity" if is_object(rt2) else "struct"
                return BOOL
        if isinstance(resolve(e.left.ty), NominalT) or isinstance(resolve(e.right.ty), NominalT):
            nt = resolve(e.left.ty) if isinstance(resolve(e.left.ty), NominalT) else resolve(e.right.ty)
            self.error(f"operator `{op}` is not defined for `{resolve(e.left.ty)}` and `{resolve(e.right.ty)}`",
                       e.span, help=f"define it inside `{nt.info.name}`: `task {name}(other: {resolve(e.right.ty)})`")
            return ERR
        return None

    def ex_RangeExpr(self, e, exp):
        self.check_expr(e.lo)
        self.check_expr(e.hi)
        ct = self.numeric_common(e.lo, e.hi, e.span)
        self.default_type(ct)
        ct = resolve(ct)
        if not is_int(ct) and ct is not CHAR and not isinstance(ct, ErrorT):
            if resolve(e.lo.ty) is CHAR:
                ct = CHAR
            else:
                self.error(f"ranges need integers, not `{ct}`", e.span)
                ct = ERR
        e.lo = self.coerce(e.lo, ct)
        e.hi = self.coerce(e.hi, ct)
        return RangeT(ct)

    def ex_Cast(self, e, exp):
        st = self.check_expr(e.expr)
        tt = self.resolve_type(e.target)
        s, t = resolve(st), resolve(tt)
        if isinstance(s, TypeVar) and s.kind:
            self.default_type(s)
            s = resolve(st)
            if isinstance(t, Prim) and t.is_numeric:
                self.unify(st, st)
        if isinstance(s, ErrorT) or isinstance(t, ErrorT):
            return t
        e.ckind = None
        if isinstance(s, Prim) and isinstance(t, Prim):
            ok_kinds = {"int", "uint", "float", "char", "bool"}
            if s.kind in ok_kinds and t.kind in ok_kinds and not (t is BOOL and s is not BOOL):
                e.ckind = "num"
                return t
        if s == t:
            e.ckind = "same"
            return t
        if is_enum(s) and isinstance(t, Prim) and t.is_int and not s.info.has_payload:
            e.ckind = "enum2int"
            return t
        if isinstance(s, Prim) and s.is_int and is_enum(t) and not t.info.has_payload:
            e.ckind = "int2enum"
            return t
        if isinstance(s, PtrT) and isinstance(t, PtrT):
            if not self.in_unsafe():
                self.error("casting between pointer types requires `unsafe`", e.span)
            e.ckind = "ptr"
            return t
        if isinstance(s, PtrT) and isinstance(t, Prim) and t.is_int or \
                isinstance(s, Prim) and s.is_int and isinstance(t, PtrT):
            if not self.in_unsafe():
                self.error("casting between pointers and integers requires `unsafe`", e.span)
            e.ckind = "ptrint"
            return t
        if isinstance(t, OptT) and isinstance(resolve(t.inner), NominalT) and \
                resolve(t.inner).info.kind == "object" and \
                isinstance(s, NominalT) and s.info.kind in ("object", "trait"):
            e.ckind = "downcast"
            return t
        if isinstance(t, NominalT) and t.info.kind == "object" and isinstance(s, NominalT) and \
                s.info.kind == "object":
            self.ensure_fields(s)
            if s.is_subclass_of(t):
                e.ckind = "upcast"
                return t
            self.error(f"`{s}` might not be a `{t}`; use `as {t}?` to get `empty` when it is not", e.span)
            return t
        c = self.conversion(st, tt)
        if c is not None:
            e.ckind = "implicit"
            e.steps = c
            return t
        help = None
        if t is STR:
            help = "use `str(x)` to turn a value into text"
        elif s is STR and isinstance(t, Prim):
            help = "parse text with `int(text)` or `float(text)`"
        self.error(f"cannot convert `{s}` to `{t}` with `as`", e.span, help=help)
        return t

    def ex_IsExpr(self, e, exp):
        st = self.check_expr(e.expr)
        s = resolve(st)
        if e.target is None:
            if not isinstance(s, (OptT, PtrT)) and not isinstance(s, ErrorT):
                self.error(f"a `{s}` is never empty; only optional values (`T?`) can be `empty`", e.span)
            return BOOL
        t = self.resolve_type(e.target)
        e.target_ty = t
        rt = resolve(t)
        if isinstance(s, UnionT):
            if s.tag_of(rt) < 0:
                self.error(f"`{rt}` is not one of the types in `{s}`", e.span)
            return BOOL
        base = resolve(s.inner) if isinstance(s, OptT) else s
        if isinstance(base, NominalT) and base.info.kind in ("object", "trait") and isinstance(rt, NominalT):
            return BOOL
        if isinstance(s, OptT) and resolve(s.inner) == rt:
            return BOOL
        if not isinstance(s, ErrorT):
            self.error(f"`is` checks need an object, optional or union value, not `{s}`", e.span)
        return BOOL

    def ex_AddressOf(self, e, exp):
        t = self.check_expr(e.expr)
        x = e.expr
        if not isinstance(x, (A.Name, A.Member, A.Index, A.Deref)):
            self.error("`address` needs a variable, field or element", e.span)
            return PtrT(t)
        if isinstance(x, A.Name) and getattr(x, "ref", (None,))[0] == "var":
            v = x.ref[1].root()
            if v.kind == "narrow":
                self.error("cannot take the address of a narrowed variable", e.span)
            v.addressed = True
            if v.captured:
                pass
        if isinstance(x, A.Index) and getattr(x, "ikind", None) in ("list", "map", "view") and not self.in_unsafe():
            self.error("taking the address of a list element requires `unsafe` (the list may move when it grows)",
                       e.span)
        if isinstance(x, A.Name) and getattr(x, "ref", (None,))[0] == "var" and x.ref[1].root().captured:
            self.error("cannot take the address of a variable captured by a closure", e.span)
        return PtrT(t)

    def ex_Deref(self, e, exp):
        t = self.check_expr(e.expr)
        r = resolve(t)
        if not isinstance(r, PtrT):
            if not isinstance(r, ErrorT):
                self.error(f"`value` needs a pointer, not `{r}`", e.expr.span,
                           help="create a pointer with `address x`")
            return ERR
        if resolve(r.pointee) is VOID:
            self.error("cannot read through a `*void` pointer; cast it first (`p as *int`)", e.span)
            return ERR
        if not self.in_unsafe():
            src = self.ptr_source_var(e.expr)
            if src is None or not src.safe_ptr:
                self.error("reading or writing through this pointer requires `unsafe`", e.span,
                           help="only pointers created with `address` of a variable can be used in safe code")
        return r.pointee

    def ex_Alloc(self, e, exp):
        t = self.resolve_type(e.type)
        if not self.in_unsafe():
            self.error("`alloc` is only allowed inside an `unsafe` block", e.span,
                       help="wrap manual memory management in `unsafe ... end`")
        if e.count is not None:
            self.check_expr(e.count, INT)
            e.count = self.coerce(e.count, INT)
        if resolve(t).needs_drop():
            self.warn(f"memory from `alloc` is not reference counted; `{t}` values stored there must be cleared manually",
                      e.span, code="unsafe")
        e.elem_ty = t
        return PtrT(t)

    def ex_SizeOf(self, e, exp):
        e.size_ty = self.resolve_type(e.type)
        return INT

    def ex_WhenExpr(self, e, exp):
        self.check_cond(e.cond)
        tn, fn_ = self.narrowings(e.cond)
        self.push_scope()
        for v, t, k in tn:
            self.apply_narrow(v, t, k)
        a = self.check_expr(e.then, exp)
        self.pop_scope()
        self.push_scope()
        for v, t, k in fn_:
            self.apply_narrow(v, t, k)
        b = self.check_expr(e.other, exp if exp is not None else a)
        self.pop_scope()
        if exp is not None and not isinstance(resolve(exp), TypeVar):
            e.then = self.coerce(e.then, exp)
            e.other = self.coerce(e.other, exp)
            return exp
        if is_numeric(a) and is_numeric(b):
            ct = self.numeric_common(e.then, e.other, e.span)
            e.then = self.coerce(e.then, ct)
            e.other = self.coerce(e.other, ct)
            return ct
        if self.can_coerce(b, a):
            e.other = self.coerce(e.other, a)
            return a
        if self.can_coerce(a, b):
            e.then = self.coerce(e.then, b)
            return b
        if isinstance(e.then, A.EmptyLit) or isinstance(e.other, A.EmptyLit):
            pass
        self.error(f"the two branches give different types: `{resolve(a)}` and `{resolve(b)}`", e.span)
        return ERR

    def ex_MatchExpr(self, e, exp):
        st = self.check_expr(e.subject)
        self.default_type(st)
        st = resolve(st)
        rt = exp
        for arm in e.arms:
            self.push_scope()
            try:
                self.check_arm_patterns(arm, st)
                t = self.check_expr(arm.body, rt)
                if rt is None or isinstance(resolve(rt), TypeVar) and resolve(rt).kind:
                    self.default_type(t)
                    rt = t if rt is None or is_numeric(t) and not is_numeric(rt) else rt
            finally:
                self.pop_scope()
        if rt is None:
            rt = ERR
        if all(is_numeric(arm.body.ty) for arm in e.arms) and len(e.arms) > 1:
            for arm in e.arms:
                if is_float(arm.body.ty) and is_int(rt):
                    rt = resolve(arm.body.ty)
        for arm in e.arms:
            arm.body = self.coerce(arm.body, rt, "match arm")
        self.check_exhaustive(e.arms, st, e.span, required=True)
        return rt

    def ex_WaitExpr(self, e, exp):
        t = self.check_expr(e.expr)
        r = resolve(t)
        if isinstance(r, FutureT):
            e.wkind = "future"
            self.fn.calls_unknown = self.fn.calls_unknown or self.fn.attempt_depth == 0
            return r.inner
        if is_numeric(r):
            self.default_type(t)
            e.expr = self.coerce(e.expr, FLOAT)
            e.wkind = "sleep"
            return VOID
        if isinstance(r, ListT) and isinstance(resolve(r.elem), FutureT):
            e.wkind = "all"
            inner = resolve(resolve(r.elem).inner)
            return ListT(inner) if inner is not VOID else VOID
        if not isinstance(r, ErrorT):
            self.error(f"`wait` needs a number of seconds or a `Future`, not `{r}`", e.span,
                       help="`wait 0.5` pauses half a second; `wait job` waits for a task started with `spawn`")
        return ERR

    def ex_Convert(self, e, exp):
        return e.ty

    # ---------------------------------------------------------------- lambdas
    def check_lambda(self, e, expected=None, parallel=False, named=None):
        r = resolve(expected) if expected is not None else None
        fi = FnInst(None, named or "<lambda>", self.module)
        fi.is_lambda = True
        fi.kind = "lambda"
        fi.parent = self.fn
        fi.owner = None
        fi.parallel = parallel
        self.all_fns.append(fi)
        self.lambdas.append(fi)
        ptys = []
        for i, p in enumerate(e.params):
            if p.type is not None:
                t = self.resolve_type(p.type)
                if isinstance(r, FuncT) and i < len(r.params):
                    if not self.unify(r.params[i], t):
                        self.error(f"parameter `{p.name}` is `{t}` but `{zonk(r.params[i])}` is expected here", p.span)
            elif isinstance(r, FuncT) and i < len(r.params):
                t = r.params[i]
            else:
                t = TypeVar(origin=p.span)
            v = Var(p.name, t, "param", True, p.span, fi)
            v.is_ref = p.is_ref
            fi.params.append(v)
            ptys.append(t)
            if has_tvars(t):
                self.unresolved_check.append((v, "parameter"))
        if isinstance(r, FuncT) and len(r.params) != len(e.params) and not parallel:
            self.error(f"this lambda takes {len(e.params)} parameter(s) but {len(r.params)} are expected here", e.span)
        if e.ret is not None:
            fi.ret = self.resolve_type(e.ret)
        elif isinstance(r, FuncT) and not (isinstance(resolve(r.ret), TypeVar) and False):
            fi.ret = r.ret
        else:
            fi.ret = TypeVar(origin=e.span)
        scope = Scope(self.scope, "fn", fn=fi)
        for v in fi.params:
            scope.vars[v.name] = v
        saved = (self.fn, self.scope)
        self.fn, self.scope = fi, scope
        try:
            if e.is_block:
                body = e.body
                self.check_stmts(body)
                rr = resolve(fi.ret)
                if isinstance(rr, TypeVar):
                    self.unify(rr, VOID)
                elif rr is not VOID and not isinstance(rr, ErrorT) and not fi.is_generator and \
                        not self.terminates(body):
                    self.error(f"this task can reach its end without giving a value of type `{rr}`", e.span)
            else:
                rr = resolve(fi.ret)
                t = self.check_expr(e.body, None if isinstance(rr, TypeVar) else rr)
                if isinstance(rr, TypeVar):
                    if resolve(t) is not VOID or True:
                        if not self.unify(rr, t):
                            self.error(f"lambda gives `{zonk(t)}` but `{zonk(rr)}` is expected", e.body.span)
                    body_e = e.body
                else:
                    body_e = self.coerce(e.body, rr) if rr is not VOID else e.body
                e.body = [A.Give(body_e.span, body_e)] if resolve(fi.ret) is not VOID else [A.ExprStmt(body_e.span, body_e)]
                e.body[0]._lambda_expr = True
                e.is_block = True
            fi.body = e.body
        finally:
            self.fn, self.scope = saved
        if parallel:
            for v in getattr(fi, "writes", set()):
                pass
        e.fn = fi
        fi.checked = True
        return FuncT(ptys, fi.ret)

    def ex_Lambda(self, e, exp):
        return self.check_lambda(e, exp)

    # ---------------------------------------------------------------- members
    def ex_Member(self, e, exp):
        obj = e.obj
        # numeric limits: int.max, u8.min, float.max, f32.epsilon ...
        if isinstance(obj, A.Name) and obj.name in PRIM_NAMES and self.scope.lookup(obj.name) is None:
            pt = PRIM_NAMES[obj.name]
            if isinstance(pt, Prim) and (pt.is_int or pt.is_float) and pt is not BOOL and pt is not CHAR:
                import sys as _sys
                if pt.is_float:
                    big = _sys.float_info.max if pt.bits == 64 else 3.4028234663852886e38
                    eps = _sys.float_info.epsilon if pt.bits == 64 else 1.1920928955078125e-07
                    table = {"max": big, "min": -big, "epsilon": eps, "infinity": float("inf"),
                             "nan": float("nan")}
                else:
                    lo, hi = int_range(pt)
                    table = {"min": lo, "max": hi, "bits": pt.bits}
                if e.name in table:
                    e.mkind = "const"
                    e.cval = table[e.name]
                    return INT if e.name == "bits" else pt
                self.error(f"`{obj.name}` has no constant `{e.name}`", e.span,
                           help="available: " + ", ".join(f"`{obj.name}.{k}`" for k in table))
                return ERR
        # module member / enum choice / static access
        if isinstance(obj, A.Name) and self.scope.lookup(obj.name) is None and not self.me_field(obj.name):
            sym = self.lookup_symbol(obj.name)
            if isinstance(sym, ModuleRef):
                return self.module_member(e, sym.mod, exp)
            if isinstance(sym, TypeInfo):
                if sym.kind == "enum":
                    nt = self.nominal(sym, [])
                    self.ensure_fields(nt)
                    for i, (vn, vv, vf) in enumerate(sym.variants):
                        if vn == e.name:
                            if vf is not None:
                                self.error(f"choice `{vn}` carries data; create it with `{sym.name}.{vn}(...)`", e.span)
                            e.mkind = "enum"
                            e.etype = nt
                            e.vindex = i
                            return nt
                    self.error(f"`{sym.name}` has no choice named `{e.name}`", e.name_span or e.span,
                               help=self.suggest_from(e.name, [v[0] for v in sym.variants]))
                    return ERR
                self.error(f"`{sym.name}.{e.name}` must be called: `{sym.name}.{e.name}(...)`", e.span)
                return ERR
        t = self.check_expr(obj)
        r = resolve(t)
        if isinstance(r, NominalT) and r.info.kind in ("object", "shape"):
            self.ensure_fields(r)
            idx = r.field_index(e.name)
            if idx >= 0:
                e.mkind = "field"
                e.index = idx
                e.owner_type = r
                return r.fields[idx][1]
            if self.find_method(r, e.name):
                self.error(f"`{e.name}` is a task of `{r}`; call it with `{e.name}(...)`", e.name_span or e.span)
                return ERR
            names = [f[0] for f in r.fields] + list(self.all_method_names(r))
            self.error(f"`{r}` has no field named `{e.name}`", e.name_span or e.span,
                       help=self.suggest_from(e.name, names))
            return ERR
        if isinstance(r, TupleT):
            if e.name.isdigit():
                i = int(e.name)
                if i < len(r.elems):
                    e.mkind = "tuple"
                    e.index = i
                    return r.elems[i]
            self.error(f"tuple `{r}` has no item `.{e.name}`", e.span,
                       help=f"tuple items are numbered from 0 to {len(r.elems) - 1}: `t.0`")
            return ERR
        props = self.builtin_property(r, e.name)
        if props is not None:
            e.mkind = "prop"
            e.prop = e.name
            return props
        if isinstance(r, OptT):
            self.error(f"cannot access `.{e.name}` on a value that may be `empty` (`{r}`)", e.span,
                       help="check it first: `when x is not empty ... end`, or use `x ?? fallback`")
            return ERR
        if isinstance(r, TypeVar):
            self.error(f"cannot infer the type of this value to access `.{e.name}`", obj.span,
                       help="add a type annotation, e.g. `(p: Player) => p.health`")
            return ERR
        if not isinstance(r, ErrorT):
            self.error(f"`{r}` has no field or property `{e.name}`", e.name_span or e.span)
        return ERR

    def builtin_property(self, r, name):
        if name == "len" and (isinstance(r, (ListT, MapT, SetT, ArrayT, ViewT)) or r is STR):
            return INT
        if name == "isEmpty" and (isinstance(r, (ListT, MapT, SetT, ViewT)) or r is STR):
            return BOOL
        if name == "cap" and isinstance(r, ListT):
            return INT
        if isinstance(r, RangeT) and name in ("lo", "hi", "start", "stop"):
            return r.elem
        if name == "message" and r is STR:
            return None
        if isinstance(r, NominalT) and r.info.kind == "enum" and name == "name":
            return STR
        if isinstance(r, NominalT) and r.info.kind == "enum" and name == "index":
            return INT
        if isinstance(r, Prim) and r.is_numeric:
            if name in ("min", "max"):
                return r
        return None

    def module_member(self, e, mod, exp):
        sym = mod.symbols.get(e.name)
        if sym is None or e.name.startswith("_"):
            if e.name.startswith("_") and sym is not None:
                self.error(f"`{e.name}` is private to module `{mod.name}`", e.span)
            else:
                self.error(f"module `{mod.name}` has no member `{e.name}`", e.span,
                           help=self.suggest_from(e.name, list(mod.symbols)))
            return ERR
        if isinstance(sym, Var):
            e.mkind = "gvar"
            e.var = sym
            sym.used = True
            return sym.ty
        if isinstance(sym, OverloadSet):
            e.mkind = "gfn"
            n = A.Name(e.span, e.name)
            saved = self.module
            self.module = mod
            try:
                t = self.function_value(n, sym, exp)
            finally:
                self.module = saved
            e.fnref = n
            return t
        self.error(f"`{mod.name}.{e.name}` is a type, not a value", e.span)
        return ERR

    # ---------------------------------------------------------------- indexing
    def ex_Index(self, e, exp):
        t = self.check_expr(e.obj)
        r = resolve(t)
        it = self.check_expr(e.index, INT if not isinstance(r, MapT) else r.k)
        ir = resolve(it)
        if isinstance(ir, RangeT):
            if isinstance(r, ListT):
                e.ikind = "slice_list"
                return r
            if r is STR:
                e.ikind = "slice_str"
                return STR
            if isinstance(r, ViewT):
                e.ikind = "slice_view"
                return r
            if isinstance(r, ArrayT):
                e.ikind = "slice_array"
                if not self.is_lvalue_base(e.obj):
                    self.error("can only slice an array stored in a variable", e.span)
                return ListT(r.elem)
            self.error(f"cannot slice `{r}`", e.span)
            return ERR
        if isinstance(r, VecT):
            if not is_int(ir) and not isinstance(ir, ErrorT):
                self.error(f"index must be an integer, not `{ir}`", e.index.span)
                return r.elem
            self.default_type(it)
            e.index = self.coerce(e.index, INT) if self.can_coerce(it, INT) else self.cast_node(e.index, INT)
            e.ikind = "vec"
            c = self.const_eval(e.index)
            if isinstance(c, int) and not (0 <= c < r.n):
                self.error(f"lane {c} is out of range for `{r}`, which has lanes 0 to {r.n - 1}", e.index.span)
            return r.elem
        if isinstance(r, (ListT, ArrayT, ViewT)) or r is STR or isinstance(r, PtrT):
            if not is_int(ir) and not isinstance(ir, ErrorT):
                self.error(f"index must be an integer, not `{ir}`", e.index.span)
            else:
                self.default_type(it)
                e.index = self.coerce(e.index, INT) if self.can_coerce(it, INT) else self.cast_node(e.index, INT)
            if isinstance(r, ListT):
                e.ikind = "list"
                return r.elem
            if isinstance(r, ArrayT):
                e.ikind = "array"
                c = self.const_eval(e.index)
                if isinstance(c, int) and not (0 <= c < r.n):
                    self.error(f"index {c} is out of bounds for an array of size {r.n}", e.index.span)
                return r.elem
            if isinstance(r, ViewT):
                e.ikind = "view"
                return r.elem
            if r is STR:
                e.ikind = "str"
                return U8
            if isinstance(r, PtrT):
                if not self.in_unsafe():
                    self.error("indexing a raw pointer requires `unsafe`", e.span)
                e.ikind = "ptr"
                return r.pointee
        if isinstance(r, MapT):
            e.index = self.coerce(e.index, r.k, "key")
            e.ikind = "map"
            return r.v
        if isinstance(r, NominalT) and r.info.kind in ("object", "shape"):
            args = [e.index]
            fi = self.operator_method(r, "op[]", args, e.span)
            if fi is not None:
                e.index = args[0]
                e.ikind = "op"
                e.method = fi
                return fi.ret
        if isinstance(r, TupleT):
            self.error("tuples are accessed with `.0`, `.1`, ... not `[i]`", e.span)
            return ERR
        if not isinstance(r, ErrorT):
            self.error(f"`{r}` cannot be indexed with `[...]`", e.span)
        return ERR

    # ---------------------------------------------------------------- calls
    def note_call(self, fi, unknown=False):
        f = self.fn
        if f is None:
            return
        if unknown:
            return
        if f.attempt_depth == 0:
            f.callees.add(fi)

    def note_unknown_call(self):
        f = self.fn
        if f is not None and f.attempt_depth == 0:
            f.calls_unknown = True

    def ex_Call(self, e, exp):
        c = e.callee
        if isinstance(c, A.Name):
            name = c.name
            v = self.scope.lookup(name)
            if v is None:
                sym = self.lookup_symbol(name)
                if isinstance(sym, Var):
                    v = sym
            if v is not None:
                self.note_global(v)
                return self.closure_call(e, exp)
            f = self.me_field(name)
            if f is not None:
                return self.closure_call(e, exp)
            # implicit method call on `me`
            fr = self.fn_root()
            if fr is not None and fr.owner is not None and fr.owner.info.kind in ("object", "shape", "trait", "enum"):
                ms = self.find_method(fr.owner, name)
                if ms:
                    if fr.static:
                        return self.method_call(e, None, fr.owner, name, ms, exp, static=True)
                    me = A.Me(c.span)
                    self.check_expr(me)
                    return self.method_call(e, me, fr.owner, name, ms, exp)
            sym = self.lookup_symbol(name)
            if isinstance(sym, OverloadSet):
                return self.call_overloads(e, sym.decls, None, exp)
            if isinstance(sym, TypeInfo):
                return self.construct(e, sym, exp)
            if name in BUILTIN_FUNCS:
                return self.builtin_call(e, name, exp)
            vt = vec_type(name)
            if vt is not None:
                return self.vec_construct(e, vt)
            if vec_name_too_wide(name):
                self.error(f"`{name}` is wider than 128 bits, the widest vector Soarer has", c.span,
                           help="vectors are at most 128 bits (f32x4, f64x2, i32x4, u8x16 ...); "
                                "use two of them for wider data")
                for a in e.args:
                    self.check_expr(a.value)
                return ERR
            r = resolve(exp) if exp is not None else None
            if is_enum(r):
                for i, (vn, vv, vf) in enumerate(r.info.variants):
                    if vn == name and vf is not None:
                        return self.variant_ctor(e, r, i)
            help = self.suggest(name)
            if name in ("print", "println", "printf", "puts", "console"):
                help = 'to print, use `show`, e.g. show "Hello"'
            elif name in ("input", "readline", "read"):
                help = 'to read input, use `ask "Question?" into variable`'
            elif name in ("range",):
                help = "use `loop i from 1 to 10` or a range literal `1..10`"
            help = self.std_hint(name) or help
            self.error(f"unknown task `{name}`", c.span, help=help)
            for a in e.args:
                self.check_expr(a.value)
            return ERR
        if isinstance(c, A.Member):
            obj = c.obj
            if isinstance(obj, A.Name) and self.scope.lookup(obj.name) is None and not self.me_field(obj.name):
                sym = self.lookup_symbol(obj.name)
                if sym is None and vec_type(obj.name) is not None:
                    return self.vec_static(e, vec_type(obj.name), c.name)
                if isinstance(sym, ModuleRef):
                    msym = sym.mod.symbols.get(c.name)
                    if c.name.startswith("_"):
                        self.error(f"`{c.name}` is private to module `{sym.mod.name}`", c.span)
                        return ERR
                    if isinstance(msym, OverloadSet):
                        return self.call_overloads(e, msym.decls, None, exp)
                    if isinstance(msym, TypeInfo):
                        return self.construct(e, msym, exp)
                    if isinstance(msym, Var):
                        return self.closure_call(e, exp)
                    self.error(f"module `{sym.mod.name}` has no task `{c.name}`", c.span,
                               help=self.suggest_from(c.name, list(sym.mod.symbols)))
                    return ERR
                if isinstance(sym, TypeInfo):
                    if sym.kind == "enum":
                        nt = self.nominal(sym, [])
                        self.ensure_fields(nt)
                        for i, (vn, vv, vf) in enumerate(sym.variants):
                            if vn == c.name:
                                if vf is None:
                                    self.error(f"choice `{vn}` carries no data; write `{sym.name}.{vn}` without `()`",
                                               e.span)
                                    return nt
                                return self.variant_ctor(e, nt, i)
                        ms = sym.methods.get(c.name)
                        self.error(f"`{sym.name}` has no choice named `{c.name}`", c.span,
                                   help=self.suggest_from(c.name, [v[0] for v in sym.variants]))
                        return ERR
                    if sym.type_params and not e.type_args:
                        nt = None
                    nt = self.nominal(sym, [self.resolve_type(a) for a in e.type_args]) if \
                        len(e.type_args) == len(sym.type_params) else (self.nominal(sym, []) if not sym.type_params else None)
                    if nt is None:
                        self.error(f"call `{sym.name}<...>.{c.name}` with explicit type arguments", e.span)
                        return ERR
                    ms = self.find_method(nt, c.name)
                    if not ms:
                        self.error(f"`{sym.name}` has no task named `{c.name}`", c.span,
                                   help=self.suggest_from(c.name, list(self.all_method_names(nt))))
                        return ERR
                    # super call: Base.method(...) from a subclass method
                    fr = self.fn_root()
                    if fr is not None and fr.owner is not None and fr.me_var is not None and \
                            is_object(fr.owner) and is_object(nt) and fr.owner.is_subclass_of(nt):
                        me = A.Me(c.span)
                        self.check_expr(me)
                        e.super_call = True
                        return self.method_call(e, me, nt, c.name, ms, exp, nonvirtual=True)
                    e.type_args = []
                    return self.method_call(e, None, nt, c.name, ms, exp, static=True)
            # method call on a value
            t = self.check_expr(obj)
            return self.value_method_call(e, obj, t, c.name, exp)
        # calling an arbitrary expression (closure)
        return self.closure_call(e, exp)

    def value_method_call(self, e, obj, t, name, exp):
        r = resolve(t)
        if isinstance(r, NominalT) and r.info.kind in ("object", "shape", "trait", "enum"):
            self.ensure_fields(r)
            idx = r.field_index(name) if r.info.kind != "trait" else -1
            if idx >= 0 and isinstance(resolve(r.fields[idx][1]), FuncT):
                return self.closure_call(e, exp)
            ms = self.find_method(r, name)
            if ms:
                return self.method_call(e, obj, r, name, ms, exp)
        if isinstance(r, VecT):
            return self.vec_method(e, obj, r, name)
        if isinstance(r, (ListT, StrT, MapT, SetT, ArrayT, ViewT, FutureT, ChannelT, OptT, RangeT, WeakT)) or \
                isinstance(r, NominalT) and r.info.kind == "builtin":
            res = self.builtin_method(e, obj, r, name, exp)
            if res is not None:
                return res
        if isinstance(r, ErrorT):
            for a in e.args:
                self.check_expr(a.value)
            return ERR
        if isinstance(r, TypeVar):
            self.error(f"cannot infer the type of this value to call `.{name}()`", obj.span,
                       help="add a type annotation")
            return ERR
        # uniform call syntax: x.f(a) -> f(x, a)
        sym = self.lookup_symbol(name)
        if isinstance(sym, OverloadSet):
            cands = [d for d in sym.decls if d.params]
            if cands:
                e.ufcs = True
                return self.call_overloads(e, cands, obj, exp)
        names = []
        if isinstance(r, NominalT):
            names = [f[0] for f in (r.fields or [])] + list(self.all_method_names(r))
        else:
            names = BUILTIN_METHOD_NAMES.get(type(r).__name__, [])
        if isinstance(r, OptT):
            self.error(f"cannot call `.{name}()` on a value that may be `empty` (`{r}`)", e.callee.span,
                       help="check it first: `when x is not empty ... end`, or use `x ?? fallback`")
            return ERR
        alt = ALIASES_FOR_METHODS.get(name)
        help = f"did you mean `{alt}`?" if alt in names else self.suggest_from(name, names)
        self.error(f"`{r}` has no task named `{name}`", e.callee.span, help=help)
        for a in e.args:
            self.check_expr(a.value)
        return ERR

    def closure_call(self, e, exp):
        ft = self.check_expr(e.callee)
        r = resolve(ft)
        if isinstance(r, ErrorT):
            for a in e.args:
                self.check_expr(a.value)
            return ERR
        if isinstance(r, TypeVar):
            # calling an unknown function value: build a function type from the arguments
            ps = []
            for a in e.args:
                ps.append(self.check_expr(a.value))
            rt = TypeVar(origin=e.span)
            self.unify(r, FuncT(ps, rt))
            r = resolve(ft)
        if not isinstance(r, FuncT):
            self.error(f"`{r}` is not a task and cannot be called", e.callee.span)
            for a in e.args:
                self.check_expr(a.value)
            return ERR
        if len(e.args) != len(r.params):
            self.error(f"this task takes {len(r.params)} argument(s) but {len(e.args)} were given", e.span)
        args = []
        for a, pt in zip(e.args, r.params):
            if a.name:
                self.error("named arguments cannot be used when calling a task value", a.span)
            self.check_expr(a.value, pt)
            args.append(self.coerce(a.value, pt, "argument"))
        e.ckind = "closure"
        e.cargs = args
        e.refs = [False] * len(args)
        self.note_unknown_call()
        return r.ret

    def match_args(self, decl, args, span, skip_first=False):
        """Map call arguments to parameters.  Returns list per param of
        ('arg', Arg) | ('default', expr) | ('var', [Arg]) | None (error)."""
        params = [p for p in decl.params if p.name != "..."]
        slots = [None] * len(params)
        extra = []
        pos = 0
        named_seen = False
        for a in args:
            if a.name is not None:
                named_seen = True
                idx = next((i for i, p in enumerate(params) if p.name == a.name), -1)
                if idx < 0:
                    self.error(f"`{decl.name}` has no parameter named `{a.name}`", a.span,
                               help=self.suggest_from(a.name, [p.name for p in params]))
                    return None
                if slots[idx] is not None:
                    self.error(f"parameter `{a.name}` is given more than once", a.span)
                    return None
                slots[idx] = ("arg", a)
                continue
            if named_seen:
                self.error("positional arguments must come before named arguments", a.span)
                return None
            while pos < len(params) and slots[pos] is not None and not params[pos].variadic:
                pos += 1
            if pos < len(params) and params[pos].variadic:
                if slots[pos] is None:
                    slots[pos] = ("var", [])
                slots[pos][1].append(a)
                continue
            if pos >= len(params):
                extra.append(a)
                continue
            slots[pos] = ("arg", a)
            pos += 1
        if extra:
            if any(p.name == "..." for p in decl.params):
                return slots, extra
            n = len(params) - (1 if skip_first else 0)
            self.error(f"`{decl.name}` takes {n} argument(s) but {len(args) - (1 if skip_first else 0)} were given",
                       extra[0].span, notes=[(f"`{decl.name}` is declared here", decl.name_span)])
            return None
        for i, p in enumerate(params):
            if slots[i] is None:
                if p.variadic:
                    slots[i] = ("var", [])
                elif p.default is not None:
                    slots[i] = ("default", copy.deepcopy(p.default))
                else:
                    self.error(f"missing argument `{p.name}` in call to `{decl.name}`", span,
                               notes=[(f"`{decl.name}` is declared here", decl.name_span)])
                    return None
        return slots, extra

    def call_overloads(self, e, decls, recv, exp, owner=None, static=False, nonvirtual=False):
        args = list(e.args)
        if recv is not None:
            args = [A.Arg(recv.span, recv)] + args
        if len(decls) == 1:
            return self.call_decl(e, decls[0], args, exp, owner, static, recv is not None and owner is None,
                                  nonvirtual=nonvirtual)
        # overload resolution: check non-lambda arguments first
        for a in args:
            if not isinstance(a.value, A.Lambda):
                self.check_expr(a.value)
                self.default_lits_in(a.value.ty) if False else None
        scored = []
        for d in decls:
            s = self.score_candidate(d, args, owner)
            if s is not None:
                scored.append((s, d))
        if not scored:
            sigs = "\n".join(f"  {self.sig_str(d)}" for d in decls)
            atys = ", ".join(str(zonk(a.value.ty)) if hasattr(a.value, "ty") else "?" for a in args)
            self.error(f"no version of `{decls[0].name}` accepts ({atys})", e.span,
                       help=f"available versions:\n{sigs}")
            return ERR
        scored.sort(key=lambda x: -x[0])
        if len(scored) > 1 and scored[0][0] == scored[1][0]:
            sigs = "\n".join(f"  {self.sig_str(d)}" for _, d in scored if _ == scored[0][0])
            self.error(f"call to `{decls[0].name}` is ambiguous", e.span, help=f"candidates:\n{sigs}")
            return ERR
        return self.call_decl(e, scored[0][1], args, exp, owner, static, recv is not None and owner is None,
                              nonvirtual=nonvirtual)

    def sig_str(self, d):
        ps = []
        for p in d.params:
            s = ("ref " if p.is_ref else "") + ("..." if p.variadic else "") + p.name
            if p.type is not None:
                s += ": " + self.texpr_str(p.type)
            ps.append(s)
        return f"task {d.name}({', '.join(ps)})"

    def texpr_str(self, t):
        if isinstance(t, A.TName):
            return t.name + (f"<{', '.join(self.texpr_str(a) for a in t.args)}>" if t.args else "")
        if isinstance(t, A.TList):
            return f"[{self.texpr_str(t.elem)}]"
        if isinstance(t, A.TOptional):
            return self.texpr_str(t.inner) + "?"
        if isinstance(t, A.TPtr):
            return "*" + self.texpr_str(t.pointee)
        return "..."

    def score_candidate(self, d, args, owner):
        params = [p for p in d.params if p.name != "..."]
        mark = len(self.trail)
        quiet = self.r.quiet
        self.r.quiet = True
        nd = len(self.r.diags)
        try:
            res = self.match_args(d, args, d.name_span)
        finally:
            del self.r.diags[nd:]
            self.r.quiet = quiet
        if res is None:
            return None
        slots, extra = res
        score = 0
        subst = dict(owner.subst) if owner else {}
        tps = {tp.name for tp in d.type_params}
        tv = {n: TypeVar() for n in tps}
        try:
            for i, (p, sl) in enumerate(zip(params, slots)):
                if sl is None or sl[0] == "default":
                    continue
                if sl[0] == "var":
                    continue
                a = sl[1]
                if isinstance(a.value, A.Lambda):
                    score += 1
                    continue
                at = a.value.ty
                if p.type is None:
                    score += 1
                    continue
                pt = self.resolve_type(p.type, {**subst, **tv}, d.module) if not (self.r.quiet) else None
                qt = self.r.quiet
                self.r.quiet = True
                nd = len(self.r.diags)
                try:
                    pt = self.resolve_type(p.type, {**subst, **tv}, d.module)
                finally:
                    del self.r.diags[nd:]
                    self.r.quiet = qt
                if has_tvars(pt) and any(isinstance(resolve(x), TypeVar) and x in tv.values() for x in [pt]):
                    score += 1
                    if not self.try_unify(at, pt):
                        return None
                    continue
                ra, rp = resolve(at), resolve(pt)
                if ra == rp and not isinstance(ra, TypeVar):
                    score += 4
                elif isinstance(ra, TypeVar) and ra.kind and isinstance(rp, Prim):
                    if (ra.kind == "int" and rp is INT) or (ra.kind == "float" and rp is FLOAT):
                        score += 4
                    elif self.can_coerce(at, pt):
                        score += 2
                    else:
                        return None
                elif self.can_coerce(at, pt):
                    score += 2
                else:
                    return None
        finally:
            self.undo_to(mark)
        return score

    def call_decl(self, e, d, args, exp, owner=None, static=False, ufcs=False, nonvirtual=False):
        """Check a call against a single declaration and instantiate it."""
        res = self.match_args(d, args, e.span)
        if res is None:
            for a in args:
                if not getattr(a.value, "_checked", False):
                    self.check_expr(a.value)
            return ERR
        slots, extra = res
        params = [p for p in d.params if p.name != "..."]
        subst = dict(owner.subst) if owner is not None else {}
        tvars = {}
        for tp in d.type_params:
            tvars[tp.name] = TypeVar(origin=tp.span)
        if e.type_args:
            if len(e.type_args) != len(d.type_params):
                self.error(f"`{d.name}` takes {len(d.type_params)} type argument(s)", e.span)
            for tp, ta in zip(d.type_params, e.type_args):
                self.unify(tvars[tp.name], self.resolve_type(ta))
        for i, p in enumerate(params):
            if p.type is None:
                tvars[f"${i}"] = TypeVar(origin=p.span)
        full = {**subst, **tvars}
        final = []
        refs = []
        for i, (p, sl) in enumerate(zip(params, slots)):
            if p.type is not None:
                pt = self.resolve_type(p.type, full, d.module)
            else:
                pt = tvars[f"${i}"]
            refs.append(p.is_ref)
            if sl[0] == "var":
                items = []
                if len(sl[1]) == 1 and sl[1][0].spread:
                    a = sl[1][0]
                    self.check_expr(a.value, ListT(pt))
                    final.append(self.coerce(a.value, ListT(pt), "argument"))
                    continue
                for a in sl[1]:
                    if a.spread:
                        self.error("`...` spread must be the only variadic argument", a.span)
                    self.check_expr(a.value, pt)
                    items.append(self.coerce(a.value, pt, "argument"))
                lst = A.ListLit(e.span, items)
                lst.ty = ListT(pt)
                lst._checked = True
                final.append(lst)
                continue
            if sl[0] == "default":
                dv = sl[1]
                saved_mod = self.module
                self.module = d.module
                try:
                    self.check_expr(dv, pt)
                finally:
                    self.module = saved_mod
                final.append(self.coerce(dv, pt, "default value"))
                continue
            a = sl[1]
            if p.is_ref:
                at = self.check_lvalue(a.value) if not getattr(a.value, "_checked", False) else a.value.ty
                if not self.is_ref_target(a.value):
                    self.error(f"argument for `ref {p.name}` must be a variable or field", a.span,
                               help="`ref` parameters modify the caller's storage, so pass something assignable")
                elif not self.unify(at, pt):
                    self.error(f"`ref` argument must have exactly type `{zonk(pt)}`, but it is `{zonk(at)}`", a.span)
                self.mark_ref_write(a.value)
                final.append(a.value)
                continue
            if a.is_ref:
                self.error(f"parameter `{p.name}` is not a `ref` parameter", a.span)
            self.check_expr(a.value, pt)
            if p.type is None and not ufcs:
                self.default_type(a.value.ty)
            elif p.type is None and ufcs and i == 0:
                self.default_type(a.value.ty)
            final.append(self.coerce(a.value, pt, "argument", foreign=d.foreign_lib is not None))
        for a in extra:  # C variadic
            t = self.check_expr(a.value)
            self.default_type(t)
            r = resolve(t)
            if r is STR:
                final.append(self.coerce(a.value, CSTR, "argument"))
            elif isinstance(r, Prim) and r.is_float:
                final.append(self.coerce(a.value, FLOAT, "argument"))
            else:
                final.append(a.value)
            refs.append(False)
        # resolve type parameters
        concrete = dict(subst)
        for name, tv in tvars.items():
            self.default_type(tv)
            z = zonk(tv)
            if has_tvars(z) or isinstance(resolve(z), ErrorT):
                if not isinstance(resolve(z), ErrorT):
                    pname = name if not name.startswith("$") else params[int(name[1:])].name
                    self.error(f"cannot infer the type of `{pname}` in this call to `{d.name}`", e.span,
                               help="pass a value with a known type, or annotate the variable you pass")
                return ERR
            concrete[name] = z
        for tp in d.type_params:
            for b in tp.bounds:
                if isinstance(b, A.TName) and b.name in BUILTIN_TRAITS:
                    ok = self.satisfies(concrete[tp.name], b.name)
                    bname = b.name
                else:
                    bt = self.resolve_type(b, concrete, d.module)
                    ok = self.satisfies(concrete[tp.name], bt)
                    bname = str(bt)
                if not ok:
                    self.error(f"`{concrete[tp.name]}` does not satisfy the constraint `{tp.name}: {bname}` of `{d.name}`",
                               e.span)
                    return ERR
        fi = self.instantiate(d, concrete, owner, static)
        e.fn = fi
        e.cargs = final
        e.refs = refs
        e.ckind = "foreign" if fi.foreign else "fn"
        if fi.foreign and d.foreign_lib:
            self.foreign_libs.add(d.foreign_lib)
        self.note_call(fi)
        if fi.is_drop:
            self.error("`drop` is called automatically when an object is no longer used; do not call it directly",
                       e.span)
        rt = fi.ret
        return rt

    def is_ref_target(self, e):
        if isinstance(e, A.Name):
            r = getattr(e, "ref", None)
            if r and r[0] == "var":
                v = r[1]
                if v.kind == "narrow":
                    return False
                if not v.mutable and v.kind != "param":
                    self.error(f"`{v.name}` is fixed and cannot be passed as `ref`", e.span)
                return True
            return r is not None and r[0] == "field"
        if isinstance(e, A.Member):
            return getattr(e, "mkind", None) in ("field", "tuple", "gvar") and (
                getattr(e, "mkind", None) == "gvar" or self.is_lvalue_base(e.obj) or
                (getattr(e, "owner_type", None) is not None and e.owner_type.info.kind == "object"))
        if isinstance(e, A.Index):
            if getattr(e, "ikind", None) in ("array", "vec"):
                return self.is_lvalue_base(e.obj)
            if getattr(e, "ikind", None) in ("list", "view") and self.in_unsafe():
                return True
            if getattr(e, "ikind", None) in ("list", "view"):
                self.error("passing a list element as `ref` requires `unsafe` (the list may move while borrowed)",
                           e.span, help="copy it into a variable, call, then store it back")
                return True
            return getattr(e, "ikind", None) == "ptr"
        if isinstance(e, A.Deref):
            return True
        return False

    def mark_ref_write(self, e):
        if isinstance(e, A.Name) and getattr(e, "ref", (None,))[0] == "var":
            self.record_write(e.ref[1], e.span)
        else:
            self.mark_base_write(e)

    def method_call(self, e, recv, nt, name, ms, exp, static=False, nonvirtual=False):
        decls = [d for d, _ in ms]
        owner = ms[0][1]
        if nt.info.kind == "trait" and recv is not None:
            # dynamic dispatch through a trait object
            reqs = self.trait_requirements(nt)
            idx = next((i for i, (n, _, _) in enumerate(reqs) if n == name), -1)
            d = decls[0]
            if idx < 0:
                self.error(f"`{name}` is not part of trait `{nt}`", e.span)
                return ERR
            if any(p.type is None for p in d.params) or d.type_params:
                self.error(f"trait task `{name}` needs typed parameters to be called dynamically", d.name_span)
                return ERR
            fi = self.instantiate(d, dict(reqs[idx][2].subst), reqs[idx][2]) if d.body is None else None
            res = self.match_args(d, e.args, e.span)
            if res is None:
                return ERR
            slots, _ = res
            final, refs = [], []
            sub = dict(reqs[idx][2].subst)
            for p, sl in zip(d.params, slots):
                pt = self.resolve_type(p.type, sub, d.module)
                if sl[0] == "default":
                    self.check_expr(sl[1], pt)
                    final.append(self.coerce(sl[1], pt))
                else:
                    self.check_expr(sl[1].value, pt)
                    final.append(self.coerce(sl[1].value, pt))
                refs.append(p.is_ref)
            e.ckind = "tmethod"
            e.recv = recv
            e.trait = nt
            e.slot = idx
            e.cargs = final
            e.refs = refs
            self.note_unknown_call()
            return self.resolve_type(d.ret, sub, d.module) if d.ret else VOID
        if static:
            t = self.call_overloads(e, decls, None, exp, owner=owner, static=True)
            e.ckind = "fn" if getattr(e, "ckind", None) == "fn" else getattr(e, "ckind", None)
            return t
        t = self.call_overloads(e, decls, None, exp, owner=owner)
        if getattr(e, "ckind", None) != "fn":
            return t
        e.ckind = "method"
        e.recv = recv
        fi = e.fn
        if recv is not None and is_shape(nt):
            if not self.is_lvalue_base(recv) and self.method_mutates(fi):
                pass
            self.mark_base_write(recv)
        if not nonvirtual and is_object(nt) and self.is_virtual(nt, name):
            e.ckind = "vmethod"
            self.record_virtual(nt, name, [p.ty for p in fi.params])
            self.note_unknown_call()
        return t

    def method_mutates(self, fi):
        return True

    def construct(self, e, info: TypeInfo, exp):
        if info.kind == "trait":
            self.error(f"`{info.name}` is a trait and cannot be created directly", e.span)
            return ERR
        if info.kind == "enum":
            self.error(f"create a `choices` value with `{info.name}.Choice`", e.span)
            return ERR
        r = resolve(exp) if exp is not None else None
        if e.type_args:
            args = [self.resolve_type(a) for a in e.type_args]
            if len(args) != len(info.type_params):
                self.error(f"`{info.name}` takes {len(info.type_params)} type argument(s)", e.span)
                return ERR
            nt = self.nominal(info, args)
        elif info.type_params:
            if isinstance(r, NominalT) and r.info is info:
                nt = r
            else:
                nt = self.infer_generic_ctor(e, info)
                if nt is None:
                    return ERR
        else:
            nt = self.nominal(info, [])
        self.ensure_fields(nt)
        e.ckind = "ctor"
        e.ctype = nt
        e.init = None
        if info.kind == "object":
            self.classes[nt.key()] = nt
        inits = self.find_method_in(nt, "init") if True else None
        if inits:
            ms = [(d, nt) for d in inits]
            sub = A.Call(e.span, A.Name(e.span, "init"), e.args)
            self.call_overloads(sub, [d for d, _ in ms], None, None, owner=nt)
            if getattr(sub, "fn", None) is not None:
                e.init = sub.fn
                e.cargs = sub.cargs
                e.refs = sub.refs
                if resolve(sub.fn.ret) not in (VOID,) and not isinstance(resolve(sub.fn.ret), (TypeVar, ErrorT)):
                    self.error("`init` must not give a value", sub.fn.decl.name_span)
            self.instantiate_drop(nt)
            return nt
        # field-wise construction
        fields = nt.fields
        vals = [None] * len(fields)
        pos = 0
        for a in e.args:
            if a.name is not None:
                idx = nt.field_index(a.name)
                if idx < 0:
                    self.error(f"`{nt}` has no field named `{a.name}`", a.span,
                               help=self.suggest_from(a.name, [f[0] for f in fields]))
                    self.check_expr(a.value)
                    continue
            else:
                idx = pos
                pos += 1
                if idx >= len(fields):
                    self.error(f"`{nt}` has only {len(fields)} field(s)", a.span)
                    self.check_expr(a.value)
                    continue
            if vals[idx] is not None:
                self.error(f"field `{fields[idx][0]}` is given more than once", a.span)
            ft = fields[idx][1]
            self.check_expr(a.value, ft)
            vals[idx] = self.coerce(a.value, ft, f"value for field `{fields[idx][0]}`")
        for i, f in enumerate(fields):
            if vals[i] is None and f[2] is None:
                if isinstance(resolve(f[1]), (WeakT, OptT)):
                    continue  # starts out empty (zero-filled)
                if info.kind == "object" or True:
                    self.error(f"missing value for field `{f[0]}` when creating `{nt}`", e.span,
                               help=f"pass it as `{info.name}({f[0]}: ...)` or give the field a default value")
        e.field_vals = vals
        self.instantiate_drop(nt)
        return nt

    def instantiate_drop(self, nt):
        if nt.info.kind != "object":
            return
        c = nt
        while c is not None:
            ds = c.info.methods.get("drop")
            if ds:
                d = ds[0]
                if d.params:
                    self.error("`drop` takes no parameters", d.name_span)
                    return
                fi = self.instantiate(d, dict(c.subst), c)
                nt.drop_fn = fi
                return
            c = c.base

    def infer_generic_ctor(self, e, info):
        tvs = [TypeVar(origin=e.span) for _ in info.type_params]
        subst = dict(zip(info.type_params, tvs))
        decl = info.decl
        inits = info.methods.get("init")
        if inits:
            d = inits[0]
            ptypes = [self.resolve_type(p.type, subst, info.module) if p.type else TypeVar() for p in d.params]
            for a, pt in zip(e.args, ptypes):
                t = self.check_expr(a.value, pt)
                self.default_type(t)
                self.unify(pt, t) or self.can_coerce(t, pt)
        else:
            fields = [f for f in decl.fields]
            pos = 0
            for a in e.args:
                if a.name is not None:
                    f = next((f for f in fields if f.name == a.name), None)
                else:
                    f = fields[pos] if pos < len(fields) else None
                    pos += 1
                if f is None or f.type is None:
                    self.check_expr(a.value)
                    continue
                ft = self.resolve_type(f.type, subst, info.module)
                t = self.check_expr(a.value, ft)
                self.default_type(t)
                if not self.try_unify(ft, t):
                    self.can_coerce(t, ft)
        args = []
        for name, tv in zip(info.type_params, tvs):
            z = zonk(tv)
            if has_tvars(z):
                self.error(f"cannot infer type argument `{name}` for `{info.name}`", e.span,
                           help=f"write it explicitly: `{info.name}<{', '.join('int' for _ in info.type_params)}>(...)`")
                return None
            args.append(z)
        return self.nominal(info, args)

    def variant_ctor(self, e, nt, idx):
        vn, vv, fields = nt.info.variants[idx]
        if len(e.args) != len(fields):
            self.error(f"choice `{vn}` needs {len(fields)} value(s) but {len(e.args)} were given", e.span)
        vals = []
        for i, (fname, ft) in enumerate(fields):
            a = next((x for x in e.args if x.name == fname), None)
            if a is None:
                pos = [x for x in e.args if x.name is None]
                a = pos[i] if i < len(pos) else None
            if a is None:
                self.error(f"missing value for `{fname}` in choice `{vn}`", e.span)
                vals.append(None)
                continue
            self.check_expr(a.value, ft)
            vals.append(self.coerce(a.value, ft))
        e.ckind = "variant"
        e.etype = nt
        e.vindex = idx
        e.cargs = vals
        return nt

    # ---------------------------------------------------------------- SIMD vectors
    def vec_args(self, e, n):
        if len(e.args) != n:
            self.error(f"this takes {n} argument(s) but {len(e.args)} were given", e.span)
            for a in e.args:
                if not getattr(a.value, "_checked", False):
                    self.check_expr(a.value)
            return None
        return [a.value for a in e.args]

    def vec_lane_arg(self, x, vt):
        self.check_expr(x, vt.elem)
        return self.coerce(x, vt.elem, "lane value")

    def vec_construct(self, e, vt):
        """f32x4(a, b, c, d) sets every lane; f32x4(x) sets all lanes to x."""
        e.ckind = "builtin"
        e.recv = None
        if len(e.args) == 1:
            e.bname = "vec.splat"
            e.cargs = [self.vec_lane_arg(e.args[0].value, vt)]
            return vt
        if len(e.args) != vt.n:
            self.error(f"`{vt}` takes {vt.n} lane values (or one, to set every lane), but {len(e.args)} were given",
                       e.span, help=f"for example `{vt}({', '.join(['0'] * vt.n)})`")
            for a in e.args:
                self.check_expr(a.value)
            return vt
        e.bname = "vec.make"
        e.cargs = [self.vec_lane_arg(a.value, vt) for a in e.args]
        return vt

    def vec_static(self, e, vt, name):
        e.ckind = "builtin"
        e.recv = None
        if name == "load":
            args = self.vec_args(e, 2)
            if args is None:
                return vt
            lt_ = resolve(self.check_expr(args[0], ListT(vt.elem)))
            if not (isinstance(lt_, ListT) and resolve(lt_.elem).key() == vt.elem.key()) and \
                    not isinstance(lt_, ErrorT):
                self.error(f"`{vt}.load` reads from a `[{vt.elem}]` list, not `{lt_}`", args[0].span)
            self.check_expr(args[1], INT)
            e.bname = "vec.load"
            e.cargs = [args[0], self.coerce(args[1], INT)]
            return vt
        self.error(f"`{vt}` has no task `{name}`", e.span,
                   help=f"build one with `{vt}(...)` or read one from a list with `{vt}.load(xs, i)`")
        for a in e.args:
            self.check_expr(a.value)
        return ERR

    VEC_METHODS = ("sum", "min", "max", "dot", "abs", "sqrt", "floor", "ceil", "round", "fma", "clamp",
                   "with", "store", "lanes")

    def vec_method(self, e, obj, vt, name):
        e.ckind = "builtin"
        e.recv = obj
        fl = vt.elem.is_float

        def fin(bname, cargs, ret):
            e.bname = bname
            e.cargs = cargs
            return ret

        def same(x):
            self.check_expr(x, vt)
            return self.coerce(x, vt, "argument")

        if name in ("sum",) or (name in ("min", "max") and not e.args):
            if self.vec_args(e, 0) is None:
                return vt.elem
            return fin(f"vec.reduce_{name}", [], vt.elem)
        if name in ("min", "max"):
            args = self.vec_args(e, 1)
            return fin(f"vec.{name}", [same(args[0])] if args else [], vt)
        if name == "dot":
            args = self.vec_args(e, 1)
            return fin("vec.dot", [same(args[0])] if args else [], vt.elem)
        if name == "abs":
            if self.vec_args(e, 0) is not None and vt.elem.kind == "uint":
                self.error(f"`.abs()` on unsigned `{vt}` changes nothing", e.span)
            return fin("vec.abs", [], vt)
        if name in ("sqrt", "floor", "ceil", "round"):
            self.vec_args(e, 0)
            if not fl:
                self.error(f"`.{name}()` needs a float vector, not `{vt}`", e.span)
            return fin(f"vec.{name}", [], vt)
        if name == "fma":
            args = self.vec_args(e, 2)
            if not fl:
                self.error(f"`.fma(b, c)` needs a float vector, not `{vt}`", e.span)
            return fin("vec.fma", [same(a) for a in args] if args else [], vt)
        if name == "clamp":
            args = self.vec_args(e, 2)
            return fin("vec.clamp", [same(a) for a in args] if args else [], vt)
        if name == "with":
            args = self.vec_args(e, 2)
            if args is None:
                return vt
            self.check_expr(args[0], INT)
            c = self.const_eval(args[0])
            if isinstance(c, int) and not (0 <= c < vt.n):
                self.error(f"lane {c} is out of range for `{vt}`, which has lanes 0 to {vt.n - 1}", args[0].span)
            return fin("vec.with", [self.coerce(args[0], INT), self.vec_lane_arg(args[1], vt)], vt)
        if name == "store":
            args = self.vec_args(e, 2)
            if args is None:
                return VOID
            lt_ = resolve(self.check_expr(args[0], ListT(vt.elem)))
            if not (isinstance(lt_, ListT) and resolve(lt_.elem).key() == vt.elem.key()) and \
                    not isinstance(lt_, ErrorT):
                self.error(f"`.store` writes into a `[{vt.elem}]` list, not `{lt_}`", args[0].span)
            self.check_expr(args[1], INT)
            return fin("vec.store", [args[0], self.coerce(args[1], INT)], VOID)
        if name == "lanes":
            self.vec_args(e, 0)
            return fin("vec.lanes", [], ListT(vt.elem))
        self.error(f"`{vt}` has no task `{name}`", e.span,
                   help=self.suggest_from(name, list(self.VEC_METHODS)))
        for a in e.args:
            if not getattr(a.value, "_checked", False):
                self.check_expr(a.value)
        return ERR

    def vec_binary(self, e, op, l, r):
        """Lane-wise arithmetic. A plain number on either side is used in every lane."""
        vt = l if isinstance(l, VecT) else r
        if op in ("==", "!="):
            if not (isinstance(l, VecT) and isinstance(r, VecT) and l.key() == r.key()):
                self.error(f"cannot compare `{l}` with `{r}`", e.span)
            return BOOL
        allowed = ("+", "-", "*", "/", "&", "|", "^") if vt.elem.is_int else ("+", "-", "*", "/")
        if op == "/" and vt.elem.is_int:
            self.error(f"`/` is not available on integer vectors like `{vt}`", e.span,
                       help="vector hardware has no integer division; convert the lanes to float, or divide "
                            "each lane with `v[i]`")
            return ERR
        if op not in allowed:
            extra = "; compare lanes one by one with `v[i]`" if op in ("<", ">", "<=", ">=") else ""
            self.error(f"operator `{op}` cannot be used with `{vt}`", e.span,
                       help=f"vectors support {', '.join('`' + o + '`' for o in allowed if o != '/' or vt.elem.is_float)}"
                            f" lane by lane, and `==`/`!=` for the whole vector{extra}")
            return ERR
        for side in ("left", "right"):
            st = l if side == "left" else r
            if isinstance(st, VecT):
                if st.key() != vt.key():
                    self.error(f"cannot combine `{l}` and `{r}`", e.span,
                               help="both vectors need the same lane type and count")
                    return ERR
                continue
            if not is_numeric(st):
                self.error(f"cannot combine `{l}` and `{r}`", e.span)
                return ERR
            node = getattr(e, side)
            setattr(e, side, self.coerce(node, vt.elem, "lane value") if self.can_coerce(st, vt.elem)
                    else self.cast_node(node, vt.elem))
            setattr(e, "splat_" + side, True)
        return vt

    # ---------------------------------------------------------------- builtin calls
    def builtin_call(self, e, name, exp):
        args = e.args
        e.ckind = "builtin"
        e.bname = name
        e.recv = None

        def need(n):
            if len(args) != n:
                self.error(f"`{name}` takes {n} argument(s) but {len(args)} were given", e.span)
                for a in args:
                    self.check_expr(a.value)
                return False
            return True
        conv_targets = {"i8": I8, "i16": I16, "i32": I32, "i64": INT, "u8": U8, "byte": U8, "u16": U16,
                        "u32": U32, "u64": U64, "f32": F32, "f64": FLOAT}
        if name == "len":
            if not need(1):
                return INT
            t = resolve(self.check_expr(args[0].value))
            if self.builtin_property(t, "len") is None and not isinstance(t, ErrorT):
                self.error(f"`len` cannot be used with `{t}`", args[0].span)
            e.cargs = [args[0].value]
            return INT
        if name == "str":
            if not need(1):
                return STR
            t = self.check_expr(args[0].value)
            self.default_type(t)
            e.cargs = [args[0].value]
            return STR
        if name in ("int", "float") or name in conv_targets:
            target = INT if name == "int" else FLOAT if name == "float" else conv_targets[name]
            if not need(1):
                return target
            t = self.check_expr(args[0].value, None)
            self.default_type(t)
            r = resolve(t)
            e.cargs = [args[0].value]
            e.target = target
            if r is STR:
                e.bname = "parse"
                if self.fn.attempt_depth == 0:
                    self.fn.fails_directly = True
                return target
            if isinstance(r, Prim) and r.kind in ("int", "uint", "float", "char", "bool"):
                e.bname = "numconv"
                return target
            if is_enum(r) and not r.info.has_payload and target.is_int:
                e.bname = "enum2int"
                return target
            if not isinstance(r, ErrorT):
                self.error(f"cannot convert `{r}` to `{target}`", args[0].span)
            return target
        if name == "char":
            if not need(1):
                return CHAR
            t = self.check_expr(args[0].value)
            self.default_type(t)
            if not is_int(t) and not isinstance(resolve(t), ErrorT):
                self.error("`char(x)` needs an integer code point", args[0].span)
            e.cargs = [args[0].value]
            e.bname = "numconv"
            e.target = CHAR
            return CHAR
        if name == "typeof":
            if not need(1):
                return STR
            t = self.check_expr(args[0].value)
            self.default_type(t)
            e.cargs = [args[0].value]
            return STR
        if name == "spawn":
            if not need(1):
                return ERR
            t = self.check_expr(args[0].value, FuncT([], TypeVar()))
            r = resolve(t)
            if not isinstance(r, FuncT) or r.params:
                self.error("`spawn` needs a task with no parameters, e.g. `spawn(() => work(5))`", args[0].span)
                return ERR
            e.cargs = [args[0].value]
            self.default_type(r.ret)
            return FutureT(r.ret)
        if name == "panic":
            if not need(1):
                return NEVER
            self.check_expr(args[0].value, STR)
            e.cargs = [self.coerce(args[0].value, STR)]
            return NEVER
        if name == "unreachable":
            e.cargs = []
            return NEVER
        if name == "assert":
            if len(args) not in (1, 2):
                self.error("`assert` takes a condition and an optional message", e.span)
                return VOID
            self.check_cond(args[0].value)
            e.cargs = [args[0].value]
            if len(args) == 2:
                self.check_expr(args[1].value, STR)
                e.cargs.append(self.coerce(args[1].value, STR))
            return VOID
        if name == "exit":
            if not need(1):
                return NEVER
            self.check_expr(args[0].value, INT)
            e.cargs = [self.coerce(args[0].value, INT)]
            return NEVER
        if name == "channel":
            r = resolve(exp) if exp is not None else None
            if e.type_args:
                inner = self.resolve_type(e.type_args[0])
            elif isinstance(r, ChannelT):
                inner = r.inner
            else:
                inner = TypeVar(origin=e.span)
            cap = None
            if args:
                self.check_expr(args[0].value, INT)
                cap = self.coerce(args[0].value, INT)
            e.cargs = [cap] if cap is not None else []
            t = ChannelT(inner)
            return t
        if name == "wait_all":
            if not need(1):
                return VOID
            t = self.check_expr(args[0].value)
            e.cargs = [args[0].value]
            return VOID
        self.error(f"`{name}` is not available yet", e.span)
        return ERR

    def builtin_method(self, e, obj, r, name, exp):
        """Methods on built-in types.  Returns the result type or None if unknown."""
        e.ckind = "builtin"
        e.recv = obj
        e.bname = None
        args = e.args

        def chk(i, t, what="argument"):
            if i >= len(args):
                return None
            self.check_expr(args[i].value, t)
            return self.coerce(args[i].value, t, what)

        def arity(n):
            if len(args) != n:
                self.error(f"`.{name}()` takes {n} argument(s) but {len(args)} were given", e.span)
                for a in args:
                    if not getattr(a.value, "_checked", False):
                        self.check_expr(a.value)
                return False
            return True

        def done(bname, cargs, ret):
            e.bname = bname
            e.cargs = [c for c in cargs if c is not None]
            return ret

        if name in ("len", "isEmpty") and self.builtin_property(r, name) is not None:
            if not arity(0):
                return INT
            e.ckind = "prop_call"
            return done(name, [], self.builtin_property(r, name))
        if isinstance(r, ListT):
            el = r.elem
            if name == "push":
                if not arity(1):
                    return VOID
                self.mark_mutation(obj)
                return done("list.push", [chk(0, el)], VOID)
            if name == "pop":
                if not arity(0):
                    return el
                self.mark_mutation(obj)
                return done("list.pop", [], el)
            if name == "insert":
                if not arity(2):
                    return VOID
                self.mark_mutation(obj)
                return done("list.insert", [chk(0, INT), chk(1, el)], VOID)
            if name == "remove":
                if not arity(1):
                    return el
                self.mark_mutation(obj)
                return done("list.remove", [chk(0, INT)], el)
            if name == "clear":
                if not arity(0):
                    return VOID
                self.mark_mutation(obj)
                return done("list.clear", [], VOID)
            if name == "reserve":
                if not arity(1):
                    return VOID
                return done("list.reserve", [chk(0, INT)], VOID)
            if name == "resize":
                if len(args) not in (1, 2):
                    arity(2)
                    return VOID
                self.mark_mutation(obj)
                fill = chk(1, el) if len(args) == 2 else None
                if fill is None and resolve(el).needs_drop():
                    self.error("`resize` of a list of references needs a fill value: `xs.resize(n, value)`", e.span)
                return done("list.resize", [chk(0, INT), fill], VOID)
            if name == "copy":
                if not arity(0):
                    return r
                return done("list.copy", [], r)
            if name == "extend":
                if not arity(1):
                    return VOID
                self.mark_mutation(obj)
                return done("list.extend", [chk(0, r)], VOID)
            if name == "reverse":
                if not arity(0):
                    return VOID
                self.mark_mutation(obj)
                return done("list.reverse", [], VOID)
            if name in ("contains", "indexOf"):
                if not arity(1):
                    return BOOL
                a = chk(0, el)
                self.require_eq(el, e.span)
                return done("list." + name, [a], BOOL if name == "contains" else INT)
            if name == "last":
                if not arity(0):
                    return el
                return done("list.last", [], el)
            if name == "first":
                if not arity(0):
                    return el
                return done("list.first", [], el)
            if name == "swap":
                if not arity(2):
                    return VOID
                return done("list.swap", [chk(0, INT), chk(1, INT)], VOID)
            if name == "view":
                if not arity(0):
                    return ViewT(el)
                return done("list.view", [], ViewT(el))
            if name == "data":
                if not arity(0):
                    return PtrT(el)
                if not self.in_unsafe():
                    self.error("`.data()` gives a raw pointer and requires `unsafe`", e.span)
                return done("list.data", [], PtrT(el))
            return None
        if isinstance(r, ArrayT):
            if name == "view":
                if not arity(0):
                    return ViewT(r.elem)
                if not self.is_lvalue_base(obj):
                    self.error("can only take a view of an array stored in a variable", e.span)
                return done("array.view", [], ViewT(r.elem))
            if name == "toList":
                if not arity(0):
                    return ListT(r.elem)
                return done("array.toList", [], ListT(r.elem))
            if name == "data":
                if not self.in_unsafe():
                    self.error("`.data()` gives a raw pointer and requires `unsafe`", e.span)
                return done("array.data", [], PtrT(r.elem))
            if name == "fill":
                if not arity(1):
                    return VOID
                self.mark_base_write(obj)
                return done("array.fill", [chk(0, r.elem)], VOID)
            return None
        if isinstance(r, ViewT):
            if name == "toList":
                if not arity(0):
                    return ListT(r.elem)
                return done("view.toList", [], ListT(r.elem))
            if name == "data":
                if not self.in_unsafe():
                    self.error("`.data()` gives a raw pointer and requires `unsafe`", e.span)
                return done("view.data", [], PtrT(r.elem))
            return None
        if r is STR:
            table = {
                "upper": ([], STR), "lower": ([], STR), "trim": ([], STR),
                "contains": ([STR], BOOL), "startsWith": ([STR], BOOL), "endsWith": ([STR], BOOL),
                "find": ([STR], INT), "replace": ([STR, STR], STR), "split": ([STR], ListT(STR)),
                "repeat": ([INT], STR), "chars": ([], ListT(CHAR)), "bytes": ([], ListT(U8)),
                "toInt": ([], INT), "toFloat": ([], FLOAT), "lines": ([], ListT(STR)),
                "charCount": ([], INT), "trimStart": ([], STR), "trimEnd": ([], STR),
                "padLeft": ([INT], STR), "padRight": ([INT], STR), "reverse": ([], STR),
                "hash": ([], U64),
            }
            if name in table:
                ps, ret = table[name]
                if not arity(len(ps)):
                    return ret
                if name in ("toInt", "toFloat") and self.fn.attempt_depth == 0:
                    self.fn.fails_directly = True
                return done("str." + name, [chk(i, p) for i, p in enumerate(ps)], ret)
            return None
        if isinstance(r, MapT):
            if name == "get":
                if not arity(1):
                    return OptT(r.v)
                return done("map.get", [chk(0, r.k, "key")], OptT(r.v))
            if name == "has":
                if not arity(1):
                    return BOOL
                return done("map.has", [chk(0, r.k, "key")], BOOL)
            if name == "remove":
                if not arity(1):
                    return BOOL
                self.mark_mutation(obj)
                return done("map.remove", [chk(0, r.k, "key")], BOOL)
            if name == "keys":
                if not arity(0):
                    return ListT(r.k)
                return done("map.keys", [], ListT(r.k))
            if name == "values":
                if not arity(0):
                    return ListT(r.v)
                return done("map.values", [], ListT(r.v))
            if name == "clear":
                if not arity(0):
                    return VOID
                self.mark_mutation(obj)
                return done("map.clear", [], VOID)
            if name == "set":
                if not arity(2):
                    return VOID
                self.mark_mutation(obj)
                return done("map.set", [chk(0, r.k, "key"), chk(1, r.v)], VOID)
            return None
        if isinstance(r, SetT):
            if name in ("add", "has", "remove"):
                if not arity(1):
                    return BOOL
                if name != "has":
                    self.mark_mutation(obj)
                return done("set." + name, [chk(0, r.elem)], BOOL if name != "add" else VOID)
            if name == "items":
                if not arity(0):
                    return ListT(r.elem)
                return done("set.items", [], ListT(r.elem))
            if name == "clear":
                if not arity(0):
                    return VOID
                self.mark_mutation(obj)
                return done("set.clear", [], VOID)
            return None
        if isinstance(r, FutureT):
            if name == "done":
                if not arity(0):
                    return BOOL
                return done("future.done", [], BOOL)
            if name == "result":
                if not arity(0):
                    return r.inner
                self.note_unknown_call()
                return done("future.wait", [], r.inner)
            return None
        if isinstance(r, WeakT):
            if name == "get":
                if not arity(0):
                    return OptT(r.inner)
                return done("weak.get", [], OptT(r.inner))
            if name == "alive":
                if not arity(0):
                    return BOOL
                return done("weak.alive", [], BOOL)
            if name == "clear":
                if not arity(0):
                    return VOID
                self.weak_clear_target(obj)
                return done("weak.clear", [], VOID)
            return None
        if isinstance(r, ChannelT):
            if name == "send":
                if not arity(1):
                    return VOID
                return done("chan.send", [chk(0, r.inner)], VOID)
            if name == "receive":
                if not arity(0):
                    return OptT(r.inner)
                return done("chan.receive", [], OptT(r.inner))
            if name == "close":
                if not arity(0):
                    return VOID
                return done("chan.close", [], VOID)
            return None
        return None

    def mark_mutation(self, obj):
        if isinstance(obj, A.Name) and getattr(obj, "ref", (None,))[0] == "var":
            v = obj.ref[1].root()
            f = self.fn
            if f is not None and f.is_lambda and getattr(f, "parallel", False) and v.fn is not f:
                f.mutated = getattr(f, "mutated", {})
                f.mutated[v] = True

    def require_eq(self, t, span):
        r = resolve(t)
        if isinstance(r, FuncT):
            self.error("tasks cannot be compared for equality", span)


BUILTIN_METHOD_NAMES = {
    "ListT": ["push", "pop", "insert", "remove", "clear", "copy", "extend", "reverse", "contains", "indexOf",
              "last", "first", "swap", "len", "isEmpty", "reserve", "resize", "view", "map", "filter", "sort",
              "reduce", "sum", "join", "any", "all"],
    "StrT": ["upper", "lower", "trim", "contains", "startsWith", "endsWith", "find", "replace", "split", "repeat",
             "chars", "bytes", "toInt", "toFloat", "len", "isEmpty", "lines"],
    "MapT": ["get", "has", "remove", "keys", "values", "clear", "len", "isEmpty", "set"],
    "SetT": ["add", "has", "remove", "items", "clear", "len", "isEmpty"],
    "ChannelT": ["send", "receive", "close"],
    "WeakT": ["get", "alive", "clear"],
}
ALIASES_FOR_METHODS = {"recv": "receive", "length": "len", "size": "len", "append": "push", "add": "push",
                       "includes": "contains", "has": "contains", "toUpper": "upper", "toLower": "lower",
                       "strip": "trim", "indexOf": "find"}
