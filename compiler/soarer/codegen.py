"""LLVM IR code generation for checked Soarer programs.

Ownership convention
--------------------
* `gen_expr` returns an *owned* value: for managed types the caller holds one
  reference and must either store it (transfer) or release it.
* `gen_borrow` returns a value the caller may use until the end of the current
  statement; it registers owned temporaries for release.
* Parameters are borrowed; locals own their values and are released when their
  scope ends (on every exit path: fallthrough, give, stop, skip, errors).
"""
from __future__ import annotations

import os
import struct
from contextlib import contextmanager

from . import syntax as A
from .layout import Layout
from .symbols import FnInst, Var
from .typesys import (
    BOOL, CHAR, CSTR, FLOAT, I32, INT, NEVER, STR, U64, VOID,
    ArrayT, ChannelT, FuncT, FutureT, GenT, WeakT, ListT, MapT, NominalT, OptT, Prim, PtrT, RangeT, SetT, StrT,
    TupleT, UnionT, ViewT, VecT, is_enum, is_object, is_shape, resolve, zonk,
)


SMALL_INTS = ("i1", "i8", "i16")
FRESH_ALLOCS = ("soar_list_new",)

class CodegenError(Exception):
    """A program the code generator cannot compile. The driver reports it like any other
    compile error, at `span` when there is one."""

    def __init__(self, message, span=None):
        super().__init__(message)
        self.span = span


def llstr(s: str) -> str:
    out = []
    for b in s.encode("utf-8"):
        if 32 <= b < 127 and b not in (34, 92):
            out.append(chr(b))
        else:
            out.append(f"\\{b:02X}")
    return "".join(out)


def qname(s: str) -> str:
    return '"' + s.replace("\\", "\\5C").replace('"', "\\22") + '"'


class Scope:
    def __init__(self):
        self.items = []  # ('var', Var) | ('defer', Stmt)


class LoopCtx:
    def __init__(self, brk, cont, depth, tdepth):
        self.brk, self.cont, self.depth, self.tdepth = brk, cont, depth, tdepth


# list literals of at least this many numbers are copied from a constant array
TABLE_MIN = 16
TABLE_BYTES = {"i8": 1, "i16": 2, "i32": 4, "i64": 8, "float": 4, "double": 8}


class FnState:
    def __init__(self, fi, ret_lt):
        self.fi = fi
        self.ret_lt = ret_lt
        self.lines = []
        self.allocas = []
        self.n = 0
        self.term = False
        self.scopes: list[Scope] = []
        self.temps: list[list] = [[]]
        self.loops: list[LoopCtx] = []
        self.attempts = []
        self.slots = {}
        self.gen = None  # generator handle inside a generator body
        self.tbaa = {}  # pointer temp -> "hdr" | "data" | "elem" (see CodeGen.load)
        self.data_bases = set()
        self.gen_me_copy = None
        self.gen_pre = []
        self.coro_tail = []
        self.dbg_sp = None  # DISubprogram of this function (debug info builds)
        self.dbg_loc = None  # current DILocation
        self.env = None
        self.no_err_checks = 0
        self.tmp_slots = {}


LIST_PLACE_METHODS = ("push", "pop", "insert", "remove", "reserve", "first", "last", "swap", "copy")


class CodeGen:
    def __init__(self, checker, opts):
        self.checker = checker
        self.opts = opts
        self.debug = opts.get("debug", True)
        self.layout = Layout(self)
        self.lt = self.layout.lt
        self.out_funcs = []
        self.mds = []
        self.md_n = 0
        self.di_files = {}
        self.di_locs = {}
        self.di_types = {}
        self.global_vars = {}
        self.di_cu = None
        self.di_sub_type = None
        self.globals = []
        self.strings = {}
        self.string_of = {}  # a constant string's global: its text
        self.cstrings = {}
        self.n_tables = 0
        self.decls = {}
        self.helpers = {}
        self.fn_names = {}
        self.global_names = {}
        self.f: FnState | None = None
        self.vtables = {}
        self.itables = {}
        self.wrappers = {}
        self.emitted = set()
        self.label_n = 0
        self.slots_cache = {}

    # ================================================================ emission helpers
    def emit(self, s):
        f = self.f
        if f.term:
            f.lines.append(f"dead{self.new_id()}:")
            f.term = False
        if f.dbg_loc is not None:
            s += ", !dbg " + f.dbg_loc
        f.lines.append("  " + s)

    # ---------------------------------------------------------------- DWARF debug info
    def md(self, text):
        self.md_n += 1
        name = f"!{self.md_n}"
        self.mds.append(f"{name} = {text}")
        return name

    def md_reserve(self):
        """A metadata number whose text is filled in later with md_set (for recursive types)."""
        name = self.md("!{}")
        self._md_index = getattr(self, "_md_index", {})
        self._md_index[name] = len(self.mds) - 1
        return name

    def md_set(self, name, text):
        self.mds[self._md_index[name]] = f"{name} = {text}"

    # ---------------------------------------------------------------- debug info: types
    def di_basic(self, name, bits, enc):
        key = ("basic", name)
        if key not in self.di_types:
            self.di_types[key] = self.md(f'!DIBasicType(name: "{name}", size: {bits}, encoding: {enc})')
        return self.di_types[key]

    def di_ptr(self, base):
        b = base if base is not None else "null"
        return self.md(f"!DIDerivedType(tag: DW_TAG_pointer_type, baseType: {b}, size: 64)")

    def di_struct(self, name, size, members, ident=None, node=None):
        """members: [(name, di_type, offset_bytes, size_bytes)]"""
        node = node or self.md_reserve()
        els = []
        for mname, mt, off, msz in members:
            if mt is None:
                continue
            els.append(self.md(f'!DIDerivedType(tag: DW_TAG_member, name: "{mname}", scope: {node}, '
                               f'baseType: {mt}, size: {msz * 8}, offset: {off * 8})'))
        el = self.md("!{" + ", ".join(els) + "}")
        idf = f', identifier: "{ident}"' if ident else ""
        self.md_set(node, f'!DICompositeType(tag: DW_TAG_structure_type, name: "{name}", size: {size * 8}, '
                          f'elements: {el}{idf})')
        return node

    def di_fields(self, tys, start=0):
        """byte offsets of consecutive fields laid out like an LLVM struct, from `start`"""
        offs, off = [], start
        for t in tys:
            sz, al = self.layout.size_align(t)
            off = (off + al - 1) // al * al
            offs.append((off, sz))
            off += sz
        return offs

    def di_type(self, t):
        """DWARF type for a Soarer type, or None when it is not described."""
        t = resolve(t)
        try:
            key = zonk(t).key()
        except Exception:
            return None
        if key in self.di_types:
            return self.di_types[key]
        r = None
        if isinstance(t, Prim):
            if t is VOID or t is NEVER:
                return None
            if t is BOOL:
                r = self.di_basic("bool", 8, "DW_ATE_boolean")
            elif t is CHAR:
                r = self.di_basic("char", 32, "DW_ATE_UTF")
            elif t is CSTR:
                r = self.di_ptr(self.di_basic("u8", 8, "DW_ATE_unsigned_char"))
            elif t.kind == "float":
                r = self.di_basic(str(t), t.bits, "DW_ATE_float")
            else:
                signed = str(t).startswith("i") or str(t) == "int"
                r = self.di_basic(str(t), t.bits, "DW_ATE_signed" if signed else "DW_ATE_unsigned")
        elif isinstance(t, VecT):
            el = self.di_type(t.elem)
            sub_ = self.md(f"!DISubrange(count: {t.n})")
            r = self.md(f'!DICompositeType(tag: DW_TAG_array_type, name: "{t}", baseType: {el}, '
                        f'size: {t.n * t.elem.bits}, flags: DIFlagVector, elements: ' + self.md("!{" + sub_ + "}") + ")")
        elif isinstance(t, StrT):
            # { refs, drop, len, bytes... }: the lldb formatter shows the text
            node = self.md_reserve()
            self.di_types[key] = r = self.di_ptr(node)
            u8 = self.di_basic("u8", 8, "DW_ATE_unsigned_char")
            sub_ = self.md("!DISubrange(count: -1)")
            arr = self.md(f"!DICompositeType(tag: DW_TAG_array_type, baseType: {u8}, elements: "
                          + self.md("!{" + sub_ + "}") + ")")
            i64 = self.di_type(INT)
            self.di_struct("str", 24, [("refs", i64, 0, 8), ("len", i64, 16, 8), ("bytes", arr, 24, 0)],
                           "soar.str", node)
            return r
        elif isinstance(t, ListT):
            node = self.md_reserve()
            self.di_types[key] = r = self.di_ptr(node)
            i64 = self.di_type(INT)
            et = self.di_type(t.elem)
            self.di_struct(f"List<{zonk(t.elem)}>", 56,
                           [("refs", i64, 0, 8), ("len", i64, 16, 8), ("cap", i64, 24, 8),
                            ("data", self.di_ptr(et) if et else None, 40, 8)], f"soar.{key}", node)
            return r
        elif isinstance(t, (MapT, SetT)):
            node = self.md_reserve()
            self.di_types[key] = r = self.di_ptr(node)
            i64 = self.di_type(INT)
            self.di_struct(str(zonk(t)), 24, [("refs", i64, 0, 8), ("len", i64, 16, 8)], f"soar.{key}", node)
            return r
        elif isinstance(t, NominalT) and t.info.kind == "object":
            node = self.md_reserve()
            self.di_types[key] = r = self.di_ptr(node)
            self.checker.ensure_fields(t)
            tys = [f[1] for f in t.fields]
            head = 8 * self.layout.field_base(t)
            offs = self.di_fields(tys, head)
            size = (offs[-1][0] + offs[-1][1] + 7) // 8 * 8 if offs else head
            mem = [("refs", self.di_type(INT), 0, 8)]
            for f, (o, sz) in zip(t.fields, offs):
                mem.append((f[0], self.di_type(f[1]), o, sz))
            self.di_struct(str(zonk(t)), size, mem, f"soar.{key}", node)
            return r
        elif isinstance(t, NominalT) and t.info.kind == "shape":
            self.checker.ensure_fields(t)
            if "packed" in getattr(t.info, "attrs", {}):
                return None
            node = self.md_reserve()
            self.di_types[key] = node
            tys = [f[1] for f in t.fields]
            offs = self.di_fields(tys)
            size, _ = self.layout.size_align(t)
            self.di_struct(str(zonk(t)), size, [(f[0], self.di_type(f[1]), o, sz)
                                                 for f, (o, sz) in zip(t.fields, offs)], f"soar.{key}", node)
            return node
        elif isinstance(t, NominalT) and t.info.kind == "enum" and not t.info.has_payload:
            base = self.di_type(t.info.base_int)
            items = [self.md(f'!DIEnumerator(name: "{v[0]}", value: {i})') for i, v in enumerate(t.info.variants)]
            sz, _ = self.layout.size_align(t)
            r = self.md(f'!DICompositeType(tag: DW_TAG_enumeration_type, name: "{t.info.name}", '
                        f'size: {sz * 8}, baseType: {base}, elements: ' + self.md("!{" + ", ".join(items) + "}") + ")")
        elif isinstance(t, OptT) and self.layout.opt_is_ptr(t):
            # a nullable pointer: described as the pointer (null when empty)
            r = self.di_type(t.inner)
            if r is None:
                return None
        elif isinstance(t, OptT):
            inner = self.di_type(t.inner)
            if inner is None:
                return None
            offs = self.di_fields([BOOL, t.inner])
            size, _ = self.layout.size_align(t)
            r = self.di_struct(f"{zonk(t)}", size, [("has_value", self.di_type(BOOL), 0, 1),
                                                    ("value", inner, offs[1][0], offs[1][1])])
        elif isinstance(t, TupleT):
            offs = self.di_fields(t.elems)
            size, _ = self.layout.size_align(t)
            r = self.di_struct(f"{zonk(t)}", size, [(f"_{i}", self.di_type(e), o, sz)
                                                    for i, (e, (o, sz)) in enumerate(zip(t.elems, offs))])
        elif isinstance(t, (FutureT, ChannelT, GenT, WeakT, PtrT)):
            inner = self.di_type(t.pointee) if isinstance(t, PtrT) else None
            r = self.di_ptr(inner)
        self.di_types[key] = r
        return r

    def di_declare(self, slot_ptr, v, arg=0, deref=False):
        """Describe a variable stored in an alloca (llvm.dbg.declare)."""
        f = self.f
        if f.dbg_sp is None or v is None or v.span is None:
            return
        ty = self.di_type(v.ty)
        if ty is None:
            return
        if deref:
            ty = self.di_ptr(ty)
        fl = self.di_file(v.span.file.path)
        a = f", arg: {arg}" if arg else ""
        dv = self.md(f'!DILocalVariable(name: "{v.name}"{a}, scope: {f.dbg_sp}, file: {fl}, '
                     f'line: {v.span.line}, type: {ty})')
        loc = self.md(f"!DILocation(line: {v.span.line}, column: {v.span.col}, scope: {f.dbg_sp})")
        self.decls["llvm.dbg.declare"] = "declare void @llvm.dbg.declare(metadata, metadata, metadata)"
        f.allocas.append(f"call void @llvm.dbg.declare(metadata ptr {slot_ptr}, metadata {dv}, "
                         f"metadata !DIExpression()), !dbg {loc}")

    def di_file(self, path):
        n = self.di_files.get(path)
        if n is None:
            d, b = os.path.split(os.path.abspath(path))
            n = self.md(f'!DIFile(filename: "{b}", directory: "{d}")')
            self.di_files[path] = n
        return n

    def di_unit(self, path):
        if self.di_cu is None:
            f = self.di_file(path)
            self.di_cu = self.md_reserve()
            self.di_cu_file = f
            self.di_globals = []
            self.di_sub_type = self.md("!DISubroutineType(types: " + self.md("!{null}") + ")")
        return self.di_cu

    def di_finish_unit(self):
        g = ""
        if self.di_globals:
            g = ", globals: " + self.md("!{" + ", ".join(self.di_globals) + "}")
        self.md_set(self.di_cu, f'distinct !DICompileUnit(language: DW_LANG_C99, file: {self.di_cu_file}, '
                                f'producer: "soarer", isOptimized: false, runtimeVersion: 0, '
                                f'emissionKind: FullDebug{g})')

    def di_subprogram(self, fi, llvm_name):
        """A DISubprogram for one LLVM function, or None when debug info is off."""
        if not self.opts.get("dwarf") or fi is None:
            return None
        span = fi.decl.span if fi.decl is not None and fi.decl.span is not None else None
        if span is None and fi.body:
            span = fi.body[0].span
        if span is None:
            return None
        cu = self.di_unit(span.file.path)
        f = self.di_file(span.file.path)
        nm = fi.name.replace('"', "")
        link = llvm_name[1:].strip('"')
        return self.md(f'distinct !DISubprogram(name: "{nm}", linkageName: "{link}", scope: {f}, file: {f}, '
                       f'line: {span.line}, type: {self.di_sub_type}, scopeLine: {span.line}, '
                       f'spFlags: DISPFlagDefinition, unit: {cu})')

    def di_loc(self, span):
        f = self.f
        if f.dbg_sp is None or span is None:
            return
        key = (span.line, span.col, f.dbg_sp)
        n = self.di_locs.get(key)
        if n is None:
            n = self.md(f"!DILocation(line: {span.line}, column: {span.col}, scope: {f.dbg_sp})")
            self.di_locs[key] = n
        f.dbg_loc = n

    def new_id(self):
        self.label_n += 1
        return self.label_n

    def tmp(self):
        self.f.n += 1
        return f"%t{self.f.n}"

    def label(self, prefix="L"):
        return f"{prefix}{self.new_id()}"

    def block(self, lbl):
        f = self.f
        if not f.term:
            f.lines.append(f"  br label %{lbl}")
        f.lines.append(f"{lbl}:")
        f.term = False

    def br(self, lbl):
        if not self.f.term:
            self.f.lines.append(f"  br label %{lbl}")
            self.f.term = True

    def cbr(self, c, a, b):
        self.emit(f"br i1 {c}, label %{a}, label %{b}")
        self.f.term = True

    def ret(self, s):
        if self.f.gen is not None:
            self.emit("br label %g.final")  # a generator body ends at its final suspend point
        else:
            self.emit(s)
        self.f.term = True

    def alloca(self, lt, zero=False):
        self.f.n += 1
        name = f"%a{self.f.n}"
        self.f.allocas.append(f"  {name} = alloca {lt}, align 16" if "x i64" in lt or "{" in lt else
                              f"  {name} = alloca {lt}")
        if zero:
            self.f.allocas.append(f"  store {lt} zeroinitializer, ptr {name}")
        return name

    def decl(self, name, ret, params, extra=""):
        if name not in self.decls:
            self.decls[name] = f"declare {ret} @{name}({params}){extra}"

    def call(self, ret, name, args, at=None, ret_attr=""):
        """Call a function by name (runtime or generated). args: list of (lt, val)."""
        a = ", ".join(f"{t} {v}" for t, v in args)
        callee = name if name.startswith("@") or name.startswith("%") else "@" + name
        if ret == "void":
            self.emit(f"call void {callee}({a})")
            return None
        t = self.tmp()
        self.emit(f"{t} = call {ret_attr}{ret} {callee}({a})")
        return t

    def rt(self, name, ret, params, args):
        """Call a runtime function, declaring it on first use."""
        # the C ABIs (x86-64 SysV, Apple arm64) want bool/uint8_t arguments and results
        # extended to a full register; the runtime's small types are all unsigned
        params = [p + " zeroext" if p in SMALL_INTS else p for p in params]
        rret = "zeroext " + ret if ret in SMALL_INTS else ret
        if name in FRESH_ALLOCS:
            rret = "noalias " + rret  # returns new memory nothing else points to (like malloc)
        self.decl(name, rret, ", ".join(params))
        return self.call(ret, name, list(zip(params, args)), ret_attr="zeroext " if ret in SMALL_INTS else "")

    def c_ext(self, t):
        """The extension attribute a C function needs for a parameter or result of type t."""
        r = resolve(t)
        if r is BOOL:
            return "zeroext"
        if isinstance(r, Prim) and r.is_int and r.bits < 32:
            return "signext" if r.is_signed else "zeroext"
        return ""

    def loc(self, span):
        if span is None:
            return "null"
        from .diagnostics import display_path
        path = display_path(span.file.path)
        return self.cstr(f"{path}:{span.line}:{span.col}")

    def cstr(self, s):
        g = self.cstrings.get(s)
        if g is None:
            g = f"@.c{len(self.cstrings)}"
            data = s.encode("utf-8")
            self.globals.append(f'{g} = private unnamed_addr constant [{len(data) + 1} x i8] c"{llstr(s)}\\00"')
            self.cstrings[s] = g
        return g

    def const_str(self, s):
        g = self.strings.get(s)
        if g is None:
            g = f"@.s{len(self.strings)}"
            n = len(s.encode("utf-8"))
            self.globals.append(
                f'{g} = private unnamed_addr constant {{ i64, ptr, i64, [{n + 1} x i8] }} '
                f'{{ i64 -1, ptr null, i64 {n}, [{n + 1} x i8] c"{llstr(s)}\\00" }}, align 8')
            self.strings[s] = g
            self.string_of[g] = s
        return g

    def zero(self, t):
        lt = self.lt(t)
        if lt == "ptr":
            return "null"
        if lt in ("i1",):
            return "false"
        if lt.startswith("i"):
            return "0"
        if lt in ("float", "double"):
            return "0.0"
        return "zeroinitializer"

    def fconst(self, v, t):
        r = resolve(t)
        if r.bits == 32:
            v = struct.unpack("f", struct.pack("f", v))[0]
        return "0x%016X" % struct.unpack("<Q", struct.pack("<d", float(v)))[0]

    def iconst(self, v, t):
        r = resolve(t)
        bits = r.bits if isinstance(r, Prim) else 64
        if r is BOOL:
            return "true" if v else "false"
        v &= (1 << bits) - 1
        if v >= 1 << (bits - 1):
            v -= 1 << bits
        return str(v)

    # ================================================================ types & sizes
    def ty(self, e):
        return zonk(e.ty)

    def sizeof(self, lt):
        p = self.tmp()
        self.emit(f"{p} = getelementptr {lt}, ptr null, i32 1")
        s = self.tmp()
        self.emit(f"{s} = ptrtoint ptr {p} to i64")
        return s

    def needs_drop(self, t):
        return resolve(t).needs_drop()

    def is_managed_ptr(self, t):
        """A non-null reference-counted pointer. (Optionals of them are nullable pointers;
        they go through the retain/drop helpers, which skip null inline, so an empty value
        costs no runtime call.)"""
        t = resolve(t)
        return t.managed and self.lt(t) == "ptr" and not isinstance(t, OptT)

    # ================================================================ optionals
    # An optional is { i1 has, T value }, except an optional of a reference-counted pointer,
    # which is the pointer, null when empty (Layout.opt_is_ptr).
    def opt_has(self, t, v):
        t = resolve(t)
        if self.layout.opt_is_ptr(t):
            c = self.tmp()
            self.emit(f"{c} = icmp ne ptr {v}, null")
            return c
        return self.extract(self.lt(t), v, 0)

    def opt_value(self, t, v):
        t = resolve(t)
        if self.layout.opt_is_ptr(t):
            return v
        return self.extract(self.lt(t), v, 1)

    def opt_some(self, t, v):
        t = resolve(t)
        if self.layout.opt_is_ptr(t):
            return v
        lt = self.lt(t)
        a = self.insert(lt, "undef", "i1", "true", 0)
        return self.insert(lt, a, self.lt(t.inner), v, 1)

    def opt_has_at(self, t, p):
        t = resolve(t)
        if self.layout.opt_is_ptr(t):
            return self.opt_has(t, self.load("ptr", p))
        return self.load("i1", self.gep(self.lt(t), p, 0, 0))

    def opt_value_at(self, t, p):
        """Address of the value inside the optional at p."""
        t = resolve(t)
        if self.layout.opt_is_ptr(t):
            return p
        return self.gep(self.lt(t), p, 0, 1)

    # ================================================================ RC helpers
    @staticmethod
    def is_static_ref(v):
        """A constant string or null: reference counts do not apply to it."""
        return v == "null" or (v.startswith("@.s") and v[3:].isdigit())

    def retain(self, t, v):
        t = resolve(t)
        if not self.needs_drop(t):
            return
        if self.is_managed_ptr(t):
            if not self.is_static_ref(v):
                self.rt("soar_retain", "void", ["ptr"], [v])
            return
        p = self.spill(t, v)
        self.call("void", self.helper_retain(t), [("ptr", p)])

    def release(self, t, v):
        t = resolve(t)
        if not self.needs_drop(t):
            return
        if self.is_managed_ptr(t):
            if not self.is_static_ref(v):
                self.rt("soar_release", "void", ["ptr"], [v])
            return
        p = self.spill(t, v)
        self.call("void", self.helper_drop(t), [("ptr", p)])

    def drop_at(self, t, p):
        """Release the value stored at address p."""
        t = resolve(t)
        if not self.needs_drop(t):
            return
        if self.is_managed_ptr(t):
            v = self.load("ptr", p)
            self.rt("soar_release", "void", ["ptr"], [v])
            return
        self.call("void", self.helper_drop(t), [("ptr", p)])

    def spill(self, t, v):
        lt = self.lt(t)
        p = self.alloca(lt)
        self.emit(f"store {lt} {v}, ptr {p}")
        return p

    # Type-based alias information: list header fields, list elements, object fields and
    # global variables live in different memory, so a store to one never changes another.
    # Telling LLVM lets it keep a list's length and data pointer, an object's fields and a
    # global's value in registers across element writes. Only accesses recognised here
    # are tagged; all others (raw pointers, `ref` parameters, the runtime) stay untagged,
    # and an untagged access may alias anything.
    def tbaa_tag(self, kind):
        tags = getattr(self, "_tbaa", None)
        if tags is None:
            root = self.md('!{!"soarer tbaa"}')
            tags = self._tbaa = {}
            for k, nm in (("hdr", "list header"), ("elem", "list element"),
                          ("obj", "object field"), ("glob", "global variable")):
                ty = self.md(f'!{{!"{nm}", {root}, i64 0}}')
                tags[k] = self.md(f"!{{{ty}, {ty}, i64 0}}")
        return tags[kind]

    def tbaa_kind(self, p):
        kind = self.f.tbaa.get(p)
        if kind is None and p.startswith('@"g.'):
            return "glob"
        return kind

    def load(self, lt, p):
        t = self.tmp()
        kind = self.tbaa_kind(p)
        if kind is None:
            self.emit(f"{t} = load {lt}, ptr {p}")
            return t
        tag = self.tbaa_tag("hdr" if kind == "data" else kind)
        if lt == "i1":
            # a bool in memory is one byte: load it as i8 (as clang does for C's bool), so
            # LLVM's cost model sees byte loads it can vectorise instead of i1 vectors
            b = self.tmp()
            self.emit(f"{b} = load i8, ptr {p}, !tbaa {tag}")
            self.emit(f"{t} = trunc i8 {b} to i1")
            return t
        self.emit(f"{t} = load {lt}, ptr {p}, !tbaa {tag}")
        if kind == "data":
            self.f.data_bases.add(t)
        return t

    def store(self, lt, v, p):
        kind = self.tbaa_kind(p)
        if kind is None:
            self.emit(f"store {lt} {v}, ptr {p}")
        else:
            tag = self.tbaa_tag("hdr" if kind == "data" else kind)
            if lt == "i1":
                if v in ("true", "false"):
                    b = "1" if v == "true" else "0"
                else:
                    b = self.tmp()
                    self.emit(f"{b} = zext i1 {v} to i8")
                self.emit(f"store i8 {b}, ptr {p}, !tbaa {tag}")
                return
            self.emit(f"store {lt} {v}, ptr {p}, !tbaa {tag}")

    def gep(self, lt, p, *idx):
        t = self.tmp()
        ids = ", ".join(f"i32 {i}" if isinstance(i, int) else i for i in idx)
        self.emit(f"{t} = getelementptr inbounds {lt}, ptr {p}, {ids}")
        if lt == "%SoarList" and len(idx) == 2:
            self.f.tbaa[t] = "data" if idx[1] == 5 else "hdr"
        elif (p in self.f.data_bases and len(idx) == 1) or self.f.tbaa.get(p) == "elem":
            self.f.tbaa[t] = "elem"  # an element, or a field inside one
        elif lt.startswith('%"O.') and len(idx) == 2:
            self.f.tbaa[t] = "obj"
        elif self.tbaa_kind(p) in ("obj", "glob"):
            self.f.tbaa[t] = self.tbaa_kind(p)  # a field of a shape stored in one
        return t

    def extract(self, lt, v, i):
        t = self.tmp()
        self.emit(f"{t} = extractvalue {lt} {v}, {i}")
        return t

    def insert(self, lt, agg, elt_lt, v, i):
        t = self.tmp()
        self.emit(f"{t} = insertvalue {lt} {agg}, {elt_lt} {v}, {i}")
        return t

    def add_temp(self, t, v):
        if self.needs_drop(t) and v is not None:
            self.f.temps[-1].append((t, v))

    def flush_temps(self):
        for t, v in reversed(self.f.temps[-1]):
            self.release(t, v)
        self.f.temps[-1] = []

    def release_temps_from(self, depth):
        for lst in reversed(self.f.temps[depth:]):
            for t, v in reversed(lst):
                self.release(t, v)

    @contextmanager
    def temp_level(self):
        self.f.temps.append([])
        try:
            yield
        finally:
            lst = self.f.temps.pop()
            if not self.f.term:
                for t, v in reversed(lst):
                    self.release(t, v)

    def drop_fn_ref(self, t):
        t = resolve(t)
        if not self.needs_drop(t):
            return "null"
        if self.is_managed_ptr(t):
            self.decl("soar_drop_ptr_elem", "void", "ptr")
            return "@soar_drop_ptr_elem"
        return self.helper_drop(t)

    def retain_fn_ref(self, t):
        t = resolve(t)
        if not self.needs_drop(t):
            return "null"
        if self.is_managed_ptr(t):
            self.decl("soar_retain_ptr_elem", "void", "ptr")
            return "@soar_retain_ptr_elem"
        return self.helper_retain(t)

    # ================================================================ helper functions
    @contextmanager
    def new_fn(self, fi=None, ret_lt="void"):
        saved = self.f
        self.f = FnState(fi, ret_lt)
        try:
            yield self.f
        finally:
            self.f = saved

    def finish_helper(self, header):
        f = self.f
        body = [header + " {", "entry:"] + f.allocas + f.lines + ["}"]
        self.out_funcs.append("\n".join(body))

    def helper_drop(self, t):
        t = zonk(t)
        key = ("drop", t.key())
        if key in self.helpers:
            return self.helpers[key]
        name = f"@\"drop.{t}\""
        self.helpers[key] = name
        with self.new_fn():
            self.walk_fields(t, "%p", lambda ft, fp: self.drop_at(ft, fp))
            self.ret("ret void")
            self.finish_helper(f"define {self.drop_linkage()}void {name}(ptr %p)")
        return name

    def helper_retain(self, t):
        t = zonk(t)
        key = ("retain", t.key())
        if key in self.helpers:
            return self.helpers[key]
        name = f"@\"retain.{t}\""
        self.helpers[key] = name
        with self.new_fn():
            def rp(ft, fp):
                ft = resolve(ft)
                if not self.needs_drop(ft):
                    return
                if self.is_managed_ptr(ft):
                    self.rt("soar_retain", "void", ["ptr"], [self.load("ptr", fp)])
                else:
                    self.call("void", self.helper_retain(ft), [("ptr", fp)])
            self.walk_fields(t, "%p", rp)
            self.ret("ret void")
            self.finish_helper(f"define {self.drop_linkage()}void {name}(ptr %p)")
        return name

    def walk_fields(self, t, p, fn):
        """Call fn(field_type, field_ptr) for every directly contained field that needs drop."""
        t = resolve(t)
        lt = self.lt(t)
        if isinstance(t, FuncT):
            fp = self.gep(lt, p, 0, 1)
            fn(STR, fp)  # env pointer is a managed block
            return
        if isinstance(t, ViewT):
            fn(STR, self.gep(lt, p, 0, 2))
            return
        if isinstance(t, NominalT) and t.info.kind == "trait":
            fn(STR, self.gep(lt, p, 0, 0))
            return
        if isinstance(t, TupleT):
            for i, e in enumerate(t.elems):
                if self.needs_drop(e):
                    fn(e, self.gep(lt, p, 0, i))
            return
        if isinstance(t, NominalT) and t.info.kind == "shape":
            self.checker.ensure_fields(t)
            for i, f in enumerate(t.fields):
                if self.needs_drop(f[1]):
                    fn(f[1], self.gep(lt, p, 0, i))
            return
        if isinstance(t, OptT):
            flag = self.opt_has_at(t, p)
            yes, no = self.label("some"), self.label("none")
            self.cbr(flag, yes, no)
            self.block(yes)
            fn(t.inner, self.opt_value_at(t, p))
            self.br(no)
            self.block(no)
            return
        if isinstance(t, ArrayT):
            if not self.needs_drop(t.elem):
                return
            idx = self.alloca("i64", zero=True)
            head, body, done = self.label("ah"), self.label("ab"), self.label("ad")
            self.br(head)
            self.block(head)
            i = self.load("i64", idx)
            c = self.tmp()
            self.emit(f"{c} = icmp ult i64 {i}, {t.n}")
            self.cbr(c, body, done)
            self.block(body)
            ep = self.gep(lt, p, 0, f"i64 {i}")
            fn(t.elem, ep)
            n2 = self.tmp()
            self.emit(f"{n2} = add i64 {i}, 1")
            self.store("i64", n2, idx)
            self.br(head)
            self.block(done)
            return
        if isinstance(t, NominalT) and t.info.kind == "enum" or isinstance(t, UnionT):
            variants = t.info.variant_fields if isinstance(t, NominalT) else [[("v", o)] for o in t.options]
            tag = self.load("i32", self.gep(lt, p, 0, 0))
            done = self.label("ed")
            cases = []
            for i, fields in enumerate(variants):
                if fields and any(self.needs_drop(ft) for _, ft in fields):
                    cases.append((i, fields, self.label("ev")))
            if not cases:
                return
            sw = " ".join(f"i32 {i}, label %{l}" for i, _, l in cases)
            self.emit(f"switch i32 {tag}, label %{done} [ {sw} ]")
            self.f.term = True
            for i, fields, l in cases:
                self.block(l)
                pl = self.gep(lt, p, 0, 1)
                vs = self.layout.variant_struct(fields)
                for j, (_, ft) in enumerate(fields):
                    if self.needs_drop(ft):
                        fn(ft, self.gep(vs, pl, 0, j))
                self.br(done)
            self.block(done)
            return

    # ================================================================ names
    def fn_name(self, fi: FnInst):
        n = self.fn_names.get(fi.id)
        if n is None:
            if fi.foreign:
                n = "@" + fi.cname
            elif fi.exported:
                n = "@" + (self.export_name(fi))
            else:
                n = "@" + qname(f"{fi.name}#{fi.id}")
            self.fn_names[fi.id] = n
        return n

    def export_name(self, fi):
        for a in fi.decl.attrs:
            if a.name == "export" and a.args and isinstance(a.args[0], A.StrLit):
                return a.args[0].value
        return fi.decl.name

    def global_name(self, v: Var):
        n = self.global_names.get(v.id)
        if n is None:
            n = "@" + qname(f"g.{v.module.name}.{v.name}#{v.id}")
            self.global_names[v.id] = n
            self.global_vars[v.id] = v
            lt = self.lt(v.ty)
            dbg = ""
            if self.opts.get("dwarf") and v.span is not None:
                ty = self.di_type(v.ty)
                if ty is not None:
                    cu = self.di_unit(v.span.file.path)
                    fl = self.di_file(v.span.file.path)
                    gv = self.md(f'distinct !DIGlobalVariable(name: "{v.name}", scope: {cu}, file: {fl}, '
                                 f'line: {v.span.line}, type: {ty}, isLocal: true, isDefinition: true)')
                    ge = self.md(f"!DIGlobalVariableExpression(var: {gv}, expr: !DIExpression())")
                    self.di_globals.append(ge)
                    dbg = f", !dbg {ge}"
            self.globals.append(f"{n} = internal global {lt} {self.zero(v.ty)}{dbg}")
        return n

    def fn_sig(self, fi: FnInst):
        ps = []
        if fi.owner is not None and not fi.static and fi.me_var is not None or \
                (fi.owner is not None and not fi.static and not fi.is_lambda and fi.decl is not None and fi.decl.body is not None):
            ps.append(("ptr", "%me"))
        if fi.is_lambda:
            ps.append(("ptr", "%env"))
        for i, p in enumerate(fi.params):
            lt = "ptr" if p.is_ref else self.lt(p.ty)
            ps.append((lt, f"%p{i}"))
        return self.lt(fi.ret) if resolve(fi.ret) not in (NEVER,) else "void", ps

    def has_me(self, fi):
        return fi.owner is not None and not fi.static and not fi.is_lambda

    # ================================================================ program
    def generate(self) -> str:
        ch = self.checker
        self.decl_tls()
        if not self.opts.get("freestanding") and not self.opts.get("debug"):
            self.localize_top_level()  # release only: debug builds keep them visible as globals
        # error helpers used by the runtime (there is no runtime in freestanding builds)
        if not self.opts.get("freestanding"):
            self.gen_error_glue()
        i = 0
        while i < len(ch.all_fns):
            fi = ch.all_fns[i]
            i += 1
            if fi.id in self.emitted:
                continue
            if fi.foreign or fi.kind == "new" or fi.body is None:
                continue
            if fi.decl is not None and fi.decl.body is None:
                continue
            self.emitted.add(fi.id)
            self.gen_function(fi)
        if self.opts.get("freestanding"):
            self.check_freestanding_top()
        else:
            self.gen_main()
        # vtables may request more instances; loop until stable
        while i < len(ch.all_fns):
            fi = ch.all_fns[i]
            i += 1
            if fi.id in self.emitted or fi.foreign or fi.kind == "new" or fi.body is None:
                continue
            if fi.decl is not None and fi.decl.body is None:
                continue
            self.emitted.add(fi.id)
            self.gen_function(fi)
        self.gen_vtables()
        self.gen_itables()
        if self.opts.get("freestanding"):
            self.gen_freestanding_panics()
        else:
            self.gen_globals_drop()
        ch.compute_may_fail()
        target = self.opts.get("triple")
        head = ["; Soarer generated module", f'source_filename = "{self.opts.get("source", "main.soar")}"']
        if target:
            head.append(f'target triple = "{target}"')
        parts = head + self.layout.defs + [""] + self.globals + [""] + list(self.decls.values()) + [""] + \
            self.out_funcs + [self.fn_attributes()]
        if self.di_cu is not None:
            self.di_finish_unit()
            v1 = self.md('!{i32 7, !"Dwarf Version", i32 4}')
            v2 = self.md('!{i32 2, !"Debug Info Version", i32 3}')
            if self.opts.get("codeview"):  # debug info for Windows debuggers (CodeView, in the PDB)
                v3 = self.md('!{i32 2, !"CodeView", i32 1}')
                parts += [f"!llvm.dbg.cu = !{{{self.di_cu}}}", f"!llvm.module.flags = !{{{v1}, {v2}, {v3}}}"]
            else:
                parts += [f"!llvm.dbg.cu = !{{{self.di_cu}}}", f"!llvm.module.flags = !{{{v1}, {v2}}}"]
        parts += self.mds
        return "\n".join(parts) + "\n"

    def drop_linkage(self):
        # Debug builds give drop functions external linkage, so `-rdynamic` exports them and
        # the leak report can name each object's type with dladdr(), which on Linux only sees
        # exported symbols. Release builds keep them internal (inlinable, smaller).
        return "" if self.opts.get("debug") and not self.opts.get("freestanding") else "internal "

    def fn_attributes(self):
        # Hosted code gets unwind tables, like C on Linux: glibc's backtrace() walks .eh_frame
        # (not frame pointers), so without them panic traces stop at the first Soarer frame.
        # Freestanding objects stay table-free to keep them small.
        uw = "" if self.opts.get("freestanding") else " uwtable"
        return f'attributes #0 = {{ nounwind{uw} "frame-pointer"="all" }}'

    def decl_tls(self):
        self.globals.append("@soar_err = external thread_local global ptr")

    def gen_error_glue(self):
        ch = self.checker
        et = ch.error_type
        if et is None:
            return
        ch.ensure_fields(et)
        # ptr soar_make_error(ptr msg)
        with self.new_fn(None, "ptr"):
            obj = self.new_object(et, {0: "%msg_retained"}, pre=lambda: self.rt("soar_retain", "void", ["ptr"], ["%msg"]))
            self.ret(f"ret ptr {obj}")
            body = self.f.lines
            self.f.lines = [l.replace("%msg_retained", "%msg") for l in body]
            self.finish_helper("define ptr @soar_make_error(ptr %msg)")
        with self.new_fn(None, "ptr"):
            st = self.layout.object_struct(et)
            idx = et.field_index("message")
            p = self.gep(st, "%e", 0, self.layout.field_base(et) + idx)
            v = self.load("ptr", p)
            self.ret(f"ret ptr {v}")
            self.finish_helper("define ptr @soar_error_text(ptr %e)")

    def localize_top_level(self):
        """A top-level variable of the program file that only the top-level code uses is
        stored as a local of the main function instead of a global. LLVM can then keep it in
        a register: a global's stores must stay in memory (another thread could read it),
        which blocks vectorisation of top-level loops that update it."""
        ch = self.checker
        main = ch.main_fn
        if main is None:
            return
        for v in ch.globals:
            m = v.module
            if m is None or not getattr(m, "is_main", False) or v.outside_use or v.addressed \
                    or v.const_value is not None or v.captured:
                continue
            v.kind = "local"
            v.fn = main
            main.locals.append(v)

    def gen_globals_drop(self):
        """@soar.globals.drop releases every top-level variable. The runtime calls it only
        under SOARER_LEAKCHECK, just before the leak report, so values held by top-level
        variables are not reported as leaks (normal exits skip this work)."""
        with self.new_fn(None, "void"):
            for vid in reversed(list(self.global_names)):
                v = self.global_vars.get(vid)
                if v is None or not self.needs_drop(v.ty):
                    continue
                n = self.global_names[vid]
                lt = self.lt(v.ty)
                old = self.load(lt, n)
                self.store(lt, self.zero(v.ty), n)
                self.release(v.ty, old)
            self.ret("ret void")
            self.finish_helper("define void @soar.globals.drop()")

    def gen_main(self):
        ch = self.checker
        with self.new_fn(ch.main_fn, "i32"):
            f = self.f
            f.fi = ch.main_fn
            self.rt("soar_init", "void", ["i32", "ptr"], ["%argc", "%argv"])
            self.rt("soar_set_globals_drop", "void", ["ptr"], ["@soar.globals.drop"])
            for ifn in ch.init_fns:
                self.call("void", self.init_name(ifn), [])
                self.err_check(force=True)
            self.call("void", self.init_name(ch.main_fn), [])
            self.err_check(force=True)
            self.ret("ret i32 0")
            self.finish_helper("define i32 @main(i32 %argc, ptr %argv)")

    def gen_freestanding_panics(self):
        """Freestanding builds carry their own panic entry points: each reports through
        `soar_on_panic(message, location)`, a weak symbol the host can replace (the default
        executes a trap instruction)."""
        sigs = {
            "soar_panic": (["ptr %m", "ptr %l"], None),
            "soar_panic_index": (["i64 %i", "i64 %n", "ptr %l"], "index out of bounds"),
            "soar_panic_div": (["ptr %l"], "division by zero"),
            "soar_panic_overflow": (["ptr %l"], "integer overflow"),
            "soar_panic_unwrap": (["ptr %l"], "value is empty"),
            "soar_panic_key": (["ptr %l"], "missing key"),
            "soar_panic_assert": (["ptr %a", "ptr %l"], "assertion failed"),
        }
        self.out_funcs.append("declare void @llvm.trap() cold noreturn nounwind\n"
                              "define weak void @soar_on_panic(ptr %m, ptr %l) noreturn nounwind {\n"
                              "entry:\n  call void @llvm.trap()\n  unreachable\n}")
        for name, (params, msg) in sigs.items():
            self.decls.pop(name, None)
            m = "%m" if msg is None else self.cstr(msg)
            self.out_funcs.append(f"define void @{name}({', '.join(params)}) noreturn nounwind {{\n"
                                  f"entry:\n  call void @soar_on_panic(ptr {m}, ptr %l)\n  unreachable\n}}")

    def check_freestanding_top(self):
        """Freestanding programs have no `main`: top-level code would never run."""
        ch = self.checker
        for st in ch.main_fn.body or []:
            if type(st).__name__ in ("FuncDecl", "TypeDecl", "EnumDecl", "AliasDecl", "Use", "ForeignBlock",
                                     "Fixed", "Pass"):
                continue
            if getattr(st, "is_fixed", False) or getattr(st, "fixed", False):
                continue
            ch.error("freestanding programs have no main program, so top-level statements never run",
                     st.span, help="move this into a task marked `@export` and call it from your host code")
            return
        if not any(fi.exported for fi in ch.all_fns):
            ch.error("a freestanding program needs at least one `@export` task as an entry point", None,
                     help='write `@export task kernel_main()` (or `@export("c_name") task ...`)')

    def init_name(self, fi):
        return "@" + qname(f"top.{fi.module.name}")

    # ================================================================ functions
    def gen_function(self, fi: FnInst, gen_body=False):
        if fi.is_generator and not gen_body:
            self.gen_generator(fi)
            return
        is_top = fi.kind in ("main", "init")
        if is_top:
            name = self.init_name(fi)
            ret_lt, ps = "void", []
        else:
            name = self.fn_name(fi)
            ret_lt, ps = self.fn_sig(fi)
        if gen_body:
            name, ret_lt, ps = self.gen_part(fi, "gen"), "ptr", [("ptr", "%gen")] + ps
        with self.new_fn(fi, ret_lt):
            f = self.f
            f.gen = "%gen" if gen_body else None
            f.dbg_sp = self.di_subprogram(fi, name)
            if f.dbg_sp is not None:
                sp_span = fi.decl.span if fi.decl is not None and fi.decl.span is not None else \
                    (fi.body[0].span if fi.body else None)
                self.di_loc(sp_span)
            f.scopes.append(Scope())
            # parameters
            if self.has_me(fi):
                me = fi.me_var
                if me is not None:
                    if gen_body and (is_shape(fi.owner) or is_enum(fi.owner)):
                        # the generator outlives the call: keep its own copy of the value
                        # (emitted before the first suspend: the caller's value may change or go away)
                        olt = self.lt(fi.owner)
                        f.gen_me_copy = self.alloca(olt)
                        saved_lines, f.lines = f.lines, []
                        mv = self.load(olt, "%me")
                        self.store(olt, mv, f.gen_me_copy)
                        self.retain(fi.owner, mv)
                        f.gen_pre, f.lines = f.lines, saved_lines
                        f.slots[me.id] = ("ref", self.spill_ptr(f.gen_me_copy))
                    elif is_shape(fi.owner) or is_enum(fi.owner):
                        f.slots[me.id] = ("ref", self.spill_ptr("%me"))
                    else:
                        f.slots[me.id] = ("direct", self.spill_ptr("%me"))
                    if f.dbg_sp is not None:
                        kind_, slot_ = f.slots[me.id]
                        self.di_declare(slot_, me, arg=1, deref=kind_ == "ref")
                    if me.captured:
                        self.box_param(me, "%me" if not (is_shape(fi.owner) or is_enum(fi.owner)) else None)
            if fi.is_lambda:
                f.env = "%env"
                for k, v in enumerate(fi.captures):
                    f.slots[v.id] = ("env", k)
            arg0 = 1 if self.has_me(fi) else 0
            for i, p in enumerate(fi.params):
                if p.is_ref:
                    f.slots[p.id] = ("ref", self.spill_ptr(f"%p{i}"))
                    self.di_declare(f.slots[p.id][1], p, arg=arg0 + i + 1, deref=True)
                else:
                    lt = self.lt(p.ty)
                    a = self.alloca(lt)
                    self.store(lt, f"%p{i}", a)
                    f.slots[p.id] = ("direct", a)
                    self.di_declare(a, p, arg=arg0 + i + 1)
                    if p.captured:
                        self.box_param(p)
            # locals
            for v in fi.locals:
                if v.id in f.slots:
                    continue
                if v.captured:
                    f.slots[v.id] = ("box", self.alloca("ptr", zero=True))
                else:
                    lt = self.lt(v.ty)
                    f.slots[v.id] = ("direct", self.alloca(lt, zero=self.needs_drop(v.ty)))
                    self.di_declare(f.slots[v.id][1], v)
            self.gen_stmts(fi.body)
            if not f.term:
                self.cleanup_scopes(0)
                if ret_lt == "void" or gen_body:
                    self.ret("ret void")
                else:
                    self.ret(f"ret {ret_lt} {self.zero(fi.ret)}")
            if gen_body:
                pro = self.gen_coro_frame(fi)
            link = "" if (self.debug or fi.exported) else "internal "
            if is_top:
                link = "internal " if not self.debug else ""
            if fi.exported:
                # called from C: bools and small integers arrive extended (C ABI)
                ups = [p for p in fi.params]
                off = len(ps) - len(ups)
                exts = [""] * off + ["" if p.is_ref else self.c_ext(p.ty) for p in ups]
                params = ", ".join(f"{t} {x} {n}" if x else f"{t} {n}" for (t, n), x in zip(ps, exts))
                rx = self.c_ext(fi.ret) if ret_lt != "void" else ""
                if rx:
                    link += rx + " "
            else:
                params = ", ".join(f"{t} {n}" for t, n in ps)
            inl = ""
            if fi.inline is True:
                inl = " alwaysinline"
            elif fi.inline is False or (self.debug and not fi.is_lambda):
                # debug builds keep every task as its own frame so stack traces are complete
                inl = " noinline"
            header = f"define {link}{ret_lt} {name}({params}) #0{inl}"
            if gen_body:
                header = f"define internal ptr {name}({params}) presplitcoroutine #0{inl}"
            if f.dbg_sp is not None:
                header += f" !dbg {f.dbg_sp}"
            if gen_body:
                body = [header + " {", "entry:"] + f.allocas + pro + f.lines + f.coro_tail + ["}"]
            else:
                body = [header + " {", "entry:"] + f.allocas + f.lines + ["}"]
            self.out_funcs.append("\n".join(body))

    # ---------------------------------------------------------------- generators
    def gen_part(self, fi, part):
        raw = self.fn_name(fi)[1:].strip('"')
        return f'@"{raw}.{part}"'

    # A generator compiles to an LLVM switch-resumed coroutine (the body, `NAME.gen`)
    # plus a constructor with the task's own name. The handle is a reference-counted
    # object laid out as { header (16 bytes), i32 state, ptr frame, item }; the body
    # writes each yielded value into the item and suspends. Resuming is one indirect
    # call; there is no thread, stack switch or lock.
    #   state: 0 paused  1 running  2 value ready  3 finished
    GEN_STATE, GEN_FRAME, GEN_ITEM = 16, 24, 32

    def gen_generator(self, fi: FnInst):
        if any(p.is_ref for p in fi.params):
            self.checker.error("a generator cannot take `ref` parameters (it may outlive the caller's variables)",
                               fi.decl.name_span if fi.decl else None,
                               help="pass the value itself, or an object that holds it")
            return
        self.gen_function(fi, gen_body=True)
        name = self.fn_name(fi)
        _, ps = self.fn_sig(fi)
        elem = zonk(resolve(fi.ret).inner)
        link = "" if (self.debug or fi.exported) else "internal "
        with self.new_fn():
            esize = self.sizeof(self.lt(elem)) if elem is not VOID else "0"
            size = self.tmp()
            self.emit(f"{size} = add i64 {esize}, {self.GEN_ITEM}")
            h = self.rt("soar_alloc", "ptr", ["i64", "ptr"], [size, self.gen_drop_fn()])
            # the body owns a reference to everything it was given
            if self.has_me(fi) and is_object(fi.owner):
                self.rt("soar_retain", "void", ["ptr"], ["%me"])
            if fi.is_lambda:
                self.rt("soar_retain", "void", ["ptr"], ["%env"])
            for i, p in enumerate(fi.params):
                self.retain(p.ty, f"%p{i}")
            self.call("ptr", self.gen_part(fi, "gen"), [("ptr", h)] + list(ps))
            self.ret(f"ret ptr {h}")
            params = ", ".join(f"{t} {n}" for t, n in ps)
            self.finish_helper(f"define {link}ptr {name}({params}) #0")

    def gen_coro_drops(self, fi):
        """Release what the generator body owns (its arguments)."""
        f = self.f
        saved, f.gen = f.gen, None
        if self.has_me(fi):
            if getattr(f, "gen_me_copy", None):
                self.drop_at(fi.owner, f.gen_me_copy)
            elif is_object(fi.owner):
                self.rt("soar_release", "void", ["ptr"], ["%me"])
        if fi.is_lambda:
            self.rt("soar_release", "void", ["ptr"], ["%env"])
        for i, p in enumerate(fi.params):
            self.release(p.ty, f"%p{i}")
        f.gen = saved

    def gen_coro_frame(self, fi):
        """Emit the coroutine prologue (returned as lines for the entry block) and the
        final/cleanup blocks (kept in f.coro_tail)."""
        f = self.f
        body_lines = f.lines
        f.lines = []
        f.term = False
        saved_loc, f.dbg_loc = f.dbg_loc, None  # (labels and intrinsics here carry no location)
        self.decl_coro()
        e = self.emit
        e("%g.id = call token @llvm.coro.id(i32 16, ptr null, ptr null, ptr null)")
        e("%g.need = call i1 @llvm.coro.alloc(token %g.id)")
        e("br i1 %g.need, label %g.dyn, label %g.begin")
        e("g.dyn:")
        e("%g.size = call i64 @llvm.coro.size.i64()")
        e("%g.m = call ptr @malloc(i64 %g.size)")
        e("br label %g.begin")
        e("g.begin:")
        e("%g.mem = phi ptr [ null, %entry ], [ %g.m, %g.dyn ]")
        e("%g.hdl = call ptr @llvm.coro.begin(token %g.id, ptr %g.mem)")
        e(f"%g.fp = getelementptr i8, ptr %gen, i64 {self.GEN_FRAME}")
        e("store ptr %g.hdl, ptr %g.fp")
        f.lines += f.gen_pre
        e("%g.s0 = call i8 @llvm.coro.suspend(token none, i1 false)")
        e("switch i8 %g.s0, label %g.ret [ i8 0, label %g.start i8 1, label %g.drop ]")
        e("g.start:")
        pro = f.lines
        f.lines = []
        # normal end (and errors not caught inside the body): release the arguments,
        # mark the generator finished, suspend for the last time
        self.block("g.final")
        self.gen_coro_drops(fi)
        e(f"%g.sp3 = getelementptr i8, ptr %gen, i64 {self.GEN_STATE}")
        e("store i32 3, ptr %g.sp3")
        e("%g.s9 = call i8 @llvm.coro.suspend(token none, i1 true)")
        e("switch i8 %g.s9, label %g.ret [ i8 0, label %g.never i8 1, label %g.free ]")
        e("g.never:")
        e("unreachable")
        # destroyed while paused (the consumer stopped early, or never started)
        self.block("g.drop")
        self.gen_coro_drops(fi)
        e("br label %g.free")
        e("g.free:")
        e("%g.f = call ptr @llvm.coro.free(token %g.id, ptr %g.hdl)")
        e("%g.nf = icmp ne ptr %g.f, null")
        e("br i1 %g.nf, label %g.dofree, label %g.ret")
        e("g.dofree:")
        e("call void @free(ptr %g.f)")
        e("br label %g.ret")
        e("g.ret:")
        e("%g.end = call i1 @llvm.coro.end(ptr %g.hdl, i1 false, token none)")
        e("ret ptr %g.hdl")
        f.coro_tail = f.lines
        f.lines = body_lines
        f.term = True
        f.dbg_loc = saved_loc
        return pro

    def gen_drop_fn(self):
        """Drop function for generator handles: destroy the coroutine frame, which
        unwinds a paused body (running its cleanups) and frees the frame."""
        if not getattr(self, "_gen_drop", None):
            self.decl_coro()
            self._gen_drop = "@soar.gen.drop"
            self.out_funcs.append(
                f"define {self.drop_linkage()}void @soar.gen.drop(ptr %h) {{\n"
                "entry:\n"
                f"  %fp = getelementptr i8, ptr %h, i64 {self.GEN_FRAME}\n"
                "  %f = load ptr, ptr %fp\n"
                "  %has = icmp ne ptr %f, null\n"
                "  br i1 %has, label %d, label %x\n"
                "d:\n"
                "  call void @llvm.coro.destroy(ptr %f)\n"
                "  br label %x\n"
                "x:\n"
                "  ret void\n"
                "}")
        return self._gen_drop

    def decl_coro(self):
        if getattr(self, "_coro_declared", False):
            return
        self._coro_declared = True
        for d in ("declare token @llvm.coro.id(i32, ptr, ptr, ptr)", "declare i1 @llvm.coro.alloc(token)",
                  "declare i64 @llvm.coro.size.i64()", "declare ptr @llvm.coro.begin(token, ptr)",
                  "declare i8 @llvm.coro.suspend(token, i1)", "declare ptr @llvm.coro.free(token, ptr)",
                  "declare i1 @llvm.coro.end(ptr, i1, token)", "declare ptr @malloc(i64)",
                  "declare void @llvm.coro.resume(ptr)", "declare void @llvm.coro.destroy(ptr)",
                  "declare void @free(ptr)"):
            self.decls[d.split("@")[1].split("(")[0]] = d

    def spill_ptr(self, v):
        a = self.alloca("ptr")
        self.store("ptr", v, a)
        return a

    def box_type(self, t):
        return "{ i64, ptr, " + self.lt(t) + " }"

    def new_box(self, t, val, owned=True):
        bt = self.box_type(t)
        size = self.sizeof(bt)
        drop = self.box_drop_fn(t)
        b = self.rt("soar_alloc", "ptr", ["i64", "ptr"], [size, drop])
        if not owned:
            self.retain(t, val)
        vp = self.gep(bt, b, 0, 2)
        self.store(self.lt(t), val, vp)
        return b

    def box_drop_fn(self, t):
        t = zonk(t)
        if not self.needs_drop(t):
            return "null"
        key = ("boxdrop", t.key())
        if key in self.helpers:
            return self.helpers[key]
        name = f"@\"boxdrop.{t}\""
        self.helpers[key] = name
        with self.new_fn():
            vp = self.gep(self.box_type(t), "%p", 0, 2)
            self.drop_at(t, vp)
            self.ret("ret void")
            self.finish_helper(f"define {self.drop_linkage()}void {name}(ptr %p)")
        return name

    def box_param(self, v, raw=None):
        """Move a captured parameter into a heap box (params are borrowed, so retain)."""
        f = self.f
        mode, slot = f.slots[v.id]
        val = self.load("ptr" if mode == "ref" else self.lt(v.ty), slot) if raw is None else raw
        if mode == "ref":
            val = self.load(self.lt(v.ty), val)
        b = self.new_box(v.ty, val, owned=False)
        bs = self.alloca("ptr")
        self.store("ptr", b, bs)
        f.slots[v.id] = ("box", bs)
        f.scopes[0].items.append(("var", v))

    # ================================================================ variables
    def var_addr(self, v: Var):
        if v.kind == "narrow":
            raise CodegenError("internal: address of narrowed variable")
        if v.kind == "global":
            return self.global_name(v)
        slot = self.f.slots.get(v.id)
        if slot is None:
            raise CodegenError(f"internal: no storage for variable `{v.name}` in {self.f.fi}")
        mode, p = slot
        if mode == "direct":
            return p
        if mode == "ref":
            return self.load("ptr", p)
        if mode == "box":
            b = self.load("ptr", p)
            return self.gep(self.box_type(v.ty), b, 0, 2)
        if mode == "env":
            k = p
            env_t = self.env_type(len(self.f.fi.captures))
            bp = self.gep(env_t, self.f.env, 0, 2 + k)
            b = self.load("ptr", bp)
            return self.gep(self.box_type(v.ty), b, 0, 2)
        raise CodegenError("internal: bad slot")

    def env_type(self, n):
        return "{ i64, ptr" + ", ptr" * n + " }"

    def load_var(self, v: Var):
        """Borrowed read of a variable."""
        if v.kind == "narrow":
            base = self.load_var(v.base)
            if v.root().kind == "global" and isinstance(resolve(v.base.ty), OptT):
                # a global may be changed by a call between the check and this use: re-check it
                flag = self.opt_has(v.base.ty, base)
                bad, ok = self.label("ng"), self.label("ngok")
                self.cbr(flag, ok, bad)
                self.block(bad)
                self.rt("soar_panic_unwrap", "void", ["ptr"], [self.loc(v.span)])
                self.emit("unreachable")
                self.f.term = True
                self.block(ok)
            return self.narrow_value(base, v.base.ty, v.ty, v.narrow)
        return self.load(self.lt(v.ty), self.var_addr(v))

    def narrow_value(self, base, from_t, to_t, kind):
        ft = resolve(from_t)
        if isinstance(ft, OptT):
            inner = self.opt_value(ft, base)
            it = resolve(ft.inner)
            if resolve(to_t) == it:
                return inner
            return self.narrow_value(inner, it, to_t, kind)
        if isinstance(ft, NominalT) and ft.info.kind == "trait":
            return self.extract(self.lt(ft), base, 0)
        if isinstance(ft, UnionT):
            p = self.spill(ft, base)
            pl = self.gep(self.lt(ft), p, 0, 1)
            return self.load(self.lt(to_t), pl)
        return base

    def declare_var(self, v: Var, val):
        """Initialise a freshly declared variable with an owned value."""
        f = self.f
        if v.kind == "global":
            g = self.global_name(v)
            lt = self.lt(v.ty)
            if self.needs_drop(v.ty):
                old = self.load(lt, g)
                self.store(lt, val, g)
                self.release(v.ty, old)
            else:
                self.store(lt, val, g)
            return
        mode, slot = f.slots[v.id]
        if mode == "box":
            b = self.new_box(v.ty, val, owned=True)
            self.store("ptr", b, slot)
        else:
            self.store(self.lt(v.ty), val, slot)
        if mode == "box" or self.needs_drop(v.ty):
            f.scopes[-1].items.append(("var", v))

    def assign_var(self, v: Var, val):
        """Store an owned value into an existing variable, releasing the old one."""
        if v.kind == "narrow":
            root = v.root()
            val = self.rewrap(val, v.ty, root.ty)
            v = root
        p = self.var_addr(v)
        lt = self.lt(v.ty)
        if self.needs_drop(v.ty):
            old = self.load(lt, p)
            self.store(lt, val, p)
            self.release(v.ty, old)
        else:
            self.store(lt, val, p)

    def rewrap(self, val, inner_t, outer_t):
        ot = resolve(outer_t)
        if isinstance(ot, OptT):
            if resolve(ot.inner) != resolve(inner_t):
                val = self.rewrap(val, inner_t, ot.inner)
            return self.opt_some(ot, val)
        if isinstance(ot, NominalT) and ot.info.kind == "trait":
            return self.to_trait(val, resolve(inner_t), ot)
        if isinstance(ot, UnionT) and resolve(inner_t) != ot:
            return self.apply_conversion("union", val, inner_t, ot)
        return val

    # ================================================================ scopes & cleanup
    def push_scope(self):
        self.f.scopes.append(Scope())

    def pop_scope(self):
        sc = self.f.scopes.pop()
        if not self.f.term:
            self.cleanup_scope(sc)

    def cleanup_scope(self, sc, preserve_error=False):
        has_defer = any(k == "defer" for k, _ in sc.items)
        saved = None
        if has_defer and preserve_error:
            saved = self.rt("soar_take_error", "ptr", [], [])
        for kind, x in reversed(sc.items):
            if self.f.term:
                break
            if kind == "var":
                v = x
                mode, slot = self.f.slots[v.id]
                if mode == "box":
                    b = self.load("ptr", slot)
                    self.rt("soar_release", "void", ["ptr"], [b])
                    self.store("ptr", "null", slot)
                else:
                    self.drop_at(v.ty, slot)
                    if self.needs_drop(v.ty):
                        self.store(self.lt(v.ty), "zeroinitializer" if self.lt(v.ty) not in ("ptr",) else "null", slot)
            else:
                self.gen_defer_body(x)
        if saved is not None and not self.f.term:
            self.rt("soar_set_error_obj", "void", ["ptr"], [saved])

    def gen_defer_body(self, stmt):
        f = self.f
        f.no_err_checks += 1
        f.temps.append([])
        saved_scopes = f.scopes
        saved_loops = f.loops
        f.scopes = saved_scopes + [Scope()]
        try:
            if isinstance(stmt, A.Block):
                self.gen_stmts(stmt.body)
            else:
                self.gen_stmt(stmt)
            sc = f.scopes.pop()
            if not f.term:
                self.cleanup_scope(sc)
        finally:
            lst = f.temps.pop()
            for t, v in reversed(lst):
                if not f.term:
                    self.release(t, v)
            f.scopes = saved_scopes
            f.loops = saved_loops
            f.no_err_checks -= 1
        if not f.term:
            self.rt("soar_discard_error", "void", [], [])

    def cleanup_scopes(self, down_to, preserve_error=False):
        """Run cleanups for scopes[down_to:] without popping them (used on jumps)."""
        for sc in reversed(self.f.scopes[down_to:]):
            self.cleanup_scope(sc, preserve_error)

    # ================================================================ errors
    def err_check(self, force=False, drop=None):
        """Branch to the error path when the last call failed. `drop` = (type, value): a
        result the failed call still returned (runtime functions return a placeholder),
        released on the error path."""
        f = self.f
        if f.no_err_checks and not force:
            return
        e = self.load("ptr", "@soar_err")
        c = self.tmp()
        self.emit(f"{c} = icmp ne ptr {e}, null")
        bad, ok = self.label("err"), self.label("ok")
        self.emit(f"br i1 {c}, label %{bad}, label %{ok}, !prof !{self.weights()}")
        f.term = True
        self.block(bad)
        if drop is not None and drop[1] is not None:
            self.release(drop[0], drop[1])
        self.error_exit()
        self.block(ok)

    def weights(self):
        if not hasattr(self, "_w"):
            self._w = self.md('!{!"branch_weights", i32 1, i32 2000}')[1:]
        return self._w

    def error_exit(self):
        f = self.f
        if f.attempts:
            depth, tdepth, lbl = f.attempts[-1]
            self.release_temps_from(tdepth)
            self.cleanup_scopes(depth, preserve_error=True)
            self.br(lbl)
            return
        self.release_temps_from(0)
        self.cleanup_scopes(0, preserve_error=True)
        if f.fi is not None and f.fi.kind in ("main", "init") or f.fi is None:
            if f.ret_lt == "i32":
                e = self.load("ptr", "@soar_err")
                self.rt("soar_uncaught", "void", ["ptr"], [e])
                self.emit("unreachable")
                f.term = True
                return
            self.ret("ret void")
            return
        if f.ret_lt == "void":
            self.ret("ret void")
        else:
            self.ret(f"ret {f.ret_lt} {self.zero(f.fi.ret)}")

    def may_fail(self, fi):
        return fi.may_fail or fi.fails_directly or fi.calls_unknown or \
            (fi.foreign and any(a.name == "fails" for a in fi.decl.attrs))

    # ================================================================ statements
    def gen_stmts(self, stmts):
        for s in stmts:
            if self.f.term:
                break
            self.gen_stmt(s)

    def gen_stmt(self, s):
        if self.f.dbg_sp is not None:
            self.di_loc(s.span)
        m = getattr(self, "s_" + type(s).__name__, None)
        if m is None:
            raise CodegenError(f"internal: no codegen for {type(s).__name__}")
        m(s)
        if not self.f.term:
            self.flush_temps()

    def gen_block(self, stmts):
        self.push_scope()
        with self.temp_level():
            self.gen_stmts(stmts)
        self.pop_scope()

    def s_ExprStmt(self, s):
        v = self.gen_expr(s.expr)
        t = self.ty(s.expr)
        if v is not None and t not in (VOID, NEVER):
            self.release(t, v)
        if t is NEVER and not self.f.term:
            self.emit("unreachable")
            self.f.term = True

    def s_Show(self, s):
        if len(s.args) == 1 and isinstance(s.args[0], A.StrLit):
            v = s.args[0].value
            n = len(v.encode("utf-8"))
            self.rt("soar_print_cstr", "void", ["ptr", "i64"], [self.cstr(v), str(n)])
            return
        parts = []
        for i, a in enumerate(s.args):
            if i:
                parts.append(" ")
            parts.append(a)
        sb = self.build_string(parts)
        self.rt("soar_sb_println", "void", ["ptr"], [sb])

    def build_string(self, parts):
        """Evaluate every part first (any of them may fail), then format into a builder."""
        vals = []
        for p in parts:
            if isinstance(p, str):
                vals.append(p)
            elif isinstance(p, A.StrLit):
                vals.append(p.value)
            else:
                vals.append((self.ty(p), self.gen_borrow(p)))
        sb = self.alloca("{ ptr, i64, i64, [104 x i8] }")  # SoarSB with its inline buffer
        self.rt("soar_sb_init", "void", ["ptr"], [sb])
        for v in vals:
            if isinstance(v, str):
                self.sbc(sb, v)
            else:
                self.append_value(sb, v[0], v[1])
        return sb

    def append_expr(self, sb, e, quoted=False):
        if isinstance(e, A.StrLit) and not quoted:
            n = len(e.value.encode("utf-8"))
            if n:
                self.rt("soar_sb_cstr", "void", ["ptr", "ptr", "i64"], [sb, self.cstr(e.value), str(n)])
            return
        v = self.gen_borrow(e)
        self.append_value(sb, self.ty(e), v, quoted)

    def s_Ask(self, s):
        prompt = "null"
        if s.prompt is not None:
            pt = self.ty(s.prompt)
            if pt is STR:
                prompt = self.gen_borrow(s.prompt)
            else:
                prompt = self.to_str(s.prompt)
                self.add_temp(STR, prompt)
        tt = self.ty(s.target)
        if s.kind == "str":
            v = self.rt("soar_read_line", "ptr", ["ptr"], [prompt])
        elif s.kind == "int":
            v = self.rt("soar_ask_int", "i64", ["ptr"], [prompt])
            v = self.num_convert(v, INT, tt)
        else:
            v = self.rt("soar_ask_float", "double", ["ptr"], [prompt])
            v = self.num_convert(v, FLOAT, tt)
        self.store_lvalue(s.target, v)

    def s_Assign(self, s):
        if s.op is not None:
            return self.gen_compound(s)
        t = s.target
        if getattr(s, "declares", False):
            v = s.var
            if s.value is None:
                val = self.zero(v.ty)
            else:
                val = self.gen_expr(s.value)
            self.declare_var(v, val)
            return
        if self.try_map_update(s):
            return
        val = self.gen_expr(s.value)
        self.store_lvalue(t, val)

    # --- m[k] = (m.get(k) ?? d) OP x  as a single hash lookup -----------------------
    def pure_expr(self, e):
        """Side-effect free and cheap to evaluate twice: locals, literals, me-fields."""
        if isinstance(e, (A.IntLit, A.FloatLit, A.StrLit, A.BoolLit, A.CharLit)):
            return True
        if isinstance(e, A.Name):
            return e.ref is not None and e.ref[0] in ("var", "field")
        return False

    def same_expr(self, a, b):
        if type(a) is not type(b):
            return False
        if isinstance(a, A.Name):
            return a.ref == b.ref and a.name == b.name
        if isinstance(a, (A.IntLit, A.FloatLit, A.StrLit, A.BoolLit, A.CharLit)):
            return a.value == b.value
        return False

    def try_map_update(self, s):
        t, v = s.target, s.value
        if not (isinstance(t, A.Index) and getattr(t, "ikind", None) == "map"):
            return False
        if not (isinstance(v, A.Binary) and v.op in ("+", "-", "*", "|", "&", "^")
                and getattr(v, "method", None) is None):
            return False
        mt = resolve(self.ty(t.obj))
        vt = resolve(mt.v)
        if not (isinstance(vt, Prim) and vt.kind in ("int", "float") and resolve(self.ty(v)) is vt):
            return False
        c = v.left
        if not (isinstance(c, A.Binary) and c.op == "??" and isinstance(c.right, (A.IntLit, A.FloatLit))):
            return False
        g = c.left
        if not (isinstance(g, A.Call) and getattr(g, "ckind", None) == "builtin"
                and getattr(g, "bname", None) == "map.get" and len(g.cargs) == 1):
            return False
        if not (self.pure_expr(t.obj) and self.pure_expr(t.index) and self.pure_expr(v.right)
                and self.same_expr(g.recv, t.obj) and self.same_expr(g.cargs[0], t.index)):
            return False
        m = self.gen_borrow(t.obj)
        k = self.gen_expr(t.index)
        kp = self.spill(mt.k, k)
        x = self.gen_borrow(v.right)
        d = self.gen_expr(c.right)
        ins = self.alloca("i1")
        slot = self.rt("soar_map_slot", "ptr", ["ptr", "ptr", "ptr"], [m, kp, ins])
        inserted = self.load("i1", ins)
        lt = self.lt(vt)
        res = self.alloca(lt)
        yes, no, done = self.label("ins"), self.label("upd"), self.label("mupd")
        self.cbr(inserted, yes, no)
        self.block(no)
        self.release(mt.k, k)
        self.store(lt, self.load(lt, slot), res)
        self.br(done)
        self.block(yes)
        self.store(lt, d, res)
        self.br(done)
        self.block(done)
        old = self.load(lt, res)
        r = self.binop_values(v, old, x, vt, self.ty(v.right))
        self.store(lt, r, slot)
        return True

    def store_lvalue(self, t, val):
        """Store an owned value into an assignable expression."""
        ty = self.ty(t)
        if isinstance(t, A.Name):
            r = t.ref
            if r[0] == "var":
                self.assign_var(r[1], val)
                return
            if r[0] == "field":
                p = self.field_addr_me(r[1], r[2], r[3])
                self.store_at(ty, val, p)
                return
        if isinstance(t, A.Index) and getattr(t, "ikind", None) == "map":
            m = self.gen_borrow(t.obj)
            mt = resolve(self.ty(t.obj))
            k = self.gen_expr(t.index)
            kp = self.spill(mt.k, k)
            ins = self.alloca("i1")
            slot = self.rt("soar_map_slot", "ptr", ["ptr", "ptr", "ptr"], [m, kp, ins])
            inserted = self.load("i1", ins)
            yes, no = self.label("ins"), self.label("upd")
            self.cbr(inserted, yes, no)
            self.block(no)
            self.release(mt.k, k)
            self.drop_at(mt.v, slot)
            self.br(yes)
            self.block(yes)
            self.store(self.lt(mt.v), val, slot)
            return
        if isinstance(t, A.Index) and getattr(t, "ikind", None) == "op_set":
            recv = self.method_recv(t.obj, resolve(self.ty(t.obj)))
            idx = self.gen_borrow(t.index)
            fi = t.set_fn
            args = [("ptr", recv), (self.lt(fi.params[0].ty), idx), (self.lt(fi.params[1].ty), val)]
            self.call("void", self.fn_name(fi), args)
            self.add_temp(fi.params[1].ty, val)
            if self.may_fail(fi):
                self.err_check()
            return
        # The value is already computed, and store_at stores it before it releases the old
        # one (which may run a `drop`) and touches nothing after: nothing of the program
        # runs between finding the address and storing, so the containers on the way to it
        # need no reference counts (see gen_place).
        p = self.gen_read_addr(t)
        self.store_at(ty, val, p)

    def store_at(self, ty, val, p):
        lt = self.lt(ty)
        if self.needs_drop(ty):
            old = self.load(lt, p)
            self.store(lt, val, p)
            self.release(ty, old)
        else:
            self.store(lt, val, p)

    def gen_compound(self, s):
        t = s.target
        b = s.bin
        ty = self.ty(t)
        rt = zonk(s.result_ty)
        if isinstance(t, A.Index) and getattr(t, "ikind", None) == "map":
            m = self.gen_borrow(t.obj)
            mt = resolve(self.ty(t.obj))
            k = self.gen_borrow(t.index)
            kp = self.spill(mt.k, k)
            p = self.rt("soar_map_get", "ptr", ["ptr", "ptr"], [m, kp])
            self.null_panic(p, "soar_panic_key", t.span)
        elif isinstance(t, A.Index) and getattr(t, "ikind", None) == "op_set":
            cur = self.gen_expr(t)
            new = self.binop_values(b, cur, self.gen_borrow(b.right), self.ty(t), self.ty(b.right))
            self.release(ty, cur)
            self.store_lvalue(t, new)
            return
        elif self.is_narrowed(t):
            p = None  # a narrowed variable has no address of its own: read it, store it back
        elif getattr(b, "method", None) is None and self.simple(b.right):
            # no code of the program runs before the store: a read place (see store_lvalue)
            p = self.gen_read_addr(t)
        else:
            p = self.gen_addr(t)
        lt = self.lt(ty)
        cur = self.gen_expr(t) if p is None else self.load(lt, p)
        lt_l = zonk(b.left.ty)
        left = cur
        if lt_l != ty:
            left = self.convert_value(cur, ty, lt_l)
        ft = self.float_prim(b.right) if b.op in ("+", "-") and self.lt(lt_l) == self.lt(ty) else None
        if ft is not None and self.lt(ty) == self.lt(ft) and self.fusable_mul(b.right, ft):
            # x += a * b, x -= a * b: one fused multiply-add, as for `x + a * b`
            xa = self.gen_borrow(b.right.left)
            ya = self.gen_borrow(b.right.right)
            new = self.fmuladd(ft, xa, ya, left, neg_product=b.op == "-")
        else:
            right = self.gen_borrow(b.right)
            new = self.binop_values(b, left, right, lt_l, self.ty(b.right))
        if rt != ty:
            new = self.convert_value(new, rt, ty, cast=True)
        if p is None:
            self.store_lvalue(t, new)
            self.release(ty, cur)
        elif self.needs_drop(ty):
            self.store(lt, new, p)
            self.release(ty, cur)
        else:
            self.store(lt, new, p)

    @staticmethod
    def is_narrowed(t):
        r = getattr(t, "ref", None) if isinstance(t, A.Name) else None
        return r is not None and r[0] == "var" and r[1].kind == "narrow"

    def null_panic(self, p, fn, span):
        c = self.tmp()
        self.emit(f"{c} = icmp eq ptr {p}, null")
        bad, ok = self.label("np"), self.label("nok")
        self.cbr(c, bad, ok)
        self.block(bad)
        self.rt(fn, "void", ["ptr"], [self.loc(span)])
        self.emit("unreachable")
        self.f.term = True
        self.block(ok)

    def s_Destructure(self, s):
        tv = self.gen_expr(s.value)
        tt = s.tuple_ty
        lt = self.lt(tt)
        vals = [self.extract(lt, tv, i) for i in range(len(tt.elems))]
        for i, (entry, et) in enumerate(zip(s.vars, tt.elems)):
            if entry is None:
                self.release(et, vals[i])
                continue
            kind, target = entry
            val = vals[i]
            tty = self.ty(target)
            if zonk(et) != tty:
                val = self.convert_value(val, et, tty)
            if kind == "decl":
                self.declare_var(target.ref[1], val)
            else:
                self.store_lvalue(target, val)

    def gen_cond(self, e):
        c = self.gen_expr(e)
        self.flush_temps()
        return c

    def s_When(self, s):
        end = self.label("wend")
        for cond, body in s.branches:
            c = self.gen_cond(cond)
            yes, no = self.label("then"), self.label("else")
            self.cbr(c, yes, no)
            self.block(yes)
            self.gen_block(body)
            self.br(end)
            self.block(no)
        if s.otherwise is not None:
            self.gen_block(s.otherwise)
        self.br(end)
        self.block(end)

    def loop_frame(self, brk, cont):
        f = self.f
        f.loops.append(LoopCtx(brk, cont, len(f.scopes), len(f.temps)))

    def s_LoopTimes(self, s):
        n = self.gen_expr(s.count)
        self.flush_temps()
        i = self.alloca("i64")
        self.store("i64", "0", i)
        head, body, latch, done = self.label("th"), self.label("tb"), self.label("tl"), self.label("td")
        self.br(head)
        self.block(head)
        iv = self.load("i64", i)
        c = self.tmp()
        self.emit(f"{c} = icmp slt i64 {iv}, {n}")
        self.cbr(c, body, done)
        self.block(body)
        self.loop_frame(done, latch)
        self.gen_block(s.body)
        self.f.loops.pop()
        self.br(latch)
        self.block(latch)
        iv2 = self.load("i64", i)
        nx = self.tmp()
        self.emit(f"{nx} = add i64 {iv2}, 1")
        self.store("i64", nx, i)
        self.br(head)
        self.block(done)

    def s_LoopRange(self, s):
        ty = zonk(s.elem)
        lt = self.lt(ty)
        is_f = isinstance(ty, Prim) and ty.is_float
        signed = isinstance(ty, Prim) and ty.kind in ("int",)
        lo = self.gen_expr(s.start)
        hi = self.gen_expr(s.stop)
        step = self.gen_expr(s.step) if s.step is not None else ("1.0" if is_f else "1")
        self.flush_temps()
        hi_s = self.alloca(lt)
        self.store(lt, hi, hi_s)
        st_s = self.alloca(lt)
        self.store(lt, step, st_s)
        i = self.alloca(lt)
        self.store(lt, lo, i)
        head, body, latch, done = self.label("rh"), self.label("rb"), self.label("rl"), self.label("rd")
        self.br(head)
        self.block(head)
        iv = self.load(lt, i)
        hv = self.load(lt, hi_s)
        c = self.tmp()
        sc = s.step_const
        excl = s.exclusive
        if sc is None or (isinstance(sc, (int, float)) and sc > 0):
            if sc is None and s.step is not None:
                # runtime direction check
                sv = self.load(lt, st_s)
                pos = self.tmp()
                self.emit(f"{pos} = {'fcmp ogt' if is_f else ('icmp sgt' if signed else 'icmp ugt')} {lt} {sv}, {self.zero(ty)}")
                up, dn = self.tmp(), self.tmp()
                if is_f:
                    self.emit(f"{up} = fcmp {'olt' if excl else 'ole'} {lt} {iv}, {hv}")
                    self.emit(f"{dn} = fcmp {'ogt' if excl else 'oge'} {lt} {iv}, {hv}")
                else:
                    pre = "s" if signed else "u"
                    self.emit(f"{up} = icmp {pre}{'lt' if excl else 'le'} {lt} {iv}, {hv}")
                    self.emit(f"{dn} = icmp {pre}{'gt' if excl else 'ge'} {lt} {iv}, {hv}")
                self.emit(f"{c} = select i1 {pos}, i1 {up}, i1 {dn}")
            elif is_f:
                self.emit(f"{c} = fcmp {'olt' if excl else 'ole'} {lt} {iv}, {hv}")
            else:
                self.emit(f"{c} = icmp {'s' if signed else 'u'}{'lt' if excl else 'le'} {lt} {iv}, {hv}")
        else:
            if is_f:
                self.emit(f"{c} = fcmp {'ogt' if excl else 'oge'} {lt} {iv}, {hv}")
            else:
                self.emit(f"{c} = icmp {'s' if signed else 'u'}{'gt' if excl else 'ge'} {lt} {iv}, {hv}")
        self.cbr(c, body, done)
        self.block(body)
        self.loop_frame(done, latch)
        self.push_scope()
        with self.temp_level():
            self.declare_var(s.vvar, iv)
            self.gen_stmts(s.body)
        self.pop_scope()
        self.f.loops.pop()
        self.br(latch)
        self.block(latch)
        iv2 = self.load(lt, i)
        sv = self.load(lt, st_s)
        nx = self.tmp()
        if is_f:
            self.emit(f"{nx} = fadd {lt} {iv2}, {sv}")
            self.store(lt, nx, i)
            self.br(head)
        else:
            # stop instead of overflowing past the end value
            hv2 = self.load(lt, hi_s)
            last = self.tmp()
            self.emit(f"{last} = icmp eq {lt} {iv2}, {hv2}")
            cont = self.label("rc")
            self.cbr(last, done, cont)
            self.block(cont)
            self.emit(f"{nx} = add {lt} {iv2}, {sv}")
            self.store(lt, nx, i)
            self.br(head)
        self.block(done)

    def s_LoopWhile(self, s):
        head, body, done = self.label("wh"), self.label("wb"), self.label("wd")
        self.br(head)
        self.block(head)
        if s.cond is not None:
            c = self.gen_cond(s.cond)
            if s.until:
                self.cbr(c, done, body)
            else:
                self.cbr(c, body, done)
        else:
            self.br(body)
        self.block(body)
        self.loop_frame(done, head)
        self.gen_block(s.body)
        self.f.loops.pop()
        self.br(head)
        self.block(done)

    def s_Each(self, s):
        if s.parallel:
            return self.gen_parallel_each(s)
        it_t = resolve(self.ty(s.iterable))
        kind = s.kind
        head, body, latch, done = self.label("eh"), self.label("eb"), self.label("el"), self.label("ed")
        vars_ = s.vvars
        two = len(vars_) == 2

        def run_body(values):
            self.loop_frame(done, latch)
            self.push_scope()
            with self.temp_level():
                for v, val in zip(vars_, values):
                    self.declare_var(v, val)
                self.gen_stmts(s.body)
            self.pop_scope()
            self.f.loops.pop()
            self.br(latch)

        if kind == "range":
            rv = self.gen_borrow(s.iterable)
            et = zonk(it_t.elem)
            lt = self.lt(et)
            lo = self.extract(self.lt(it_t), rv, 0)
            hi = self.extract(self.lt(it_t), rv, 1)
            i = self.alloca(lt)
            self.store(lt, lo, i)
            self.br(head)
            self.block(head)
            iv = self.load(lt, i)
            c = self.tmp()
            self.emit(f"{c} = icmp slt {lt} {iv}, {hi}" if not (isinstance(et, Prim) and et.kind == "uint") or et is CHAR
                      else f"{c} = icmp ult {lt} {iv}, {hi}")
            self.cbr(c, body, done)
            self.block(body)
            run_body([iv])
            self.block(latch)
            iv2 = self.load(lt, i)
            nx = self.tmp()
            self.emit(f"{nx} = add {lt} {iv2}, 1")
            self.store(lt, nx, i)
            self.br(head)
            self.block(done)
            return
        if kind in ("list", "view", "array"):
            et = zonk(it_t.elem)
            elt = self.lt(et)
            if kind == "list":
                lv = self.gen_borrow(s.iterable)
            elif kind == "view":
                lv = self.gen_borrow(s.iterable)
            else:
                if self.is_addressable(s.iterable):
                    ap = self.gen_addr(s.iterable)
                else:
                    av = self.gen_borrow(s.iterable)
                    ap = self.spill(it_t, av)
            i = self.alloca("i64")
            self.store("i64", "0", i)
            self.br(head)
            self.block(head)
            iv = self.load("i64", i)
            if kind == "list":
                n = self.load("i64", self.gep("%SoarList", lv, 0, 2) if self.list_type() else lv)
            elif kind == "view":
                n = self.extract("{ ptr, i64, ptr }", lv, 1)
            else:
                n = str(it_t.n)
            c = self.tmp()
            self.emit(f"{c} = icmp slt i64 {iv}, {n}")
            self.cbr(c, body, done)
            self.block(body)
            if kind == "list":
                data = self.load("ptr", self.gep("%SoarList", lv, 0, 5))
                ep = self.gep(elt, data, f"i64 {iv}")
            elif kind == "view":
                data = self.extract("{ ptr, i64, ptr }", lv, 0)
                ep = self.gep(elt, data, f"i64 {iv}")
            else:
                ep = self.gep(self.lt(it_t), ap, 0, f"i64 {iv}")
            ev = self.load(elt, ep)
            self.retain(et, ev)
            run_body([iv, ev] if two else [ev])
            self.block(latch)
            iv2 = self.load("i64", i)
            nx = self.tmp()
            self.emit(f"{nx} = add i64 {iv2}, 1")
            self.store("i64", nx, i)
            self.br(head)
            self.block(done)
            return
        if kind == "str":
            sv = self.gen_borrow(s.iterable)
            i = self.alloca("i64")
            self.store("i64", "0", i)
            ci = self.alloca("i64")
            self.store("i64", "0", ci)
            self.br(head)
            self.block(head)
            iv = self.load("i64", i)
            n = self.load("i64", self.gep("{ i64, ptr, i64 }", sv, 0, 2))
            c = self.tmp()
            self.emit(f"{c} = icmp slt i64 {iv}, {n}")
            self.cbr(c, body, done)
            self.block(body)
            ch = self.rt("soar_utf8_next", "i32", ["ptr", "ptr"], [sv, i])
            cidx = self.load("i64", ci)
            run_body([cidx, ch] if two else [ch])
            self.block(latch)
            c2 = self.load("i64", ci)
            nx = self.tmp()
            self.emit(f"{nx} = add i64 {c2}, 1")
            self.store("i64", nx, ci)
            self.br(head)
            self.block(done)
            return
        if kind in ("map", "set"):
            mv = self.gen_borrow(s.iterable)
            kt = zonk(it_t.k if kind == "map" else it_t.elem)
            vt = zonk(it_t.v) if kind == "map" else None
            i = self.alloca("i64")
            first = self.rt("soar_map_next", "i64", ["ptr", "i64"], [mv, "0"])
            self.store("i64", first, i)
            self.br(head)
            self.block(head)
            iv = self.load("i64", i)
            c = self.tmp()
            self.emit(f"{c} = icmp sge i64 {iv}, 0")
            self.cbr(c, body, done)
            self.block(body)
            kp = self.rt("soar_map_key_at", "ptr", ["ptr", "i64"], [mv, iv])
            kv = self.load(self.lt(kt), kp)
            self.retain(kt, kv)
            vals = [kv]
            if two:
                vp = self.rt("soar_map_val_at", "ptr", ["ptr", "i64"], [mv, iv])
                vv = self.load(self.lt(vt), vp)
                self.retain(vt, vv)
                vals.append(vv)
            run_body(vals)
            self.block(latch)
            iv2 = self.load("i64", i)
            n1 = self.tmp()
            self.emit(f"{n1} = add i64 {iv2}, 1")
            nx = self.rt("soar_map_next", "i64", ["ptr", "i64"], [mv, n1])
            self.store("i64", nx, i)
            self.br(head)
            self.block(done)
            return
        if isinstance(kind, tuple) and kind[0] == "iter":
            fi = kind[1]
            it_ty = resolve(self.ty(s.iterable))
            if is_shape(it_ty):
                if self.is_addressable(s.iterable):
                    recv = self.gen_addr(s.iterable)
                else:
                    recv = self.spill(it_ty, self.gen_borrow(s.iterable))
            else:
                recv = self.gen_borrow(s.iterable)
            self.br(head)
            self.block(head)
            ret_lt, _ = self.fn_sig(fi)
            ov = self.call(ret_lt, self.fn_name(fi), [("ptr", recv)])
            if self.may_fail(fi):
                self.err_check()
            flag = self.opt_has(fi.ret, ov)
            self.cbr(flag, body, done)
            self.block(body)
            val = self.opt_value(fi.ret, ov)
            run_body([val])
            self.block(latch)
            self.br(head)
            self.block(done)
            return
        if kind == "gen":
            gv = self.gen_borrow(s.iterable)
            et = zonk(it_t.inner)
            sp = self.tmp()
            self.emit(f"{sp} = getelementptr i8, ptr {gv}, i64 {self.GEN_STATE}")
            fp = self.tmp()
            self.emit(f"{fp} = getelementptr i8, ptr {gv}, i64 {self.GEN_FRAME}")
            ip = self.tmp()
            self.emit(f"{ip} = getelementptr i8, ptr {gv}, i64 {self.GEN_ITEM}")
            go, res = self.label("gr"), self.label("gk")
            self.br(head)
            self.block(head)
            st = self.load("i32", sp)
            fin = self.tmp()
            self.emit(f"{fin} = icmp eq i32 {st}, 3")
            self.cbr(fin, done, go)
            self.block(go)
            self.store("i32", "1", sp)
            fr = self.load("ptr", fp)
            self.decl_coro()
            self.emit(f"call void @llvm.coro.resume(ptr {fr})")
            st2 = self.load("i32", sp)
            ok = self.tmp()
            self.emit(f"{ok} = icmp eq i32 {st2}, 2")
            self.cbr(ok, res, done)
            self.block(res)
            self.store("i32", "0", sp)
            val = self.load(self.lt(et), ip) if et is not VOID else None
            run_body([val])
            self.block(latch)
            self.br(head)
            self.block(done)
            self.err_check(force=True)  # an error inside the generator body surfaces here
            return
        if kind == "chan":
            cv = self.gen_borrow(s.iterable)
            et = zonk(it_t.inner)
            out = self.alloca(self.lt(et))
            self.br(head)
            self.block(head)
            ok = self.rt("soar_chan_receive", "i1", ["ptr", "ptr"], [cv, out])
            self.cbr(ok, body, done)
            self.block(body)
            val = self.load(self.lt(et), out)
            run_body([val])
            self.block(latch)
            self.br(head)
            self.block(done)
            return
        raise CodegenError(f"internal: cannot iterate {kind}")

    def list_type(self):
        if not getattr(self, "_listty", False):
            self._listty = True
            self.layout.defs.append("%SoarList = type { i64, ptr, i64, i64, i64, ptr, ptr }")
        return True

    def s_Give(self, s):
        f = self.f
        fi = f.fi
        if fi.kind in ("main", "init"):
            code = self.gen_expr(s.value) if s.value is not None else "0"
            self.release_temps_from(0)
            self.cleanup_scopes(0)
            self.rt("soar_exit", "void", ["i64"], [code])
            self.emit("unreachable")
            f.term = True
            return
        if s.value is None or f.ret_lt == "void":
            if s.value is not None:
                v = self.gen_expr(s.value)
                self.release(self.ty(s.value), v)
            self.release_temps_from(0)
            self.cleanup_scopes(0)
            self.ret("ret void")
            return
        v = self.gen_expr(s.value)
        self.release_temps_from(0)
        self.cleanup_scopes(0)
        self.ret(f"ret {f.ret_lt} {v}")

    def s_Stop(self, s):
        lp = self.f.loops[-1]
        self.release_temps_from(lp.tdepth)
        self.cleanup_scopes(lp.depth)
        self.br(lp.brk)

    def s_Skip(self, s):
        lp = self.f.loops[-1]
        self.release_temps_from(lp.tdepth)
        self.cleanup_scopes(lp.depth)
        self.br(lp.cont)

    def s_Block(self, s):
        self.gen_block(s.body)

    def s_Unsafe(self, s):
        self.gen_block(s.body)

    def s_Defer(self, s):
        self.f.scopes[-1].items.append(("defer", s.stmt))

    def s_Free(self, s):
        p = self.gen_expr(s.expr)
        self.rt("soar_raw_free", "void", ["ptr"], [p])

    def s_Fail(self, s):
        v = self.gen_expr(s.value)
        self.rt("soar_set_error_obj", "void", ["ptr"], [v])
        self.error_exit()

    def s_Wait(self, s):
        v = self.gen_expr(s.wexpr)
        t = self.ty(s.wexpr)
        if v is not None and t is not VOID:
            self.release(t, v)

    def s_Yield(self, s):
        f = self.f
        elem = zonk(resolve(f.fi.ret).inner)
        v = self.gen_expr(s.value)
        if elem is not VOID:
            ip = self.tmp()
            self.emit(f"{ip} = getelementptr i8, ptr %gen, i64 {self.GEN_ITEM}")
            self.store(self.lt(elem), v, ip)
        sp = self.tmp()
        self.emit(f"{sp} = getelementptr i8, ptr %gen, i64 {self.GEN_STATE}")
        self.store("i32", "2", sp)
        r = self.tmp()
        self.emit(f"{r} = call i8 @llvm.coro.suspend(token none, i1 false)")
        cont, stop = self.label("yc"), self.label("ys")
        self.emit(f"switch i8 {r}, label %g.ret [ i8 0, label %{cont} i8 1, label %{stop} ]")
        f.term = True
        self.block(stop)          # destroyed while paused here: unwind the body
        self.release_temps_from(0)
        self.cleanup_scopes(0)
        self.br("g.drop")
        self.block(cont)

    def s_FuncDecl(self, s):
        clo = self.gen_lambda(s.lam)
        self.declare_var(s.var, clo)

    def s_Attempt(self, s):
        f = self.f
        rec, end = self.label("recover"), self.label("aend")
        f.attempts.append((len(f.scopes), len(f.temps), rec))
        self.gen_block(s.body)
        f.attempts.pop()
        self.br(end)
        self.block(rec)
        err = self.rt("soar_take_error", "ptr", [], [])
        self.push_scope()
        with self.temp_level():
            if s.err_var is not None:
                self.declare_var(s.err_var, err)
            else:
                self.rt("soar_release", "void", ["ptr"], [err])
            self.gen_stmts(s.recover)
        self.pop_scope()
        self.br(end)
        self.block(end)

    def s_Match(self, s):
        st = self.ty(s.subject)
        sv = self.gen_borrow(s.subject)
        sp = self.spill(st, sv)
        end = self.label("mend")
        for arm in s.arms:
            nxt = self.label("marm")
            self.gen_arm_test(arm, st, sp, nxt)
            self.gen_stmts(arm.body)
            sc = self.f.scopes.pop()
            if not self.f.term:
                self.cleanup_scope(sc)
            lst = self.f.temps.pop()
            if not self.f.term:
                for t, v in reversed(lst):
                    self.release(t, v)
            self.br(end)
            self.block(nxt)
        self.br(end)
        self.block(end)

    def gen_arm_test(self, arm, st, sp, nxt):
        """Emit pattern tests; on success leaves a pushed scope + temp level with bindings."""
        body = self.label("mbody")
        if len(arm.patterns) == 1:
            c = self.pattern_test(arm.patterns[0], st, sp)
        else:
            c = None
            for p in arm.patterns:
                ci = self.pattern_test(p, st, sp)
                if c is None:
                    c = ci
                else:
                    t = self.tmp()
                    self.emit(f"{t} = or i1 {c}, {ci}")
                    c = t
        self.cbr(c, body, nxt)
        self.block(body)
        self.push_scope()
        self.f.temps.append([])
        for p in arm.patterns:
            self.pattern_bind(p, st, sp)
        if arm.guard is not None:
            g = self.gen_expr(arm.guard)
            ok = self.label("mguard")
            fail = self.label("mgfail")
            lst = self.f.temps[-1]
            self.f.temps[-1] = []
            for t, v in reversed(lst):
                self.release(t, v)
            self.cbr(g, ok, fail)
            self.block(fail)
            self.cleanup_scope(self.f.scopes[-1])
            self.br(nxt)
            self.block(ok)

    def pattern_test(self, p, t, ptr):
        t = resolve(t)
        lt = self.lt(t)
        if isinstance(p, A.PWild):
            return "true"
        if isinstance(p, A.PEmpty):
            if isinstance(t, PtrT):
                v = self.load("ptr", ptr)
                c = self.tmp()
                self.emit(f"{c} = icmp eq ptr {v}, null")
                return c
            flag = self.opt_has_at(t, ptr)
            c = self.tmp()
            self.emit(f"{c} = xor i1 {flag}, true")
            return c
        if isinstance(p, A.PBind):
            if getattr(p, "variant", None) is not None:
                return self.tag_test(t, ptr, p.variant)
            if getattr(p, "const", None) is not None:
                cv = p.const.const_value
                val = self.load(lt, ptr)
                return self.eq_values(t, val, self.const_value(cv, t))
            if p.type is not None:
                return self.type_test(t, ptr, zonk(p.bind_ty))
            if getattr(p, "unwrap", False):
                return self.opt_has_at(t, ptr)
            return "true"
        if isinstance(p, A.PValue):
            if getattr(p, "unwrap", False):
                flag = self.opt_has_at(t, ptr)
                yes, done = self.label("pv"), self.label("pd")
                res = self.alloca("i1")
                self.store("i1", "false", res)
                self.cbr(flag, yes, done)
                self.block(yes)
                inner = self.load(self.lt(t.inner), self.opt_value_at(t, ptr))
                pv = self.gen_borrow(p.value)
                c = self.eq_values(t.inner, inner, pv)
                self.store("i1", c, res)
                self.br(done)
                self.block(done)
                return self.load("i1", res)
            v = self.load(lt, ptr)
            if isinstance(p.value, A.Member) and getattr(p.value, "mkind", None) == "enum" and t.info.has_payload \
                    if is_enum(t) else False:
                return self.tag_test(t, ptr, p.value.vindex)
            pv = self.gen_borrow(p.value)
            return self.eq_values(t, v, pv)
        if isinstance(p, A.PRange):
            v = self.load(lt, ptr)
            lo = self.gen_borrow(p.lo)
            hi = self.gen_borrow(p.hi)
            a, b, c = self.tmp(), self.tmp(), self.tmp()
            if isinstance(t, Prim) and t.is_float:
                self.emit(f"{a} = fcmp oge {lt} {v}, {lo}")
                self.emit(f"{b} = fcmp {'ole' if p.inclusive else 'olt'} {lt} {v}, {hi}")
            else:
                s = "u" if (isinstance(t, Prim) and t.kind == "uint") else "s"
                self.emit(f"{a} = icmp {s}ge {lt} {v}, {lo}")
                self.emit(f"{b} = icmp {s}{'le' if p.inclusive else 'lt'} {lt} {v}, {hi}")
            self.emit(f"{c} = and i1 {a}, {b}")
            return c
        if isinstance(p, A.PVariant):
            c = self.tag_test(t, ptr, p.variant)
            fields = t.info.variants[p.variant][2]
            if not p.subpats or not fields:
                return c
            res = self.alloca("i1")
            self.store("i1", "false", res)
            yes, done = self.label("vt"), self.label("vd")
            self.cbr(c, yes, done)
            self.block(yes)
            pl = self.gep(lt, ptr, 0, 1)
            vs = self.layout.variant_struct(fields)
            acc = "true"
            for j, (sp_, (fname, ft)) in enumerate(zip(p.subpats, fields)):
                fp = self.gep(vs, pl, 0, j)
                cj = self.pattern_test(sp_, ft, fp)
                t2 = self.tmp()
                self.emit(f"{t2} = and i1 {acc}, {cj}")
                acc = t2
            self.store("i1", acc, res)
            self.br(done)
            self.block(done)
            return self.load("i1", res)
        if isinstance(p, A.PTuple):
            acc = "true"
            for j, (sp_, et) in enumerate(zip(p.items, t.elems)):
                cj = self.pattern_test(sp_, et, self.gep(lt, ptr, 0, j))
                t2 = self.tmp()
                self.emit(f"{t2} = and i1 {acc}, {cj}")
                acc = t2
            return acc
        raise CodegenError("internal: unknown pattern")

    def tag_test(self, t, ptr, idx):
        lt = self.lt(t)
        c = self.tmp()
        if t.info.has_payload:
            tag = self.load("i32", self.gep(lt, ptr, 0, 0))
            self.emit(f"{c} = icmp eq i32 {tag}, {idx}")
        else:
            v = self.load(lt, ptr)
            self.emit(f"{c} = icmp eq {lt} {v}, {t.info.variants[idx][1]}")
        return c

    def type_test(self, t, ptr, target):
        t = resolve(t)
        lt = self.lt(t)
        if isinstance(t, UnionT):
            tag = self.load("i32", self.gep(lt, ptr, 0, 0))
            c = self.tmp()
            self.emit(f"{c} = icmp eq i32 {tag}, {t.tag_of(target)}")
            return c
        if isinstance(t, OptT):
            flag = self.opt_has_at(t, ptr)
            if resolve(t.inner) == target:
                return flag
            inner_p = self.opt_value_at(t, ptr)
            res = self.alloca("i1")
            self.store("i1", "false", res)
            yes, done = self.label("tt"), self.label("td")
            self.cbr(flag, yes, done)
            self.block(yes)
            self.store("i1", self.type_test(t.inner, inner_p, target), res)
            self.br(done)
            self.block(done)
            return self.load("i1", res)
        v = self.load(lt, ptr)
        obj = self.extract(lt, v, 0) if isinstance(t, NominalT) and t.info.kind == "trait" else v
        return self.is_instance(obj, target, t)

    def is_instance(self, obj, target, src):
        """Is the object `obj` (of static type `src`) a `target`?"""
        if not is_object(target):
            return "false"
        s = resolve(src)
        if is_object(s) and not self.layout.has_vtable(s):
            # no base, subclasses or traits: it is exactly its static type
            if zonk(s).key() != zonk(target).key():
                return "false"
            c = self.tmp()
            self.emit(f"{c} = icmp ne ptr {obj}, null")
            return c
        res = self.alloca("i1")
        self.store("i1", "false", res)
        nn, done = self.label("in"), self.label("id")
        c0 = self.tmp()
        self.emit(f"{c0} = icmp ne ptr {obj}, null")
        self.cbr(c0, nn, done)
        self.block(nn)
        vt = self.load("ptr", self.gep("{ i64, ptr, ptr }", obj, 0, 2))
        r = self.rt("soar_vt_is", "i1", ["ptr", "ptr"], [vt, self.vtable_ref(target)])
        self.store("i1", r, res)
        self.br(done)
        self.block(done)
        return self.load("i1", res)

    def pattern_bind(self, p, t, ptr):
        t = resolve(t)
        lt = self.lt(t)
        if isinstance(p, A.PBind) and getattr(p, "var", None) is not None:
            v = p.var
            if p.type is not None:
                target = zonk(p.bind_ty)
                if isinstance(t, UnionT):
                    val = self.load(self.lt(target), self.gep(lt, ptr, 0, 1))
                elif isinstance(t, OptT):
                    inner = self.load(self.lt(t.inner), self.opt_value_at(t, ptr))
                    val = inner if resolve(t.inner) == target else (
                        self.extract(self.lt(t.inner), inner, 0) if is_trait_t(t.inner) else inner)
                else:
                    whole = self.load(lt, ptr)
                    val = self.extract(lt, whole, 0) if is_trait_t(t) else whole
                self.retain(target, val)
                self.declare_var(v, val)
                return
            if getattr(p, "unwrap", False):
                val = self.load(self.lt(t.inner), self.opt_value_at(t, ptr))
                self.retain(t.inner, val)
            else:
                val = self.load(lt, ptr)
                self.retain(t, val)
            self.declare_var(v, val)
            return
        if isinstance(p, A.PVariant) and p.subpats:
            fields = t.info.variants[p.variant][2]
            pl = self.gep(lt, ptr, 0, 1)
            vs = self.layout.variant_struct(fields)
            for j, (sp_, (fname, ft)) in enumerate(zip(p.subpats, fields)):
                self.pattern_bind(sp_, ft, self.gep(vs, pl, 0, j))
            return
        if isinstance(p, A.PTuple):
            for j, (sp_, et) in enumerate(zip(p.items, t.elems)):
                self.pattern_bind(sp_, et, self.gep(lt, ptr, 0, j))

    def s_Parallel(self, s):
        n = len(s.lambdas)
        arr = self.alloca(f"[{n} x {{ ptr, ptr }}]")
        clos = []
        for i, lam in enumerate(s.lambdas):
            c = self.gen_lambda(lam)
            clos.append(c)
            p = self.gep(f"[{n} x {{ ptr, ptr }}]", arr, 0, i)
            self.store("{ ptr, ptr }", c, p)
        self.rt("soar_parallel_run", "void", ["i64", "ptr"], [str(n), arr])
        for c in clos:
            self.release(FuncT([], VOID), c)
        if any(self.may_fail(l.fn) for l in s.lambdas):
            self.err_check()

    def gen_parallel_each(self, s):
        lam = s.lam
        clo = self.gen_lambda(lam)
        self.add_temp(FuncT([], VOID), clo)
        it_t = resolve(self.ty(s.iterable))
        kind = s.kind
        fn = self.extract("{ ptr, ptr }", clo, 0)
        env = self.extract("{ ptr, ptr }", clo, 1)
        lfi = lam.fn
        ctx_t = "{ ptr, ptr, ptr, i64 }"  # fn, env, data, lo
        ctx = self.alloca(ctx_t)
        self.store("ptr", fn, self.gep(ctx_t, ctx, 0, 0))
        self.store("ptr", env, self.gep(ctx_t, ctx, 0, 1))
        if kind == "range":
            rv = self.gen_borrow(s.iterable)
            lo = self.extract(self.lt(it_t), rv, 0)
            hi = self.extract(self.lt(it_t), rv, 1)
            et = zonk(it_t.elem)
            lo64 = self.num_convert(lo, et, INT)
            hi64 = self.num_convert(hi, et, INT)
            n = self.tmp()
            self.emit(f"{n} = sub i64 {hi64}, {lo64}")
            self.store("i64", lo64, self.gep(ctx_t, ctx, 0, 3))
            data = "null"
        elif kind == "list":
            lv = self.gen_borrow(s.iterable)
            self.list_type()
            n = self.load("i64", self.gep("%SoarList", lv, 0, 2))
            data = self.load("ptr", self.gep("%SoarList", lv, 0, 5))
            et = zonk(it_t.elem)
        elif kind == "view":
            vv = self.gen_borrow(s.iterable)
            n = self.extract("{ ptr, i64, ptr }", vv, 1)
            data = self.extract("{ ptr, i64, ptr }", vv, 0)
            et = zonk(it_t.elem)
        else:
            if self.is_addressable(s.iterable):
                data = self.gen_addr(s.iterable)
            else:
                data = self.spill(it_t, self.gen_borrow(s.iterable))
            n = str(it_t.n)
            et = zonk(it_t.elem)
        self.store("ptr", data, self.gep(ctx_t, ctx, 0, 2))
        wrapper = self.pfor_wrapper(lfi, kind, et if kind != "range" else zonk(it_t.elem))
        self.rt("soar_parallel_for", "void", ["i64", "ptr", "ptr"], [n, wrapper, ctx])
        if self.may_fail(lfi):
            self.err_check()

    def pfor_wrapper(self, lfi, kind, et):
        key = ("pfor", lfi.id)
        if key in self.helpers:
            return self.helpers[key]
        name = f"@\"pfor#{lfi.id}\""
        self.helpers[key] = name
        lname = self.fn_name(lfi)
        ret_lt, ps = self.fn_sig(lfi)
        with self.new_fn():
            ctx_t = "{ ptr, ptr, ptr, i64 }"
            env = self.load("ptr", self.gep(ctx_t, "%ctx", 0, 1))
            if kind == "range":
                lo = self.load("i64", self.gep(ctx_t, "%ctx", 0, 3))
                iv = self.tmp()
                self.emit(f"{iv} = add i64 {lo}, %i")
                v = self.num_convert(iv, INT, et)
                self.call("void", lname, [("ptr", env), (self.lt(et), v)])
            else:
                data = self.load("ptr", self.gep(ctx_t, "%ctx", 0, 2))
                elt = self.lt(et)
                ep = self.gep(elt, data, "i64 %i")
                ev = self.load(elt, ep)
                if len(lfi.params) == 2:
                    self.call("void", lname, [("ptr", env), ("i64", "%i"), (elt, ev)])
                else:
                    self.call("void", lname, [("ptr", env), (elt, ev)])
            self.ret("ret void")
            self.finish_helper(f"define internal void {name}(ptr %ctx, i64 %i)")
        return name

    # ================================================================ expressions
    def gen_expr(self, e):
        m = getattr(self, "g_" + type(e).__name__, None)
        if m is None:
            raise CodegenError(f"internal: no codegen for expression {type(e).__name__}")
        return m(e)

    def borrowable_var(self, e):
        if isinstance(e, (A.Name, A.Me)):
            r = getattr(e, "ref", None)
            if r and r[0] == "var":
                v = r[1]
                root = v.root()
                if root.is_ref:
                    return None
                if root.kind in ("local", "param", "me") and not root.captured:
                    return v
                # captured variables and globals that are never reassigned cannot change
                # while a statement runs, so reading them needs no reference count traffic
                # (important for `parallel each`, where shared counters would contend)
                if root.kind in ("local", "param", "me", "global") and not root.assigned_after_decl \
                        and (root.kind != "global" or root.module is None or not root.module.is_main
                             or self.f.fi is None or self.f.fi.kind != "init"):
                    return v
        return None

    def gen_borrow(self, e):
        v = self.borrowable_var(e)
        if v is not None and not getattr(self, "_no_borrow", False):
            if getattr(e, "const", None) is not None:
                return self.const_value(e.const, self.ty(e))
            return self.load_var(v)
        val = self.gen_expr(e)
        self.add_temp(self.ty(e), val)
        return val

    # ---------------------------------------------------------------- places
    # A *place* is a variable that gen_borrow borrows, a field of an object or shape that is
    # itself a place, or an element of a list that is a place, at a `simple` index.
    # gen_place reads one without touching reference counts. The value stays valid only
    # until code of the program runs (that code could reassign the field or change the
    # list), so places are read this way only where the value is used at once, or where
    # nothing but `simple` expressions is evaluated before its last use.
    def is_place(self, e):
        if getattr(self, "_no_borrow", False):
            return False
        if self.borrowable_var(e) is not None:
            return True
        if isinstance(e, A.Name):
            r = getattr(e, "ref", None)
            return r is not None and r[0] == "field" and getattr(e, "const", None) is None
        if isinstance(e, A.Member) and getattr(e, "mkind", None) == "field":
            if e.owner_type.info.kind == "object":
                return self.is_place(e.obj)
            return self.is_addressable(e.obj) and self.is_place(e.obj)
        if isinstance(e, A.Index) and getattr(e, "ikind", None) == "list":
            return self.simple(e.index) and self.is_place(e.obj)
        return False

    def gen_place(self, e):
        if not self.is_place(e) or self.borrowable_var(e) is not None:
            return self.gen_borrow(e)
        t = self.ty(e)
        if isinstance(e, A.Name):
            return self.load(self.lt(t), self.field_addr_me(e.ref[1], e.ref[2], e.ref[3]))
        return self.load(self.lt(t), self.gen_read_addr(e))

    def gen_read_addr(self, e):
        """gen_addr for a value that is only read, at once: containers that are places are
        not counted (see gen_place)."""
        if isinstance(e, A.Member) and getattr(e, "mkind", None) == "field":
            ot = e.owner_type
            if ot.info.kind == "object":
                obj = self.gen_place(e.obj)
                return self.gep(self.layout.object_struct(ot), obj, 0, self.layout.field_base(ot) + e.index)
            if self.is_addressable(e.obj):
                return self.gep(self.lt(ot), self.gen_read_addr(e.obj), 0, e.index)
        if isinstance(e, A.Index) and getattr(e, "ikind", None) == "list" and self.simple(e.index):
            ot = resolve(self.ty(e.obj))
            l = self.gen_place(e.obj)
            i = self.gen_borrow(e.index)
            return self.list_elem_addr(l, i, ot.elem, e.span)
        return self.gen_addr(e)

    def is_prim_expr(self, e):
        return isinstance(resolve(self.ty(e)), Prim)

    def simple(self, e):
        """Whether evaluating E runs no code of the program: no calls, no operators of
        program types; reading variables, fields and lengths, and arithmetic."""
        if isinstance(e, (A.IntLit, A.FloatLit, A.BoolLit, A.CharLit, A.StrLit)):
            return True
        if isinstance(e, (A.Name, A.Me)):
            r = getattr(e, "ref", None)
            return getattr(e, "const", None) is not None or (r is not None and r[0] in ("var", "field"))
        if isinstance(e, A.Member):
            k = getattr(e, "mkind", None)
            if k in ("const", "enum"):
                return True
            if k in ("field", "tuple"):
                return self.simple(e.obj)
            if k == "prop" and e.prop in ("len", "isEmpty"):
                return self.simple(e.obj)
            return False
        if isinstance(e, A.Binary):
            if e.op in ("and", "or", "??", "in") or getattr(e, "method", None) is not None:
                return False
            return self.is_prim_expr(e.left) and self.is_prim_expr(e.right) and \
                self.simple(e.left) and self.simple(e.right)
        if isinstance(e, A.Unary):
            return getattr(e, "method", None) is None and self.is_prim_expr(e.operand) and self.simple(e.operand)
        return False

    def const_value(self, c, t):
        t = resolve(t)
        if isinstance(c, bool):
            return "true" if c else "false"
        if isinstance(t, Prim) and t.is_float:
            return self.fconst(c, t)
        if isinstance(c, int):
            return self.iconst(c, t)
        if isinstance(c, float):
            return self.fconst(c, FLOAT)
        if isinstance(c, str) and t is CHAR:
            return str(ord(c))
        return str(c)

    def g_IntLit(self, e):
        t = self.ty(e)
        if isinstance(t, Prim) and t.is_float:
            return self.fconst(e.value, t)
        return self.iconst(e.value, t)

    def g_FloatLit(self, e):
        return self.fconst(e.value, self.ty(e))

    def g_BoolLit(self, e):
        return "true" if e.value else "false"

    def g_CharLit(self, e):
        return str(ord(e.value))

    def g_StrLit(self, e):
        return self.const_str(e.value)

    def g_Interp(self, e):
        sb = self.build_string(e.parts)
        return self.rt("soar_sb_finish", "ptr", ["ptr"], [sb])

    def g_EmptyLit(self, e):
        return self.zero(self.ty(e))

    def g_Me(self, e):
        v = e.ref[1]
        val = self.load_var(v)
        self.retain(v.ty, val)
        return val

    def g_Name(self, e):
        r = e.ref
        t = self.ty(e)
        if getattr(e, "const", None) is not None:
            return self.const_value(e.const, t)
        if r[0] == "var":
            v = r[1]
            val = self.load_var(v)
            self.retain(t, val)
            return val
        if r[0] == "field":
            p = self.field_addr_me(r[1], r[2], r[3])
            val = self.load(self.lt(t), p)
            self.retain(t, val)
            return val
        if r[0] == "fn":
            return self.fn_value(r[1])
        if r[0] == "enum":
            return self.enum_const(r[1], r[2])
        raise CodegenError("internal: bad name ref")

    def field_addr_me(self, me, nt, idx):
        if nt.info.kind == "object":
            mp = self.load_var(me)
            return self.gep(self.layout.object_struct(nt), mp, 0, self.layout.field_base(nt) + idx)
        return self.gep(self.lt(nt), self.var_addr(me), 0, idx)

    def enum_const(self, nt, idx):
        if nt.info.has_payload:
            lt = self.lt(nt)
            return self.insert(lt, "zeroinitializer", "i32", str(idx), 0)
        return self.iconst(nt.info.variants[idx][1], nt.info.base_int)

    def fn_value(self, fi):
        w = self.wrapper_fn(fi)
        v = self.insert("{ ptr, ptr }", "undef", "ptr", w, 0)
        return self.insert("{ ptr, ptr }", v, "ptr", "null", 1)

    def wrapper_fn(self, fi):
        if fi.id in self.wrappers:
            return self.wrappers[fi.id]
        name = f"@\"wrap#{fi.id}\""
        self.wrappers[fi.id] = name
        ret_lt, ps = self.fn_sig(fi)
        with self.new_fn():
            args = [(t, n) for t, n in ps]
            r = self.call(ret_lt, self.fn_name(fi), args)
            self.ret(f"ret {ret_lt} {r}" if ret_lt != "void" else "ret void")
            params = ", ".join(["ptr %env"] + [f"{t} {n}" for t, n in ps])
            self.finish_helper(f"define internal {ret_lt} {name}({params})")
        return name

    def g_ListLit(self, e):
        t = self.ty(e)
        if getattr(e, "is_array", False):
            lt = self.lt(t)
            acc = "zeroinitializer" if not e.items else "undef"
            for i, it in enumerate(e.items):
                v = self.gen_expr(it)
                acc = self.insert(lt, acc, self.lt(t.elem), v, i)
            return acc
        et = zonk(t.elem)
        elt = self.lt(et)
        esize = self.sizeof(elt)
        l = self.rt("soar_list_new", "ptr", ["i64", "ptr", "i64"], [esize, self.drop_fn_ref(et), str(len(e.items))])
        if len(e.items) >= TABLE_MIN and elt in TABLE_BYTES and \
                all(isinstance(it, (A.IntLit, A.FloatLit, A.CharLit)) for it in e.items):
            # a table of numbers: one constant array copied in, instead of a store per item
            # (smaller code, faster to compile and to run; the Unicode tables of the compiler
            # were 16,000 instructions)
            vals = [self.gen_expr(it) for it in e.items]
            g = f"@.t{self.n_tables}"
            self.n_tables += 1
            self.globals.append(f"{g} = private unnamed_addr constant [{len(vals)} x {elt}] [" +
                                ", ".join(f"{elt} {v}" for v in vals) + "]")
            data = self.load("ptr", self.gep("%SoarList", l, 0, 5))
            self.decl("llvm.memcpy.p0.p0.i64", "void", "ptr, ptr, i64, i1")
            self.emit(f"call void @llvm.memcpy.p0.p0.i64(ptr {data}, ptr {g}, "
                      f"i64 {len(vals) * TABLE_BYTES[elt]}, i1 false)")
            self.store("i64", str(len(vals)), self.gep("%SoarList", l, 0, 2))
            return l
        if e.items:
            # the list was created with room for every item: write them in place instead of
            # calling soar_list_push per item. The length is stored after each item, so if an
            # item fails, the items before it are still released with the list. LLVM also sees
            # the final length, which lets it unroll loops over small literal lists.
            data = self.load("ptr", self.gep("%SoarList", l, 0, 5))
            lenp = self.gep("%SoarList", l, 0, 2)
            for i, it in enumerate(e.items):
                v = self.gen_expr(it)
                self.store(elt, v, self.gep(elt, data, f"i64 {i}"))
                self.store("i64", str(i + 1), lenp)
        return l

    def new_map(self, kt, vt):
        kt = zonk(kt)
        kkind = "1" if kt is STR else "0"
        ksize = self.sizeof(self.lt(kt))
        vsize = self.sizeof(self.lt(vt)) if vt is not None else "0"
        return self.rt("soar_map_new", "ptr", ["i32", "i64", "i64", "ptr", "ptr"],
                       [kkind, ksize, vsize, self.drop_fn_ref(kt), self.drop_fn_ref(vt) if vt is not None else "null"])

    def g_MapLit(self, e):
        t = self.ty(e)
        if isinstance(t, SetT):
            return self.new_map(t.elem, None)
        m = self.new_map(t.k, t.v)
        for k, v in zip(e.keys, e.vals):
            self.map_set(m, t, self.gen_expr(k), self.gen_expr(v))
        return m

    def map_set(self, m, t, k, v):
        kp = self.spill(t.k, k)
        ins = self.alloca("i1")
        slot = self.rt("soar_map_slot", "ptr", ["ptr", "ptr", "ptr"], [m, kp, ins])
        inserted = self.load("i1", ins)
        yes, no = self.label("ins"), self.label("upd")
        self.cbr(inserted, yes, no)
        self.block(no)
        self.release(t.k, k)
        self.drop_at(t.v, slot)
        self.br(yes)
        self.block(yes)
        self.store(self.lt(t.v), v, slot)

    def set_add(self, m, et, k):
        kp = self.spill(et, k)
        ins = self.alloca("i1")
        self.rt("soar_map_slot", "ptr", ["ptr", "ptr", "ptr"], [m, kp, ins])
        inserted = self.load("i1", ins)
        yes, no = self.label("sins"), self.label("sdup")
        self.cbr(inserted, yes, no)
        self.block(no)
        self.release(et, k)
        self.br(yes)
        self.block(yes)

    def g_SetLit(self, e):
        t = self.ty(e)
        m = self.new_map(t.elem, None)
        for it in e.items:
            self.set_add(m, t.elem, self.gen_expr(it))
        return m

    def g_TupleLit(self, e):
        t = self.ty(e)
        lt = self.lt(t)
        if not e.items:
            return "zeroinitializer"
        acc = "undef"
        for i, it in enumerate(e.items):
            v = self.gen_expr(it)
            acc = self.insert(lt, acc, self.lt(t.elems[i]), v, i)
        return acc

    def g_RangeExpr(self, e):
        t = self.ty(e)
        lt = self.lt(t)
        et = zonk(t.elem)
        elt = self.lt(et)
        lo = self.gen_expr(e.lo)
        hi = self.gen_expr(e.hi)
        if e.inclusive:
            h2 = self.tmp()
            self.emit(f"{h2} = add {elt} {hi}, 1")
            hi = h2
        a = self.insert(lt, "undef", elt, lo, 0)
        return self.insert(lt, a, elt, hi, 1)

    def g_Unary(self, e):
        t = self.ty(e)
        if getattr(e, "method", None) is not None:
            return self.call_method_values(e.method, e.operand, [])
        if e.op == "not":
            v = self.gen_expr(e.operand)
            r = self.tmp()
            self.emit(f"{r} = xor i1 {v}, true")
            return r
        v = self.gen_expr(e.operand)
        lt = self.lt(t)
        r = self.tmp()
        if isinstance(resolve(t), VecT):
            vt = resolve(t)
            if e.op == "~":
                self.emit(f"{r} = xor {lt} {v}, {self.vec_splat_const(vt, '-1')}")
            elif vt.elem.is_float:
                self.emit(f"{r} = fneg {lt} {v}")
            else:
                self.emit(f"{r} = sub {lt} zeroinitializer, {v}")
            return r
        if e.op == "-":
            if isinstance(t, Prim) and t.is_float:
                self.emit(f"{r} = fneg {lt} {v}")
            else:
                if self.debug:
                    return self.checked_arith("sub", lt, "0", v, t, e.span)
                self.emit(f"{r} = sub {lt} 0, {v}")
            return r
        if e.op == "~":
            self.emit(f"{r} = xor {lt} {v}, -1")
            return r
        raise CodegenError("internal: unary")

    def checked_arith(self, op, lt, a, b, t, span):
        s = "s" if t.kind == "int" else "u"
        intr = f"llvm.{s}{op}.with.overflow.{lt}"
        self.decl(intr, f"{{ {lt}, i1 }}", f"{lt}, {lt}")
        r = self.tmp()
        self.emit(f"{r} = call {{ {lt}, i1 }} @{intr}({lt} {a}, {lt} {b})")
        v = self.extract(f"{{ {lt}, i1 }}", r, 0)
        o = self.extract(f"{{ {lt}, i1 }}", r, 1)
        bad, ok = self.label("ovf"), self.label("nov")
        self.emit(f"br i1 {o}, label %{bad}, label %{ok}, !prof !{self.weights()}")
        self.f.term = True
        self.block(bad)
        self.rt("soar_panic_overflow", "void", ["ptr"], [self.loc(span)])
        self.emit("unreachable")
        self.f.term = True
        self.block(ok)
        return v

    def g_Binary(self, e):
        op = e.op
        if op in ("and", "or"):
            return self.gen_logic(e)
        if op == "??":
            return self.gen_coalesce(e)
        if getattr(e, "method", None) is not None:
            return self.gen_overloaded(e)
        lt_t = self.ty(e.left)
        rt_t = self.ty(e.right)
        if op == "+" and resolve(lt_t) is STR and resolve(rt_t) is STR:
            parts = self.concat_parts(e)
            if len(parts) > 2 or any(not self.is_str_expr(p) for p in parts):
                # a + b + str(n) ...: one builder, one allocation, no temporaries
                sb = self.build_string(parts)
                return self.rt("soar_sb_finish", "ptr", ["ptr"], [sb])
        if getattr(e, "cmp", None) == "empty":
            other, ot = (e.left, lt_t) if isinstance(e.right, A.EmptyLit) else (e.right, rt_t)
            v = self.gen_borrow(other)
            c = self.tmp()
            if isinstance(resolve(ot), PtrT):
                self.emit(f"{c} = icmp {'eq' if op == '==' else 'ne'} ptr {v}, null")
            else:
                flag = self.opt_has(ot, v)
                if op == "==":
                    self.emit(f"{c} = xor i1 {flag}, true")
                else:
                    return flag
            return c
        if op == "in":
            return self.gen_in(e)
        fused = self.gen_fused(e)
        if fused is not None:
            return fused
        # strings and numbers: no code of the program runs between reading the operands and
        # using them, so operands that are places need no reference counts
        flat = all(resolve(x) is STR or isinstance(resolve(x), Prim) for x in (lt_t, rt_t))
        a = self.gen_place(e.left) if flat and self.simple(e.right) else self.gen_borrow(e.left)
        b = self.gen_place(e.right) if flat else self.gen_borrow(e.right)
        if isinstance(resolve(lt_t), VecT) or isinstance(resolve(rt_t), VecT):
            return self.vec_binop(e, op, a, b, lt_t, rt_t)
        return self.binop_values(e, a, b, lt_t, rt_t)

    # ---------------------------------------------------------------- fused multiply-add
    # `a * b + c` written as one expression is computed with a single rounding (a fused
    # multiply-add) on CPUs where that instruction is always present (64-bit ARM), as clang
    # does for C by default (-ffp-contract=on). Elsewhere it is a multiply and an add. The
    # rule does not depend on the optimisation level, so debug and release builds give the
    # same results. Fusion never crosses statements: `t = a * b` then `t + c` rounds twice.
    def has_fma(self):
        arch = (self.opts.get("triple") or self.opts.get("arch") or "").split("-")[0]
        return arch in ("arm64", "aarch64", "arm64e")
    def float_prim(self, *exprs):
        """The float type (scalar, or a float SIMD vector) shared by all of exprs, else None."""
        t = resolve(self.ty(exprs[0]))
        if isinstance(t, VecT):
            ok = resolve(t.elem).is_float and all(
                isinstance(resolve(self.ty(x)), VecT) and self.lt(self.ty(x)) == self.lt(t) for x in exprs[1:])
            return t if ok else None
        if not (isinstance(t, Prim) and t.is_float):
            return None
        return t if all(resolve(self.ty(x)) is t for x in exprs[1:]) else None

    def fusable_mul(self, m, t):
        if not (isinstance(m, A.Binary) and m.op == "*" and getattr(m, "method", None) is None):
            return False
        mt = self.float_prim(m, m.left, m.right)
        return mt is not None and self.lt(mt) == self.lt(t)

    def fmuladd(self, t, x, y, c, neg_product=False, neg_addend=False):
        lt = self.lt(t)
        if not self.has_fma():
            p = self.tmp()
            self.emit(f"{p} = fmul {lt} {x}, {y}")
            r = self.tmp()
            if neg_product:
                self.emit(f"{r} = fsub {lt} {c}, {p}")
            elif neg_addend:
                self.emit(f"{r} = fsub {lt} {p}, {c}")
            else:
                self.emit(f"{r} = fadd {lt} {p}, {c}")
            return r
        if neg_product:
            n = self.tmp()
            self.emit(f"{n} = fneg {lt} {x}")
            x = n
        if neg_addend:
            n = self.tmp()
            self.emit(f"{n} = fneg {lt} {c}")
            c = n
        if isinstance(t, VecT):
            intr = self.vec_intr("fma", t)  # the same rule for SIMD vectors, lane by lane
        else:
            intr = f"llvm.fma.{'f32' if t.bits == 32 else 'f64'}"
        self.decl(intr, lt, f"{lt}, {lt}, {lt}")
        r = self.tmp()
        self.emit(f"{r} = call {lt} @{intr}({lt} {x}, {lt} {y}, {lt} {c})")
        return r

    def gen_fused(self, e):
        if e.op not in ("+", "-") or getattr(e, "method", None) is not None:
            return None
        t = self.float_prim(e, e.left, e.right)
        if t is None:
            return None
        if self.fusable_mul(e.left, t):  # a * b +- c (operands evaluated left to right)
            x = self.gen_borrow(e.left.left)
            y = self.gen_borrow(e.left.right)
            c = self.gen_borrow(e.right)
            return self.fmuladd(t, x, y, c, neg_addend=e.op == "-")
        if self.fusable_mul(e.right, t):  # c +- a * b
            c = self.gen_borrow(e.left)
            x = self.gen_borrow(e.right.left)
            y = self.gen_borrow(e.right.right)
            return self.fmuladd(t, x, y, c, neg_product=e.op == "-")
        return None

    # ---------------------------------------------------------------- SIMD vectors
    def vec_splat_const(self, vt, c):
        el = self.lt(vt.elem)
        return "<" + ", ".join(f"{el} {c}" for _ in range(vt.n)) + ">"

    def vec_splat(self, vt, x):
        lt, el = self.lt(vt), self.lt(vt.elem)
        one = self.tmp()
        self.emit(f"{one} = insertelement {lt} poison, {el} {x}, i64 0")
        r = self.tmp()
        self.emit(f"{r} = shufflevector {lt} {one}, {lt} poison, <{vt.n} x i32> zeroinitializer")
        return r

    def vec_intr(self, name, vt):
        """Overloaded LLVM intrinsic name for vector type vt, e.g. llvm.sqrt.v4f32."""
        el = vt.elem
        return f"llvm.{name}.v{vt.n}{'f' if el.is_float else 'i'}{el.bits}"

    def vec_call(self, name, vt, ret_lt, args):
        intr = self.vec_intr(name, vt)
        self.decl(intr, ret_lt, ", ".join(t for t, _ in args))
        r = self.tmp()
        self.emit(f"{r} = call {ret_lt} @{intr}(" + ", ".join(f"{t} {v}" for t, v in args) + ")")
        return r

    def vec_binop(self, e, op, a, b, lt_t, rt_t):
        lt_r, rt_r = resolve(lt_t), resolve(rt_t)
        vt = lt_r if isinstance(lt_r, VecT) else rt_r
        lt = self.lt(vt)
        if not isinstance(lt_r, VecT):
            a = self.vec_splat(vt, a)
        if not isinstance(rt_r, VecT):
            b = self.vec_splat(vt, b)
        r = self.tmp()
        fl = vt.elem.is_float
        if op in ("==", "!="):
            n = vt.n
            if fl:
                self.emit(f"{r} = fcmp {'oeq' if op == '==' else 'une'} {lt} {a}, {b}")
            else:
                self.emit(f"{r} = icmp {'eq' if op == '==' else 'ne'} {lt} {a}, {b}")
            red = f"llvm.vector.reduce.{'and' if op == '==' else 'or'}.v{n}i1"
            self.decl(red, "i1", f"<{n} x i1>")
            out = self.tmp()
            self.emit(f"{out} = call i1 @{red}(<{n} x i1> {r})")
            return out
        if fl:
            m = {"+": "fadd", "-": "fsub", "*": "fmul", "/": "fdiv"}[op]
        else:
            # integer lanes wrap around (two's complement), like the hardware instructions
            m = {"+": "add", "-": "sub", "*": "mul", "&": "and", "|": "or", "^": "xor"}[op]
        self.emit(f"{r} = {m} {lt} {a}, {b}")
        return r

    def gen_vec_builtin(self, e, b, args):
        vt = resolve(self.ty(e)) if b in ("vec.make", "vec.splat", "vec.load") else resolve(self.ty(e.recv))
        lt, el = self.lt(vt), self.lt(vt.elem)
        name = b.split(".", 1)[1]
        if name == "make":
            cur = "poison"
            for i, a in enumerate(args):
                x = self.gen_expr(a)
                n = self.tmp()
                self.emit(f"{n} = insertelement {lt} {cur}, {el} {x}, i64 {i}")
                cur = n
            return cur
        if name == "splat":
            return self.vec_splat(vt, self.gen_expr(args[0]))
        if name in ("load", "store"):
            l = self.gen_borrow(args[0])
            i = self.gen_borrow(args[1])
            self.list_type()
            n = self.load("i64", self.gep("%SoarList", l, 0, 2))
            # lanes i .. i+n-1 must be inside the list: check i <= len - lanes (as unsigned)
            room = self.tmp()
            self.emit(f"{room} = sub i64 {n}, {vt.n - 1}")
            c = self.tmp()
            self.emit(f"{c} = icmp ult i64 {i}, {room}")
            neg = self.tmp()
            self.emit(f"{neg} = icmp slt i64 {room}, 1")
            notc = self.tmp()
            self.emit(f"{notc} = xor i1 {c}, true")
            # out of range when the list is shorter than the vector, or i >= len - lanes + 1
            outr = self.tmp()
            self.emit(f"{outr} = or i1 {neg}, {notc}")
            bad, ok = self.label("voob"), self.label("vinb")
            self.emit(f"br i1 {outr}, label %{bad}, label %{ok}, !prof !{self.weights()}")
            self.f.term = True
            self.block(bad)
            # report the first lane that falls outside the list
            last = self.tmp()
            self.emit(f"{last} = add i64 {i}, {vt.n - 1}")
            first_in = self.tmp()
            self.emit(f"{first_in} = icmp ult i64 {i}, {n}")
            rep = self.tmp()
            self.emit(f"{rep} = select i1 {first_in}, i64 {last}, i64 {i}")
            self.rt("soar_panic_index", "void", ["i64", "i64", "ptr"], [rep, n, self.loc(e.span)])
            self.emit("unreachable")
            self.f.term = True
            self.block(ok)
            data = self.load("ptr", self.gep("%SoarList", l, 0, 5))
            p = self.gep(el, data, f"i64 {i}")
            align = vt.elem.bits // 8
            if name == "load":
                r = self.tmp()
                self.emit(f"{r} = load {lt}, ptr {p}, align {align}")
                return r
            v = self.gen_borrow(e.recv)
            self.emit(f"store {lt} {v}, ptr {p}, align {align}")
            return None
        v = self.gen_borrow(e.recv)
        fl = vt.elem.is_float
        signed = vt.elem.kind == "int"
        if name in ("reduce_sum", "dot"):
            if name == "dot":
                w = self.gen_borrow(args[0])
                m = self.tmp()
                self.emit(f"{m} = {'fmul' if fl else 'mul'} {lt} {v}, {w}")
                v = m
            if fl:
                # reassoc lets the backend add the lanes pairwise (a tree), as SIMD code does
                intr = self.vec_intr("vector.reduce.fadd", vt)
                self.decl(intr, el, f"{el}, {lt}")
                r = self.tmp()
                self.emit(f"{r} = call reassoc {el} @{intr}({el} -0.0, {lt} {v})")
                return r
            return self.vec_call("vector.reduce.add", vt, el, [(lt, v)])
        if name in ("reduce_min", "reduce_max"):
            mm = name[7:]
            k = ("f" + mm) if fl else (("s" if signed else "u") + mm)
            return self.vec_call(f"vector.reduce.{k}", vt, el, [(lt, v)])
        if name in ("min", "max", "clamp"):
            def mm(kind, x, y):
                if fl:
                    return self.vec_call(f"{kind}num", vt, lt, [(lt, x), (lt, y)])
                return self.vec_call(("s" if signed else "u") + kind, vt, lt, [(lt, x), (lt, y)])
            if name == "clamp":
                lo = self.gen_borrow(args[0])
                hi = self.gen_borrow(args[1])
                return mm("min", mm("max", v, lo), hi)
            return mm(name, v, self.gen_borrow(args[0]))
        if name == "abs":
            if fl:
                return self.vec_call("fabs", vt, lt, [(lt, v)])
            if not signed:
                return v
            return self.vec_call("abs", vt, lt, [(lt, v), ("i1", "false")])
        if name in ("sqrt", "floor", "ceil", "round"):
            return self.vec_call({"round": "roundeven"}.get(name, name), vt, lt, [(lt, v)])
        if name == "fma":
            x = self.gen_borrow(args[0])
            y = self.gen_borrow(args[1])
            return self.vec_call("fma", vt, lt, [(lt, v), (lt, x), (lt, y)])
        if name == "with":
            i = self.gen_borrow(args[0])
            self.bounds_check(i, str(vt.n), e.span)
            x = self.gen_expr(args[1])
            r = self.tmp()
            self.emit(f"{r} = insertelement {lt} {v}, {el} {x}, i64 {i}")
            return r
        if name == "lanes":
            self.list_type()
            out = self.rt("soar_list_new", "ptr", ["i64", "ptr", "i64"], [str(vt.elem.bits // 8), "null", str(vt.n)])
            for i in range(vt.n):
                x = self.tmp()
                self.emit(f"{x} = extractelement {lt} {v}, i64 {i}")
                p = self.spill(vt.elem, x)
                self.rt("soar_list_push", "void", ["ptr", "ptr"], [out, p])
            return out
        raise CodegenError(f"internal: vector builtin {b}")

    def concat_parts(self, e):
        """Operands of a chain of string `+`, with `str(x)` unwrapped to x."""
        if (isinstance(e, A.Binary) and e.op == "+" and getattr(e, "method", None) is None
                and resolve(self.ty(e)) is STR):
            return self.concat_parts(e.left) + self.concat_parts(e.right)
        if (isinstance(e, A.Call) and getattr(e, "ckind", None) == "builtin"
                and getattr(e, "bname", None) == "str" and len(e.cargs) == 1):
            return [e.cargs[0]]
        if isinstance(e, A.Interp):
            return list(e.parts)
        return [e]

    def is_str_expr(self, p):
        return not isinstance(p, str) and resolve(self.ty(p)) is STR

    def binop_values(self, e, a, b, lt_t, rt_t):
        op = e.op
        t = resolve(lt_t)
        lt = self.lt(t)
        r = self.tmp()
        if op in ("==", "!=", "<", ">", "<=", ">="):
            return self.compare(op, t, a, b, e.span)
        if t is STR and op == "+":
            return self.rt("soar_str_concat", "ptr", ["ptr", "ptr"], [a, b])
        if isinstance(t, ListT) and op == "+":
            return self.rt("soar_list_concat", "ptr", ["ptr", "ptr", "ptr"], [a, b, self.retain_fn_ref(t.elem)])
        if isinstance(t, SetT):
            raise CodegenError(f"set operator `{op}` is not implemented yet", e.span)
        if isinstance(t, PtrT):
            pt = resolve(t.pointee)
            plt = "i8" if pt is VOID else self.lt(pt)
            idx = b
            if op == "-":
                n = self.tmp()
                self.emit(f"{n} = sub i64 0, {b}")
                idx = n
            self.emit(f"{r} = getelementptr {plt}, ptr {a}, i64 {idx}")
            return r
        if t is BOOL:
            m = {"&": "and", "|": "or", "^": "xor"}[op]
            self.emit(f"{r} = {m} i1 {a}, {b}")
            return r
        is_f = isinstance(t, Prim) and t.is_float
        signed = isinstance(t, Prim) and t.kind == "int"
        if op == "**":
            if is_f:
                intr = f"llvm.pow.{'f32' if t.bits == 32 else 'f64'}"
                self.decl(intr, lt, f"{lt}, {lt}")
                self.emit(f"{r} = call {lt} @{intr}({lt} {a}, {lt} {b})")
                return r
            a64 = self.num_convert(a, t, INT)
            b64 = self.num_convert(b, t, INT)
            p = self.rt("soar_ipow", "i64", ["i64", "i64", "ptr"], [a64, b64, self.loc(e.span)])
            return self.num_convert(p, INT, t)
        if is_f:
            m = {"+": "fadd", "-": "fsub", "*": "fmul", "/": "fdiv", "%": "frem"}[op]
            self.emit(f"{r} = {m} {lt} {a}, {b}")
            return r
        if op in ("+", "-", "*"):
            m = {"+": "add", "-": "sub", "*": "mul"}[op]
            if self.debug:
                return self.checked_arith(m, lt, a, b, t, e.span)
            self.emit(f"{r} = {m} {lt} {a}, {b}")
            return r
        if op in ("/", "%"):
            z = self.tmp()
            self.emit(f"{z} = icmp eq {lt} {b}, 0")
            bad, ok = self.label("dz"), self.label("dok")
            self.emit(f"br i1 {z}, label %{bad}, label %{ok}, !prof !{self.weights()}")
            self.f.term = True
            self.block(bad)
            self.rt("soar_panic_div", "void", ["ptr"], [self.loc(e.span)])
            self.emit("unreachable")
            self.f.term = True
            self.block(ok)
            if signed:
                # INT_MIN / -1 overflows (and traps on x86): make it defined
                m1 = self.tmp()
                self.emit(f"{m1} = icmp eq {lt} {b}, -1")
                safe_b = self.tmp()
                self.emit(f"{safe_b} = select i1 {m1}, {lt} 1, {lt} {b}")
                q = self.tmp()
                self.emit(f"{q} = {'sdiv' if op == '/' else 'srem'} {lt} {a}, {safe_b}")
                if op == "/":
                    neg = self.tmp()
                    self.emit(f"{neg} = sub {lt} 0, {a}")
                    self.emit(f"{r} = select i1 {m1}, {lt} {neg}, {lt} {q}")
                else:
                    self.emit(f"{r} = select i1 {m1}, {lt} 0, {lt} {q}")
                return r
            self.emit(f"{r} = {'udiv' if op == '/' else 'urem'} {lt} {a}, {b}")
            return r
        if op in ("&", "|", "^"):
            m = {"&": "and", "|": "or", "^": "xor"}[op]
            self.emit(f"{r} = {m} {lt} {a}, {b}")
            return r
        if op in ("<<", ">>"):
            bits = t.bits
            mb = self.tmp()
            self.emit(f"{mb} = and {lt} {b}, {bits - 1}")
            if op == "<<":
                self.emit(f"{r} = shl {lt} {a}, {mb}")
            else:
                self.emit(f"{r} = {'ashr' if signed else 'lshr'} {lt} {a}, {mb}")
            return r
        raise CodegenError(f"internal: binary {op} on {t}")

    def str_eq_const(self, a, data):
        """a == a constant string of at most 16 bytes, without a call: the length, then the
        bytes as up to four integers (compared with the constant's bytes, little-endian)."""
        n = len(data)
        ln = self.load("i64", self.gep("{ i64, ptr, i64 }", a, 0, 2))
        ok = self.tmp()
        self.emit(f"{ok} = icmp eq i64 {ln}, {n}")
        if n == 0:
            return ok
        res = self.alloca("i1")
        self.store("i1", "false", res)
        cmpb, done = self.label("se"), self.label("sd")
        self.cbr(ok, cmpb, done)
        self.block(cmpb)
        acc = None
        off = 0
        for w in (8, 4, 2, 1):
            while n - off >= w:
                p = self.tmp()
                self.emit(f"{p} = getelementptr inbounds i8, ptr {a}, i64 {24 + off}")
                x = self.tmp()
                self.emit(f"{x} = load i{w * 8}, ptr {p}, align 1")
                c = int.from_bytes(data[off:off + w], "little", signed=True)
                d = self.tmp()
                self.emit(f"{d} = xor i{w * 8} {x}, {c}")
                if w < 8:
                    z = self.tmp()
                    self.emit(f"{z} = zext i{w * 8} {d} to i64")
                    d = z
                if acc is None:
                    acc = d
                else:
                    o = self.tmp()
                    self.emit(f"{o} = or i64 {acc}, {d}")
                    acc = o
                off += w
        e = self.tmp()
        self.emit(f"{e} = icmp eq i64 {acc}, 0")
        self.store("i1", e, res)
        self.br(done)
        self.block(done)
        return self.load("i1", res)

    def compare(self, op, t, a, b, span=None):
        t = resolve(t)
        lt = self.lt(t)
        r = self.tmp()
        if isinstance(t, Prim) and t.is_float:
            m = {"==": "oeq", "!=": "une", "<": "olt", ">": "ogt", "<=": "ole", ">=": "oge"}[op]
            self.emit(f"{r} = fcmp {m} {lt} {a}, {b}")
            return r
        if isinstance(t, Prim) or (is_enum(t) and not t.info.has_payload) or isinstance(t, PtrT) or is_object(t):
            signed = isinstance(t, Prim) and t.kind == "int" or is_enum(t)
            if t is CHAR:
                signed = False
            pre = "s" if signed else "u"
            m = {"==": "eq", "!=": "ne", "<": f"{pre}lt", ">": f"{pre}gt", "<=": f"{pre}le", ">=": f"{pre}ge"}[op]
            self.emit(f"{r} = icmp {m} {lt} {a}, {b}")
            return r
        if t is STR:
            if op in ("==", "!="):
                if b in self.string_of and len(self.string_of[b].encode("utf-8")) <= 16:
                    eq = self.str_eq_const(a, self.string_of[b].encode("utf-8"))
                elif a in self.string_of and len(self.string_of[a].encode("utf-8")) <= 16:
                    eq = self.str_eq_const(b, self.string_of[a].encode("utf-8"))
                else:
                    eq = self.rt("soar_str_eq", "i1", ["ptr", "ptr"], [a, b])
                if op == "==":
                    return eq
                self.emit(f"{r} = xor i1 {eq}, true")
                return r
            c = self.rt("soar_str_cmp", "i64", ["ptr", "ptr"], [a, b])
            m = {"<": "slt", ">": "sgt", "<=": "sle", ">=": "sge"}[op]
            self.emit(f"{r} = icmp {m} i64 {c}, 0")
            return r
        if op in ("==", "!="):
            eq = self.eq_values(t, a, b)
            if op == "==":
                return eq
            self.emit(f"{r} = xor i1 {eq}, true")
            return r
        raise CodegenError(f"internal: compare {op} on {t}")

    def eq_values(self, t, a, b):
        t = resolve(t)
        if isinstance(t, Prim) or t is STR or (is_enum(t) and not t.info.has_payload) or isinstance(t, PtrT) \
                or is_object(t):
            return self.compare("==", t, a, b)
        return self.call("i1", self.helper_eq(t), [(self.lt(t), a), (self.lt(t), b)])

    def helper_eq(self, t):
        t = zonk(t)
        key = ("eq", t.key())
        if key in self.helpers:
            return self.helpers[key]
        name = f"@\"eq.{t}\""
        self.helpers[key] = name
        lt = self.lt(t)
        with self.new_fn(None, "i1"):
            res = "true"
            if isinstance(t, TupleT) or is_shape(t):
                fts = t.elems if isinstance(t, TupleT) else [f[1] for f in t.fields]
                acc = "true"
                for i, ft in enumerate(fts):
                    x = self.extract(lt, "%a", i)
                    y = self.extract(lt, "%b", i)
                    c = self.eq_values(ft, x, y)
                    t2 = self.tmp()
                    self.emit(f"{t2} = and i1 {acc}, {c}")
                    acc = t2
                res = acc
            elif isinstance(t, OptT):
                fa = self.opt_has(t, "%a")
                fb = self.opt_has(t, "%b")
                same = self.tmp()
                self.emit(f"{same} = icmp eq i1 {fa}, {fb}")
                both, done = self.label("both"), self.label("done")
                r = self.alloca("i1")
                self.store("i1", same, r)
                c = self.tmp()
                self.emit(f"{c} = and i1 {same}, {fa}")
                self.cbr(c, both, done)
                self.block(both)
                x = self.opt_value(t, "%a")
                y = self.opt_value(t, "%b")
                self.store("i1", self.eq_values(t.inner, x, y), r)
                self.br(done)
                self.block(done)
                res = self.load("i1", r)
            elif isinstance(t, (ListT, ArrayT, ViewT)):
                et = zonk(t.elem)
                elt = self.lt(et)
                if isinstance(t, ListT):
                    self.list_type()
                    na = self.load("i64", self.gep("%SoarList", "%a", 0, 2))
                    nb = self.load("i64", self.gep("%SoarList", "%b", 0, 2))
                    da = self.load("ptr", self.gep("%SoarList", "%a", 0, 5))
                    db = self.load("ptr", self.gep("%SoarList", "%b", 0, 5))
                elif isinstance(t, ViewT):
                    na = self.extract(lt, "%a", 1)
                    nb = self.extract(lt, "%b", 1)
                    da = self.extract(lt, "%a", 0)
                    db = self.extract(lt, "%b", 0)
                else:
                    na = nb = str(t.n)
                    da = self.spill(t, "%a")
                    db = self.spill(t, "%b")
                r = self.alloca("i1")
                same = self.tmp()
                self.emit(f"{same} = icmp eq i64 {na}, {nb}")
                self.store("i1", same, r)
                i = self.alloca("i64")
                self.store("i64", "0", i)
                head, body, nxt, done = self.label("h"), self.label("b"), self.label("n"), self.label("d")
                self.cbr(same, head, done)
                self.block(head)
                iv = self.load("i64", i)
                c = self.tmp()
                self.emit(f"{c} = icmp slt i64 {iv}, {na}")
                self.cbr(c, body, done)
                self.block(body)
                x = self.load(elt, self.gep(elt, da, f"i64 {iv}"))
                y = self.load(elt, self.gep(elt, db, f"i64 {iv}"))
                eq = self.eq_values(et, x, y)
                self.store("i1", eq, r)
                self.cbr(eq, nxt, done)
                self.block(nxt)
                n2 = self.tmp()
                self.emit(f"{n2} = add i64 {iv}, 1")
                self.store("i64", n2, i)
                self.br(head)
                self.block(done)
                res = self.load("i1", r)
            elif is_enum(t) or isinstance(t, UnionT):
                pa = self.spill(t, "%a")
                pb = self.spill(t, "%b")
                ta = self.load("i32", self.gep(lt, pa, 0, 0))
                tb = self.load("i32", self.gep(lt, pb, 0, 0))
                same = self.tmp()
                self.emit(f"{same} = icmp eq i32 {ta}, {tb}")
                r = self.alloca("i1")
                self.store("i1", same, r)
                variants = t.info.variant_fields if is_enum(t) else [[("v", o)] for o in t.options]
                cases = [(i, flds, self.label("c")) for i, flds in enumerate(variants) if flds]
                chk, done = self.label("chk"), self.label("done")
                self.cbr(same, chk, done)
                self.block(chk)
                if cases:
                    sw = " ".join(f"i32 {i}, label %{l}" for i, _, l in cases)
                    self.emit(f"switch i32 {ta}, label %{done} [ {sw} ]")
                    self.f.term = True
                    for i, flds, l in cases:
                        self.block(l)
                        vs = self.layout.variant_struct(flds)
                        acc = "true"
                        for j, (_, ft) in enumerate(flds):
                            x = self.load(self.lt(ft), self.gep(vs, self.gep(lt, pa, 0, 1), 0, j))
                            y = self.load(self.lt(ft), self.gep(vs, self.gep(lt, pb, 0, 1), 0, j))
                            c = self.eq_values(ft, x, y)
                            t2 = self.tmp()
                            self.emit(f"{t2} = and i1 {acc}, {c}")
                            acc = t2
                        self.store("i1", acc, r)
                        self.br(done)
                self.br(done)
                self.block(done)
                res = self.load("i1", r)
            elif isinstance(t, (MapT, SetT)):
                # same size, and every key of a is in b (with an equal value, for maps)
                hdr = "{ i64, ptr, i64 }"
                na = self.load("i64", self.gep(hdr, "%a", 0, 2))
                nb = self.load("i64", self.gep(hdr, "%b", 0, 2))
                r = self.alloca("i1")
                same = self.tmp()
                self.emit(f"{same} = icmp eq i64 {na}, {nb}")
                self.store("i1", same, r)
                i = self.alloca("i64")
                head, body, chkv, nxt, fail_, done = (self.label("h"), self.label("b"), self.label("v"),
                                                     self.label("n"), self.label("f"), self.label("d"))
                start = self.label("s")
                self.cbr(same, start, done)
                self.block(start)
                self.store("i64", self.rt("soar_map_next", "i64", ["ptr", "i64"], ["%a", "0"]), i)
                self.br(head)
                self.block(head)
                iv = self.load("i64", i)
                c = self.tmp()
                self.emit(f"{c} = icmp sge i64 {iv}, 0")
                self.cbr(c, body, done)
                self.block(body)
                kp = self.rt("soar_map_key_at", "ptr", ["ptr", "i64"], ["%a", iv])
                vb = self.rt("soar_map_get", "ptr", ["ptr", "ptr"], ["%b", kp])
                missing = self.tmp()
                self.emit(f"{missing} = icmp eq ptr {vb}, null")
                self.cbr(missing, fail_, chkv)
                self.block(chkv)
                if isinstance(t, MapT):
                    vt = zonk(t.v)
                    va = self.rt("soar_map_val_at", "ptr", ["ptr", "i64"], ["%a", iv])
                    eq = self.eq_values(vt, self.load(self.lt(vt), va), self.load(self.lt(vt), vb))
                    self.cbr(eq, nxt, fail_)
                else:
                    self.br(nxt)
                self.block(nxt)
                n2 = self.tmp()
                self.emit(f"{n2} = add i64 {iv}, 1")
                self.store("i64", self.rt("soar_map_next", "i64", ["ptr", "i64"], ["%a", n2]), i)
                self.br(head)
                self.block(fail_)
                self.store("i1", "false", r)
                self.br(done)
                self.block(done)
                res = self.load("i1", r)
            elif isinstance(t, NominalT) and t.info.kind == "trait":
                x = self.extract(lt, "%a", 0)
                y = self.extract(lt, "%b", 0)
                res = self.compare("==", PtrT(VOID), x, y)
            else:
                res = "false"
            self.ret(f"ret i1 {res}")
            self.finish_helper(f"define internal i1 {name}({lt} %a, {lt} %b)")
        return name

    def gen_logic(self, e):
        a = self.gen_expr(e.left)
        self.flush_temps_branch()
        res = self.alloca("i1")
        self.store("i1", a, res)
        rhs, done = self.label("lr"), self.label("ld")
        if e.op == "and":
            self.cbr(a, rhs, done)
        else:
            self.cbr(a, done, rhs)
        self.block(rhs)
        with self.temp_level():
            b = self.gen_expr(e.right)
        self.store("i1", b, res)
        self.br(done)
        self.block(done)
        return self.load("i1", res)

    def flush_temps_branch(self):
        pass

    def gen_coalesce(self, e):
        t = self.ty(e)
        lt_t = self.ty(e.left)
        a = self.gen_expr(e.left)
        flag = self.opt_has(lt_t, a)
        res = self.alloca(self.lt(t))
        yes, no, done = self.label("cy"), self.label("cn"), self.label("cd")
        self.cbr(flag, yes, no)
        self.block(yes)
        if isinstance(resolve(t), OptT):
            self.store(self.lt(t), a, res)
        else:
            inner = self.opt_value(lt_t, a)
            self.store(self.lt(t), inner, res)
        self.br(done)
        self.block(no)
        with self.temp_level():
            b = self.gen_expr(e.right)
        self.store(self.lt(t), b, res)
        self.br(done)
        self.block(done)
        return self.load(self.lt(t), res)

    def gen_in(self, e):
        rt_t = resolve(self.ty(e.right))
        coll = self.gen_borrow(e.right)
        x = self.gen_borrow(e.left)
        if isinstance(rt_t, ListT):
            idx = self.call("i64", self.helper_index_of(rt_t.elem), [("ptr", coll), (self.lt(rt_t.elem), x)])
            c = self.tmp()
            self.emit(f"{c} = icmp sge i64 {idx}, 0")
            return c
        if isinstance(rt_t, (SetT, MapT)):
            kt = rt_t.elem if isinstance(rt_t, SetT) else rt_t.k
            kp = self.spill(kt, x)
            p = self.rt("soar_map_get", "ptr", ["ptr", "ptr"], [coll, kp])
            c = self.tmp()
            self.emit(f"{c} = icmp ne ptr {p}, null")
            return c
        if isinstance(rt_t, RangeT):
            lt = self.lt(rt_t)
            et = zonk(rt_t.elem)
            elt = self.lt(et)
            lo = self.extract(lt, coll, 0)
            hi = self.extract(lt, coll, 1)
            a, b, c = self.tmp(), self.tmp(), self.tmp()
            s = "u" if et is CHAR or (isinstance(et, Prim) and et.kind == "uint") else "s"
            self.emit(f"{a} = icmp {s}ge {elt} {x}, {lo}")
            self.emit(f"{b} = icmp {s}lt {elt} {x}, {hi}")
            self.emit(f"{c} = and i1 {a}, {b}")
            return c
        if rt_t is STR:
            lt_t = resolve(self.ty(e.left))
            if lt_t is CHAR:
                return self.rt("soar_str_contains_char", "i1", ["ptr", "i32"], [coll, x])
            return self.rt("soar_str_contains", "i1", ["ptr", "ptr"], [coll, x])
        if isinstance(rt_t, ArrayT):
            p = self.spill(rt_t, coll)
            res = self.alloca("i1")
            self.store("i1", "false", res)
            for i in range(rt_t.n):
                v = self.load(self.lt(rt_t.elem), self.gep(self.lt(rt_t), p, 0, i))
                c = self.eq_values(rt_t.elem, v, x)
                r0 = self.load("i1", res)
                r1 = self.tmp()
                self.emit(f"{r1} = or i1 {r0}, {c}")
                self.store("i1", r1, res)
            return self.load("i1", res)
        raise CodegenError(f"internal: `in` on {rt_t}")

    def helper_index_of(self, et):
        et = zonk(et)
        key = ("indexof", et.key())
        if key in self.helpers:
            return self.helpers[key]
        name = f"@\"indexof.{et}\""
        self.helpers[key] = name
        elt = self.lt(et)
        with self.new_fn(None, "i64"):
            self.list_type()
            n = self.load("i64", self.gep("%SoarList", "%l", 0, 2))
            data = self.load("ptr", self.gep("%SoarList", "%l", 0, 5))
            i = self.alloca("i64")
            self.store("i64", "0", i)
            head, body, nxt, found, done = (self.label(x) for x in ("h", "b", "n", "f", "d"))
            self.br(head)
            self.block(head)
            iv = self.load("i64", i)
            c = self.tmp()
            self.emit(f"{c} = icmp slt i64 {iv}, {n}")
            self.cbr(c, body, done)
            self.block(body)
            v = self.load(elt, self.gep(elt, data, f"i64 {iv}"))
            eq = self.eq_values(et, v, "%x")
            self.cbr(eq, found, nxt)
            self.block(found)
            self.ret(f"ret i64 {iv}")
            self.block(nxt)
            n2 = self.tmp()
            self.emit(f"{n2} = add i64 {iv}, 1")
            self.store("i64", n2, i)
            self.br(head)
            self.block(done)
            self.ret("ret i64 -1")
            self.finish_helper(f"define internal i64 {name}(ptr %l, {elt} %x)")
        return name

    def gen_overloaded(self, e):
        fi = e.method
        swap = getattr(e, "swap", False)
        recv_e, arg_e = (e.right, e.left) if swap else (e.left, e.right)
        if getattr(e, "free_op", False):
            a = self.gen_borrow(recv_e)
            b = self.gen_borrow(arg_e)
            ret_lt, ps = self.fn_sig(fi)
            r = self.call(ret_lt, self.fn_name(fi), [(ps[0][0], a), (ps[1][0], b)])
            if self.may_fail(fi):
                self.err_check()
        else:
            r = self.call_method_values(fi, recv_e, [arg_e])
        if getattr(e, "negate", False):
            n = self.tmp()
            self.emit(f"{n} = xor i1 {r}, true")
            return n
        return r

    def call_method_values(self, fi, recv_e, arg_es):
        rt = resolve(self.ty(recv_e))
        recv = self.method_recv(recv_e, rt)
        ret_lt, ps = self.fn_sig(fi)
        args = [("ptr", recv)]
        for (plt, _), a in zip(ps[1:], arg_es):
            args.append((plt, self.gen_borrow(a)))
        r = self.call(ret_lt, self.fn_name(fi), args)
        if self.may_fail(fi):
            self.err_check()
        return r

    def method_recv(self, recv_e, rt):
        if is_shape(rt) or is_enum(rt):
            if self.is_addressable(recv_e):
                return self.gen_addr(recv_e)
            v = self.gen_borrow(recv_e)
            return self.spill(rt, v)
        return self.gen_borrow(recv_e)

    # ---------------------------------------------------------------- calls
    def g_Call(self, e):
        k = getattr(e, "ckind", None)
        if k in ("fn", "foreign"):
            return self.gen_direct_call(e, e.fn, None)
        if k == "method":
            return self.gen_direct_call(e, e.fn, e.recv)
        if k == "vmethod":
            return self.gen_virtual_call(e)
        if k == "tmethod":
            return self.gen_trait_call(e)
        if k == "closure":
            return self.gen_closure_call(e)
        if k == "builtin":
            return self.gen_builtin(e)
        if k == "prop_call":
            return self.gen_prop(e.recv, e.bname)
        if k == "ctor":
            return self.gen_ctor(e)
        if k == "variant":
            return self.gen_variant(e)
        raise CodegenError(f"internal: call kind {k}")

    def gen_args(self, fi, cargs, refs, params_lt):
        args = []
        has_ref = any(refs)
        saved = getattr(self, "_no_borrow", False)
        if has_ref:
            self._no_borrow = True
        try:
            for i, a in enumerate(cargs):
                plt = params_lt[i] if i < len(params_lt) else None
                if i < len(refs) and refs[i]:
                    args.append(("ptr", self.gen_addr(a)))
                    continue
                if isinstance(a, A.Deref) and not has_ref:
                    # a value read through a raw pointer and passed straight to a call is
                    # passed borrowed: inside `unsafe`, keeping it valid is the program's job
                    v = self.load(self.lt(self.ty(a)), self.gen_borrow(a.expr))
                else:
                    v = self.gen_borrow(a)
                at = self.ty(a)
                lt = self.lt(at) if plt is None else plt
                if at is CSTR or (fi is not None and fi.foreign and resolve(at) is STR and plt == "ptr"):
                    pass
                if plt is None:
                    # C variadic promotion
                    r = resolve(at)
                    if isinstance(r, Prim) and r.is_int and r.bits < 32:
                        v = self.num_convert(v, r, I32)
                        lt = "i32"
                    elif r is BOOL:
                        v = self.num_convert(v, r, I32)
                        lt = "i32"
                    elif isinstance(r, Prim) and r.is_float and r.bits == 32:
                        v = self.num_convert(v, r, FLOAT)
                        lt = "double"
                args.append((lt, v))
        finally:
            self._no_borrow = saved
        return args

    # `sort` on a list of numbers: a runtime routine with branch-free partitioning
    SORT_INTRINSICS = {"int": "i64", "i64": "i64", "i32": "i32", "i16": "i16", "i8": "i8", "u64": "u64",
                       "u32": "u32", "u16": "u16", "u8": "u8", "byte": "u8", "float": "f64", "f64": "f64",
                       "f32": "f32"}

    def sort_intrinsic(self, e, fi):
        if not (fi.name == "sort" and fi.module is not None and fi.module.name == "prelude"
                and len(fi.params) == 1 and not self.opts.get("freestanding")):
            return None
        lt_ = resolve(fi.params[0].ty)
        if not isinstance(lt_, ListT):
            return None
        el = resolve(lt_.elem)
        suffix = self.SORT_INTRINSICS.get(str(el)) if isinstance(el, Prim) else None
        if suffix is None:
            return None
        args = self.gen_args(fi, e.cargs, e.refs, ["ptr"])
        self.list_type()
        self.rt(f"soar_sort_{suffix}", "void", ["ptr"], [args[0][1]])
        return True

    def gen_direct_call(self, e, fi, recv):
        if recv is None and self.sort_intrinsic(e, fi):
            return None
        ret_lt, ps = self.fn_sig(fi)
        if fi.foreign:
            ret_lt = self.lt(fi.ret)
            ps = [("ptr" if p.is_ref else self.lt(p.ty), f"%p{i}") for i, p in enumerate(fi.params)]
            plts = [t for t, _ in ps]
            args = self.gen_args(fi, e.cargs, e.refs, plts)
            # C wants bools and small integers extended to a full register (signext/zeroext)
            exts = ["" if p.is_ref else self.c_ext(p.ty) for p in fi.params]
            xplts = [f"{t} {x}" if x else t for t, x in zip(plts, exts)]
            rx = self.c_ext(fi.ret) if ret_lt != "void" else ""
            rx = rx + " " if rx else ""
            sig_params = ", ".join(xplts) + (", ..." if fi.c_variadic else "")
            if fi.cname not in self.decls:
                self.decls[fi.cname] = f"declare {rx}{ret_lt} @{fi.cname}({sig_params})"
            a = ", ".join(f"{t} {x} {v}" if x else f"{t} {v}"
                          for (t, v), x in zip(args, exts + [""] * (len(args) - len(exts))))
            if fi.c_variadic:
                callee = f"({sig_params}) @{fi.cname}"
            else:
                callee = f"@{fi.cname}"
            if ret_lt == "void":
                self.emit(f"call void {callee}({a})")
                r = None
            else:
                r = self.tmp()
                self.emit(f"{r} = call {rx}{ret_lt} {callee}({a})")
            if self.may_fail(fi):
                self.err_check(drop=(fi.ret, r) if r is not None and self.needs_drop(fi.ret) else None)
            return r
        args = []
        offset = 0
        if self.has_me(fi):
            rt = resolve(self.ty(recv)) if recv is not None else fi.owner
            args.append(("ptr", self.method_recv(recv, rt)))
            offset = 1
        plts = [t for t, _ in ps[offset:]]
        args += self.gen_args(fi, e.cargs, e.refs, plts)
        r = self.call(ret_lt, self.fn_name(fi), args)
        if self.may_fail(fi):
            self.err_check()
        if resolve(fi.ret) is NEVER:
            self.emit("unreachable")
            self.f.term = True
        return r

    def gen_virtual_call(self, e):
        fi = e.fn
        nt = resolve(self.ty(e.recv))
        recv = self.gen_borrow(e.recv)
        slot = self.vtable_slot(nt, e.callee.name if isinstance(e.callee, A.Member) else e.callee.name)
        ret_lt, ps = self.fn_sig(fi)
        args = [("ptr", recv)] + self.gen_args(fi, e.cargs, e.refs, [t for t, _ in ps[1:]])
        vt = self.load("ptr", self.gep("{ i64, ptr, ptr }", recv, 0, 2))
        fp = self.gep("{ i64, ptr, ptr, [0 x ptr] }", vt, 0, 3, slot)
        fn = self.load("ptr", fp)
        r = self.call(ret_lt, fn, args)
        self.err_check()
        return r

    def gen_trait_call(self, e):
        tt = resolve(self.ty(e.recv))
        tv = self.gen_borrow(e.recv)
        obj = self.extract("{ ptr, ptr }", tv, 0)
        it = self.extract("{ ptr, ptr }", tv, 1)
        reqs = self.checker.trait_requirements(tt)
        name, decl, owner_tr = reqs[e.slot]
        ret_t = self.checker.resolve_type(decl.ret, dict(owner_tr.subst), decl.module) if decl.ret else VOID
        ret_lt = self.lt(ret_t)
        plts = ["ptr" if p.is_ref else self.lt(self.checker.resolve_type(p.type, dict(owner_tr.subst), decl.module))
                for p in decl.params]
        args = [("ptr", obj)] + self.gen_args(None, e.cargs, e.refs, plts)
        fp = self.gep("[0 x ptr]", it, 0, e.slot)
        fn = self.load("ptr", fp)
        r = self.call(ret_lt, fn, args)
        self.err_check()
        return r

    def gen_closure_call(self, e):
        ft = resolve(self.ty(e.callee))
        clo = self.gen_borrow(e.callee)
        fn = self.extract("{ ptr, ptr }", clo, 0)
        env = self.extract("{ ptr, ptr }", clo, 1)
        plts = [self.lt(p) for p in ft.params]
        args = [("ptr", env)] + self.gen_args(None, e.cargs, e.refs, plts)
        ret_lt = self.lt(ft.ret)
        r = self.call(ret_lt, fn, args)
        self.err_check()
        if resolve(ft.ret) is NEVER:
            self.emit("unreachable")
            self.f.term = True
        return r

    # ---------------------------------------------------------------- objects
    def new_object(self, nt, given, pre=None):
        """Allocate and initialise an object; `given` maps field index -> owned value."""
        st = self.layout.object_struct(nt)
        size = self.sizeof(st)
        drop = self.object_drop_fn(nt)
        if pre:
            pre()
        p = self.rt("soar_alloc", "ptr", ["i64", "ptr"], [size, drop])
        if self.layout.has_vtable(nt):
            self.store("ptr", self.vtable_ref(nt), self.gep(st, p, 0, 2))
        for i, f in enumerate(nt.fields):
            if i in given:
                v = given[i]
            elif f[2] is not None:
                with self.temp_level():
                    v = self.gen_expr(f[2])
            else:
                continue
            self.store(self.lt(f[1]), v, self.gep(st, p, 0, self.layout.field_base(nt) + i))
        return p

    def gen_ctor(self, e):
        nt = resolve(self.ty(e))
        self.checker.ensure_fields(nt)
        if nt.info.kind == "object":
            given = {}
            if e.init is None:
                for i, v in enumerate(e.field_vals):
                    if v is not None:
                        given[i] = self.gen_expr(v)
            p = self.new_object(nt, given)
            if e.init is not None:
                fi = e.init
                ret_lt, ps = self.fn_sig(fi)
                args = [("ptr", p)] + self.gen_args(fi, e.cargs, e.refs, [t for t, _ in ps[1:]])
                self.call("void", self.fn_name(fi), args)
                if self.may_fail(fi) and not self.f.no_err_checks:
                    e0 = self.load("ptr", "@soar_err")
                    c = self.tmp()
                    self.emit(f"{c} = icmp ne ptr {e0}, null")
                    bad, ok = self.label("initfail"), self.label("initok")
                    self.cbr(c, bad, ok)
                    self.block(bad)
                    # `init` failed: free the fields but do not run `drop()` on a half-built object
                    self.store("ptr", self.object_drop_fn(nt, user=False),
                               self.gep("{ i64, ptr, ptr }", p, 0, 1))
                    self.rt("soar_release", "void", ["ptr"], [p])
                    self.error_exit()
                    self.block(ok)
            return p
        # shape (value type)
        lt = self.lt(nt)
        if e.init is not None:
            a = self.alloca(lt)
            acc = self.shape_defaults(nt, {})
            self.store(lt, acc, a)
            fi = e.init
            ret_lt, ps = self.fn_sig(fi)
            args = [("ptr", a)] + self.gen_args(fi, e.cargs, e.refs, [t for t, _ in ps[1:]])
            self.call("void", self.fn_name(fi), args)
            if self.may_fail(fi):
                self.err_check()
            return self.load(lt, a)
        given = {}
        for i, v in enumerate(e.field_vals):
            if v is not None:
                given[i] = self.gen_expr(v)
        return self.shape_defaults(nt, given)

    def shape_defaults(self, nt, given):
        lt = self.lt(nt)
        acc = "zeroinitializer"
        for i, f in enumerate(nt.fields):
            if i in given:
                v = given[i]
            elif f[2] is not None:
                with self.temp_level():
                    v = self.gen_expr(f[2])
            else:
                continue
            acc = self.insert(lt, acc, self.lt(f[1]), v, i)
        return acc

    def object_drop_fn(self, nt, user=True):
        """Drop function for an object: runs the user's `drop()` (unless `user` is false,
        used when `init` failed) and then releases the fields.  A pending error is kept."""
        key = ("objdrop", nt.key(), user)
        if key in self.helpers:
            return self.helpers[key]
        name = f"@\"objdrop.{nt}{'' if user else '.nouser'}\""
        self.helpers[key] = name
        drop_fi = None
        if user:
            drop_fi = getattr(nt, "drop_fn", None)
            if drop_fi is None:
                self.checker.instantiate_drop(nt)
                drop_fi = getattr(nt, "drop_fn", None)
        with self.new_fn():
            st = self.layout.object_struct(nt)
            if drop_fi is not None:
                saved = self.rt("soar_take_error", "ptr", [], [])
                # keep the object alive while user code runs
                self.store("i64", "1", self.gep(st, "%p", 0, 0))
                self.call("void", self.fn_name(drop_fi), [("ptr", "%p")])
                self.rt("soar_discard_error", "void", [], [])
                self.rt("soar_set_error_obj", "void", ["ptr"], [saved])
            for i, f in enumerate(nt.fields):
                if self.needs_drop(f[1]):
                    self.drop_at(f[1], self.gep(st, "%p", 0, self.layout.field_base(nt) + i))
            self.ret("ret void")
            self.finish_helper(f"define {self.drop_linkage()}void {name}(ptr %p)")
        return name

    def gen_variant(self, e):
        nt = resolve(self.ty(e))
        lt = self.lt(nt)
        fields = nt.info.variants[e.vindex][2]
        a = self.alloca(lt)
        self.store(lt, "zeroinitializer", a)
        self.store("i32", str(e.vindex), self.gep(lt, a, 0, 0))
        pl = self.gep(lt, a, 0, 1)
        vs = self.layout.variant_struct(fields)
        for j, ((fname, ft), v) in enumerate(zip(fields, e.cargs)):
            val = self.gen_expr(v)
            self.store(self.lt(ft), val, self.gep(vs, pl, 0, j))
        return self.load(lt, a)

    # ---------------------------------------------------------------- vtables
    def vtable_slots(self, nt):
        chain = []
        c = nt
        while c is not None:
            chain.append(c)
            c = c.base
        slots = []
        for c in reversed(chain):
            names = sorted(self.checker.virtual.get(c.info.id, ()))
            for n in names:
                if n not in slots:
                    slots.append(n)
        return slots

    def vtable_slot(self, nt, name):
        slots = self.vtable_slots(nt)
        if name not in slots:
            raise CodegenError(f"internal: no vtable slot {name} for {nt}")
        return slots.index(name)

    def vtable_ref(self, nt):
        key = nt.key()
        if key not in self.vtables:
            self.vtables[key] = (f"@{qname('vt.' + str(nt))}", nt)
        return self.vtables[key][0]

    def gen_vtables(self):
        done = set()
        while True:
            pending = [(k, v) for k, v in self.vtables.items() if k not in done]
            if not pending:
                break
            for key, (name, nt) in pending:
                done.add(key)
                slots = self.vtable_slots(nt)
                parent = self.vtable_ref(nt.base) if nt.base is not None else "null"
                fns = []
                for s in slots:
                    fi = self.checker.vtable_impl(nt, s)
                    if fi is None:
                        fns.append("ptr null")
                        continue
                    if fi.id not in self.emitted:
                        self.emitted.add(fi.id)
                        self.gen_function(fi)
                    fns.append(f"ptr {self.fn_name(fi)}")
                nm = self.const_str(str(nt))
                arr = f"[{len(fns)} x ptr] [{', '.join(fns)}]" if fns else "[0 x ptr] zeroinitializer"
                self.globals.append(
                    f"{name} = internal constant {{ i64, ptr, ptr, [{len(fns)} x ptr] }} "
                    f"{{ i64 {nt.info.id}, ptr {parent}, ptr {nm}, {arr} }}")

    def itable_ref(self, cls, trait):
        key = (cls.key(), trait.key())
        if key not in self.itables:
            self.itables[key] = (f"@{qname('it.' + str(cls) + '.' + str(trait))}", cls, trait)
        return self.itables[key][0]

    def gen_itables(self):
        for key, (name, cls, trait) in list(self.itables.items()):
            entry = self.checker.trait_impls.get(key)
            impls = entry[2] if entry else []
            fns = []
            for fi in impls or []:
                if fi is None:
                    fns.append("ptr null")
                    continue
                if fi.id not in self.emitted:
                    self.emitted.add(fi.id)
                    self.gen_function(fi)
                fns.append(f"ptr {self.fn_name(fi)}")
            arr = f"[{len(fns)} x ptr] [{', '.join(fns)}]" if fns else "[0 x ptr] zeroinitializer"
            self.globals.append(f"{name} = internal constant {arr}")

    def to_trait(self, obj, cls, trait):
        it = self.itable_ref(cls, trait)
        v = self.insert("{ ptr, ptr }", "undef", "ptr", obj, 0)
        return self.insert("{ ptr, ptr }", v, "ptr", it, 1)

    # ---------------------------------------------------------------- lambdas
    def g_Lambda(self, e):
        return self.gen_lambda(e)

    def gen_lambda(self, e):
        fi = e.fn
        if fi.id not in self.emitted:
            self.emitted.add(fi.id)
            saved = self.f
            self.gen_function(fi)
            self.f = saved
        fname = self.fn_name(fi)
        n = len(fi.captures)
        if n == 0:
            env = "null"
        else:
            et = self.env_type(n)
            size = self.sizeof(et)
            env = self.rt("soar_alloc", "ptr", ["i64", "ptr"], [size, self.env_drop_fn(n)])
            for k, v in enumerate(fi.captures):
                bp = self.box_ptr_of(v)
                self.rt("soar_retain", "void", ["ptr"], [bp])
                self.store("ptr", bp, self.gep(et, env, 0, 2 + k))
        c = self.insert("{ ptr, ptr }", "undef", "ptr", fname, 0)
        return self.insert("{ ptr, ptr }", c, "ptr", env, 1)

    def box_ptr_of(self, v):
        mode, p = self.f.slots[v.id]
        if mode == "box":
            return self.load("ptr", p)
        if mode == "env":
            et = self.env_type(len(self.f.fi.captures))
            return self.load("ptr", self.gep(et, self.f.env, 0, 2 + p))
        raise CodegenError(f"internal: captured variable `{v.name}` is not boxed ({mode})")

    def env_drop_fn(self, n):
        key = ("envdrop", n)
        if key in self.helpers:
            return self.helpers[key]
        name = f"@\"envdrop.{n}\""
        self.helpers[key] = name
        with self.new_fn():
            et = self.env_type(n)
            for k in range(n):
                b = self.load("ptr", self.gep(et, "%p", 0, 2 + k))
                self.rt("soar_release", "void", ["ptr"], [b])
            self.ret("ret void")
            self.finish_helper(f"define {self.drop_linkage()}void {name}(ptr %p)")
        return name

    # ---------------------------------------------------------------- members
    def g_Member(self, e):
        k = getattr(e, "mkind", None)
        t = self.ty(e)
        if k == "field":
            ot = e.owner_type
            if ot.info.kind == "object":
                obj = self.gen_place(e.obj)
                p = self.gep(self.layout.object_struct(ot), obj, 0, self.layout.field_base(ot) + e.index)
                v = self.load(self.lt(t), p)
                self.retain(t, v)
                return v
            if self.is_addressable(e.obj):
                p = self.gen_read_addr(e)
                v = self.load(self.lt(t), p)
                self.retain(t, v)
                return v
            sv = self.gen_borrow(e.obj)
            v = self.extract(self.lt(ot), sv, e.index)
            self.retain(t, v)
            return v
        if k == "tuple":
            tt = resolve(self.ty(e.obj))
            if self.is_addressable(e.obj):
                p = self.gen_addr(e)
                v = self.load(self.lt(t), p)
            else:
                tv = self.gen_borrow(e.obj)
                v = self.extract(self.lt(tt), tv, e.index)
            self.retain(t, v)
            return v
        if k == "prop":
            return self.gen_prop(e.obj, e.prop)
        if k == "enum":
            return self.enum_const(e.etype, e.vindex)
        if k == "const":
            if isinstance(e.cval, float):
                import math
                if math.isinf(e.cval) or math.isnan(e.cval):
                    bits = struct.unpack("<Q", struct.pack("<d", e.cval))[0]
                    return "0x%016X" % bits
            return self.const_value(e.cval, t)
        if k == "gvar":
            v = self.load(self.lt(t), self.global_name(e.var))
            self.retain(t, v)
            return v
        if k == "gfn":
            return self.gen_expr(e.fnref)
        raise CodegenError(f"internal: member kind {k}")

    def gen_prop(self, obj_e, prop):
        ot = resolve(self.ty(obj_e))
        if prop in ("len", "isEmpty"):
            if isinstance(ot, ArrayT):
                n = str(ot.n)
            else:
                o = self.gen_place(obj_e)
                if isinstance(ot, ViewT):
                    n = self.extract("{ ptr, i64, ptr }", o, 1)
                else:
                    n = self.load("i64", self.gep("{ i64, ptr, i64 }", o, 0, 2))
            if prop == "len":
                return n
            c = self.tmp()
            self.emit(f"{c} = icmp eq i64 {n}, 0")
            return c
        if prop == "cap":
            o = self.gen_borrow(obj_e)
            self.list_type()
            return self.load("i64", self.gep("%SoarList", o, 0, 3))
        if isinstance(ot, RangeT):
            o = self.gen_borrow(obj_e)
            if prop in ("lo", "start"):
                return self.extract(self.lt(ot), o, 0)
            return self.extract(self.lt(ot), o, 1)
        if is_enum(ot) and prop == "name":
            o = self.gen_borrow(obj_e)
            return self.enum_name(ot, o)
        if is_enum(ot) and prop == "index":
            o = self.gen_borrow(obj_e)
            if ot.info.has_payload:
                tg = self.extract(self.lt(ot), o, 0)
                return self.num_convert(tg, I32, INT)
            return self.num_convert(o, ot.info.base_int, INT)
        if isinstance(ot, Prim) and prop in ("min", "max"):
            if ot.is_float:
                import sys
                v = sys.float_info.max if ot.bits == 64 else 3.4028234663852886e38
                return self.fconst(v if prop == "max" else -v, ot)
            from .typesys import int_range
            lo, hi = int_range(ot)
            return self.iconst(hi if prop == "max" else lo, ot)
        raise CodegenError(f"internal: property {prop} on {ot}")

    def enum_name(self, t, v):
        res = self.alloca("ptr")
        self.store("ptr", self.const_str("?"), res)
        done = self.label("en")
        lt = self.lt(t)
        if t.info.has_payload:
            tag = self.extract(lt, v, 0)
            cases = [(str(i), name) for i, (name, _, _) in enumerate(t.info.variants)]
            tlt = "i32"
        else:
            tag = v
            cases = [(str(val), name) for (name, val, _) in t.info.variants]
            tlt = lt
        labels = []
        seen = set()
        for val, name in cases:
            if val in seen:
                continue
            seen.add(val)
            labels.append((val, name, self.label("ec")))
        sw = " ".join(f"{tlt} {val}, label %{l}" for val, _, l in labels)
        self.emit(f"switch {tlt} {tag}, label %{done} [ {sw} ]")
        self.f.term = True
        for val, name, l in labels:
            self.block(l)
            self.store("ptr", self.const_str(name), res)
            self.br(done)
        self.block(done)
        return self.load("ptr", res)

    # ---------------------------------------------------------------- indexing & addresses
    def is_addressable(self, e):
        if isinstance(e, A.Name):
            r = getattr(e, "ref", None)
            return r is not None and (r[0] == "field" or (r[0] == "var" and r[1].kind != "narrow"))
        if isinstance(e, A.Me):
            return True
        if isinstance(e, A.Member):
            k = getattr(e, "mkind", None)
            if k == "field":
                return e.owner_type.info.kind == "object" or self.is_addressable(e.obj)
            if k == "tuple":
                return self.is_addressable(e.obj)
            return k == "gvar"
        if isinstance(e, A.Index):
            k = getattr(e, "ikind", None)
            if k in ("array", "vec"):
                return self.is_addressable(e.obj)
            return k in ("list", "view", "ptr")
        if isinstance(e, A.Deref):
            return True
        return False

    def gen_addr(self, e):
        if isinstance(e, A.Name):
            r = e.ref
            if r[0] == "var":
                return self.var_addr(r[1])
            if r[0] == "field":
                return self.field_addr_me(r[1], r[2], r[3])
        if isinstance(e, A.Me):
            v = e.ref[1]
            mode, p = self.f.slots[v.id]
            if mode == "ref":
                return self.load("ptr", p)
            return self.var_addr(v)
        if isinstance(e, A.Member):
            k = e.mkind
            if k == "field":
                ot = e.owner_type
                if ot.info.kind == "object":
                    obj = self.gen_borrow(e.obj)
                    return self.gep(self.layout.object_struct(ot), obj, 0, self.layout.field_base(ot) + e.index)
                base = self.gen_addr(e.obj) if self.is_addressable(e.obj) else self.spill(ot, self.gen_borrow(e.obj))
                return self.gep(self.lt(ot), base, 0, e.index)
            if k == "tuple":
                tt = resolve(self.ty(e.obj))
                base = self.gen_addr(e.obj) if self.is_addressable(e.obj) else self.spill(tt, self.gen_borrow(e.obj))
                return self.gep(self.lt(tt), base, 0, e.index)
            if k == "gvar":
                return self.global_name(e.var)
        if isinstance(e, A.Index):
            k = e.ikind
            ot = resolve(self.ty(e.obj))
            if k == "list":
                l = self.gen_borrow(e.obj)
                i = self.gen_borrow(e.index)
                return self.list_elem_addr(l, i, ot.elem, e.span)
            if k == "array":
                base = self.gen_addr(e.obj) if self.is_addressable(e.obj) else self.spill(ot, self.gen_borrow(e.obj))
                i = self.gen_borrow(e.index)
                self.bounds_check(i, str(ot.n), e.span)
                return self.gep(self.lt(ot), base, 0, f"i64 {i}")
            if k == "vec":
                # a vector's lanes sit in memory like an array of its element type
                base = self.gen_addr(e.obj) if self.is_addressable(e.obj) else self.spill(ot, self.gen_borrow(e.obj))
                i = self.gen_borrow(e.index)
                self.bounds_check(i, str(ot.n), e.span)
                return self.gep(self.lt(ot.elem), base, f"i64 {i}")
            if k == "view":
                v = self.gen_borrow(e.obj)
                i = self.gen_borrow(e.index)
                n = self.extract("{ ptr, i64, ptr }", v, 1)
                self.bounds_check(i, n, e.span)
                d = self.extract("{ ptr, i64, ptr }", v, 0)
                return self.gep(self.lt(ot.elem), d, f"i64 {i}")
            if k == "ptr":
                p = self.gen_borrow(e.obj)
                i = self.gen_borrow(e.index)
                pt = resolve(ot.pointee)
                t = self.tmp()
                self.emit(f"{t} = getelementptr {self.lt(pt) if pt is not VOID else 'i8'}, ptr {p}, i64 {i}")
                return t
            if k == "map":
                m = self.gen_borrow(e.obj)
                key = self.gen_borrow(e.index)
                kp = self.spill(ot.k, key)
                p = self.rt("soar_map_get", "ptr", ["ptr", "ptr"], [m, kp])
                self.null_panic(p, "soar_panic_key", e.span)
                return p
        if isinstance(e, A.Deref):
            return self.gen_borrow(e.expr)
        # temporary: materialise
        t = self.ty(e)
        v = self.gen_borrow(e)
        return self.spill(t, v)

    def bounds_check(self, i, n, span):
        if self.f.fi is not None and self.f.fi.unsafe and False:
            return
        c = self.tmp()
        self.emit(f"{c} = icmp uge i64 {i}, {n}")
        bad, ok = self.label("oob"), self.label("inb")
        self.emit(f"br i1 {c}, label %{bad}, label %{ok}, !prof !{self.weights()}")
        self.f.term = True
        self.block(bad)
        self.rt("soar_panic_index", "void", ["i64", "i64", "ptr"], [i, n, self.loc(span)])
        self.emit("unreachable")
        self.f.term = True
        self.block(ok)

    def list_elem_addr(self, l, i, et, span):
        self.list_type()
        n = self.load("i64", self.gep("%SoarList", l, 0, 2))
        self.bounds_check(i, n, span)
        data = self.load("ptr", self.gep("%SoarList", l, 0, 5))
        return self.gep(self.lt(et), data, f"i64 {i}")

    def g_Index(self, e):
        k = e.ikind
        t = self.ty(e)
        ot = resolve(self.ty(e.obj))
        if k == "vec" and not self.is_addressable(e.obj):
            v = self.gen_borrow(e.obj)
            i = self.gen_borrow(e.index)
            if not isinstance(e.index, A.IntLit):
                self.bounds_check(i, str(ot.n), e.span)
            r = self.tmp()
            self.emit(f"{r} = extractelement {self.lt(ot)} {v}, i64 {i}")
            return r
        if k in ("list", "array", "view", "ptr", "map", "vec"):
            if k == "array" and not self.is_addressable(e.obj):
                av = self.gen_borrow(e.obj)
                c = None
                if isinstance(e.index, A.IntLit):
                    c = e.index.value
                if c is not None:
                    v = self.extract(self.lt(ot), av, c)
                    self.retain(t, v)
                    return v
            p = self.gen_read_addr(e)
            v = self.load(self.lt(t), p)
            self.retain(t, v)
            return v
        if k == "str":
            s = self.gen_place(e.obj) if self.simple(e.index) else self.gen_borrow(e.obj)
            i = self.gen_borrow(e.index)
            return self.rt("soar_str_byte", "i8", ["ptr", "i64", "ptr"], [s, i, self.loc(e.span)])
        if k in ("slice_list", "slice_str", "slice_view", "slice_array"):
            rng = self.gen_borrow(e.index)
            rt_ = resolve(self.ty(e.index))
            lo = self.extract(self.lt(rt_), rng, 0)
            hi = self.extract(self.lt(rt_), rng, 1)
            if k == "slice_list":
                l = self.gen_borrow(e.obj)
                return self.rt("soar_list_slice", "ptr", ["ptr", "i64", "i64", "ptr", "ptr"],
                               [l, lo, hi, self.retain_fn_ref(ot.elem), self.loc(e.span)])
            if k == "slice_str":
                s = self.gen_borrow(e.obj)
                return self.rt("soar_str_slice", "ptr", ["ptr", "i64", "i64", "ptr"], [s, lo, hi, self.loc(e.span)])
            if k == "slice_array":
                raise CodegenError("array slicing is not implemented yet; use .view() or .toList()", e.span)
            v = self.gen_borrow(e.obj)
            n = self.extract("{ ptr, i64, ptr }", v, 1)
            c1, c2, c3, c4 = self.tmp(), self.tmp(), self.tmp(), self.tmp()
            self.emit(f"{c1} = icmp slt i64 {lo}, 0")
            self.emit(f"{c2} = icmp sgt i64 {hi}, {n}")
            self.emit(f"{c3} = icmp sgt i64 {lo}, {hi}")
            self.emit(f"{c4} = or i1 {c1}, {c2}")
            c5 = self.tmp()
            self.emit(f"{c5} = or i1 {c4}, {c3}")
            bad, ok = self.label("vs"), self.label("vok")
            self.cbr(c5, bad, ok)
            self.block(bad)
            self.rt("soar_panic_index", "void", ["i64", "i64", "ptr"], [hi, n, self.loc(e.span)])
            self.emit("unreachable")
            self.f.term = True
            self.block(ok)
            d = self.extract("{ ptr, i64, ptr }", v, 0)
            nd = self.gep(self.lt(ot.elem), d, f"i64 {lo}")
            ln = self.tmp()
            self.emit(f"{ln} = sub i64 {hi}, {lo}")
            owner = self.extract("{ ptr, i64, ptr }", v, 2)
            self.rt("soar_retain", "void", ["ptr"], [owner])
            return self.make_view(nd, ln, owner)
        if k == "op":
            return self.call_method_values(e.method, e.obj, [e.index])
        raise CodegenError(f"internal: index kind {k}")

    def make_view(self, data, n, owner):
        lt = "{ ptr, i64, ptr }"
        a = self.insert(lt, "undef", "ptr", data, 0)
        b = self.insert(lt, a, "i64", n, 1)
        return self.insert(lt, b, "ptr", owner, 2)

    # ---------------------------------------------------------------- casts & conversions
    def num_convert(self, v, src, dst):
        s, d = resolve(src), resolve(dst)
        slt, dlt = self.lt(s), self.lt(d)
        if slt == dlt:
            return v
        r = self.tmp()
        sk = "float" if s.kind == "float" else ("uint" if s.kind in ("uint", "char", "bool") else "int")
        dk = "float" if d.kind == "float" else "int"
        sb = s.bits
        db = d.bits
        if sk != "float" and dk == "int":
            if db > sb:
                self.emit(f"{r} = {'sext' if sk == 'int' else 'zext'} {slt} {v} to {dlt}")
            else:
                self.emit(f"{r} = trunc {slt} {v} to {dlt}")
            return r
        if sk != "float" and dk == "float":
            self.emit(f"{r} = {'sitofp' if sk == 'int' else 'uitofp'} {slt} {v} to {dlt}")
            return r
        if sk == "float" and dk == "int":
            signed = d.kind == "int"
            if d is BOOL:
                self.emit(f"{r} = fcmp une {slt} {v}, 0.0")
                return r
            intr = f"llvm.fpto{'s' if signed else 'u'}i.sat.{dlt}.{'f32' if sb == 32 else 'f64'}"
            self.decl(intr, dlt, slt)
            self.emit(f"{r} = call {dlt} @{intr}({slt} {v})")
            return r
        if sk == "float" and dk == "float":
            self.emit(f"{r} = {'fpext' if db > sb else 'fptrunc'} {slt} {v} to {dlt}")
            return r
        raise CodegenError(f"internal: convert {s} -> {d}")

    def g_Cast(self, e):
        k = e.ckind
        st = self.ty(e.expr)
        t = self.ty(e)
        if k == "same" or k == "upcast":
            return self.gen_expr(e.expr)
        v = self.gen_expr(e.expr)
        if k == "num":
            if resolve(t) is BOOL:
                r = self.tmp()
                if resolve(st).is_float:
                    self.emit(f"{r} = fcmp une {self.lt(st)} {v}, 0.0")
                else:
                    self.emit(f"{r} = icmp ne {self.lt(st)} {v}, 0")
                return r
            return self.num_convert(v, st, t)
        if k == "enum2int":
            return self.num_convert(v, resolve(st).info.base_int, t)
        if k == "int2enum":
            return self.num_convert(v, st, resolve(t).info.base_int)
        if k == "ptr":
            return v
        if k == "ptrint":
            r = self.tmp()
            if isinstance(resolve(st), PtrT):
                self.emit(f"{r} = ptrtoint ptr {v} to {self.lt(t)}")
            else:
                self.emit(f"{r} = inttoptr {self.lt(st)} {v} to ptr")
            return r
        if k == "downcast":
            target = resolve(resolve(t).inner)
            s = resolve(st)
            obj = self.extract(self.lt(s), v, 0) if isinstance(s, NominalT) and s.info.kind == "trait" else v
            ok = self.is_instance(obj, target, s)
            lt = self.lt(t)
            res = self.alloca(lt)
            self.store(lt, "zeroinitializer", res)
            yes, no, done = self.label("dy"), self.label("dn"), self.label("dd")
            self.cbr(ok, yes, no)
            self.block(yes)
            self.store(lt, self.opt_some(t, obj), res)
            self.br(done)
            self.block(no)
            self.release(st, v)
            self.br(done)
            self.block(done)
            return self.load(lt, res)
        if k == "implicit":
            for kind, ty2 in e.steps:
                v = self.apply_conversion(kind, v, st, ty2)
                st = ty2
            return v
        raise CodegenError(f"internal: cast {k}")

    def g_Convert(self, e):
        if e.kind == "weak":
            o = self.gen_borrow(e.expr)
            return self.rt("soar_weak_make", "ptr", ["ptr"], [o])
        v = self.gen_expr(e.expr)
        return self.apply_conversion(e.kind, v, self.ty(e.expr), self.ty(e))

    def convert_value(self, v, src, dst, cast=False):
        s, d = resolve(src), resolve(dst)
        if s == d:
            return v
        if isinstance(s, Prim) and isinstance(d, Prim):
            return self.num_convert(v, s, d)
        if isinstance(d, OptT):
            return self.apply_conversion("opt", self.convert_value(v, s, d.inner), d.inner, d)
        return v

    def apply_conversion(self, kind, v, src, dst):
        s, d = resolve(src), resolve(dst)
        if kind == "num":
            return self.num_convert(v, s, d)
        if kind == "opt":
            return self.opt_some(d, v)
        if kind in ("upcast", "ptrcast"):
            return v
        if kind == "weak":
            # v is owned: make the weak reference, then give up the strong one
            w = self.rt("soar_weak_make", "ptr", ["ptr"], [v])
            self.release(s, v)
            return w
        if kind == "trait":
            return self.to_trait(v, s, d)
        if kind == "cstr":
            r = self.tmp()
            self.emit(f"{r} = getelementptr inbounds {{ i64, ptr, i64, [0 x i8] }}, ptr {v}, i32 0, i32 3")
            self.add_temp(STR, v)
            return r
        if kind == "view":
            self.list_type()
            n = self.load("i64", self.gep("%SoarList", v, 0, 2))
            data = self.load("ptr", self.gep("%SoarList", v, 0, 5))
            return self.make_view(data, n, v)
        if kind == "union":
            lt = self.lt(d)
            a = self.alloca(lt)
            self.store(lt, "zeroinitializer", a)
            self.store("i32", str(d.tag_of(s)), self.gep(lt, a, 0, 0))
            self.store(self.lt(s), v, self.gep(lt, a, 0, 1))
            return self.load(lt, a)
        raise CodegenError(f"internal: conversion {kind}")

    def g_IsExpr(self, e):
        st = self.ty(e.expr)
        v = self.gen_borrow(e.expr)
        if e.target is None:
            if isinstance(resolve(st), PtrT):
                c = self.tmp()
                self.emit(f"{c} = icmp eq ptr {v}, null")
                return c
            flag = self.opt_has(st, v)
            c = self.tmp()
            self.emit(f"{c} = xor i1 {flag}, true")
            return c
        p = self.spill(st, v)
        return self.type_test(st, p, zonk(e.target_ty))

    def g_AddressOf(self, e):
        x = e.expr
        if isinstance(x, A.Name) and x.ref[0] == "fn":
            return self.fn_name(x.ref[1])
        return self.gen_addr(x)

    def g_Deref(self, e):
        p = self.gen_borrow(e.expr)
        t = self.ty(e)
        v = self.load(self.lt(t), p)
        self.retain(t, v)
        return v

    def g_Alloc(self, e):
        et = zonk(e.elem_ty)
        size = self.sizeof(self.lt(et))
        if e.count is not None:
            n = self.gen_expr(e.count)
            s2 = self.tmp()
            self.emit(f"{s2} = mul i64 {size}, {n}")
            size = s2
        return self.rt("soar_raw_alloc", "ptr", ["i64"], [size])

    def g_SizeOf(self, e):
        return self.sizeof(self.lt(zonk(e.size_ty)))

    def g_WhenExpr(self, e):
        t = self.ty(e)
        c = self.gen_expr(e.cond)
        res = self.alloca(self.lt(t))
        yes, no, done = self.label("wy"), self.label("wn"), self.label("wd")
        self.cbr(c, yes, no)
        self.block(yes)
        with self.temp_level():
            a = self.gen_expr(e.then)
        self.store(self.lt(t), a, res)
        self.br(done)
        self.block(no)
        with self.temp_level():
            b = self.gen_expr(e.other)
        self.store(self.lt(t), b, res)
        self.br(done)
        self.block(done)
        return self.load(self.lt(t), res)

    def g_MatchExpr(self, e):
        t = self.ty(e)
        lt = self.lt(t)
        st = self.ty(e.subject)
        sv = self.gen_borrow(e.subject)
        sp = self.spill(st, sv)
        res = self.alloca(lt)
        end = self.label("mxe")
        for arm in e.arms:
            nxt = self.label("mxa")
            self.gen_arm_test(arm, st, sp, nxt)
            v = self.gen_expr(arm.body)
            self.store(lt, v, res)
            sc = self.f.scopes.pop()
            if not self.f.term:
                self.cleanup_scope(sc)
            lst = self.f.temps.pop()
            if not self.f.term:
                for tt, vv in reversed(lst):
                    self.release(tt, vv)
            self.br(end)
            self.block(nxt)
        self.rt("soar_panic", "void", ["ptr", "ptr"], [self.cstr("no match arm matched"), self.loc(e.span)])
        self.emit("unreachable")
        self.f.term = True
        self.block(end)
        return self.load(lt, res)

    def g_WaitExpr(self, e):
        k = e.wkind
        if k == "sleep":
            v = self.gen_expr(e.expr)
            self.rt("soar_sleep", "void", ["double"], [v])
            return None
        if k == "future":
            f = self.gen_borrow(e.expr)
            t = self.ty(e)
            p = self.rt("soar_future_wait", "ptr", ["ptr"], [f])
            self.err_check()
            if t is VOID:
                return None
            v = self.load(self.lt(t), p)
            self.retain(t, v)
            return v
        if k == "all":
            lst = self.gen_borrow(e.expr)
            t = self.ty(e)
            if t is VOID:
                self.rt("soar_future_wait_all", "ptr", ["ptr", "i64", "ptr", "ptr"], [lst, "0", "null", "null"])
                self.err_check()
                return None
            et = zonk(resolve(t).elem)
            if not self.needs_drop(et):
                ret_fn = "null"
            elif self.is_managed_ptr(et):
                self.decl("soar_retain_ptr_elem", "void", "ptr")
                ret_fn = "@soar_retain_ptr_elem"
            else:
                ret_fn = self.helper_retain(et)
            v = self.rt("soar_future_wait_all", "ptr", ["ptr", "i64", "ptr", "ptr"],
                        [lst, self.sizeof(self.lt(et)), self.drop_fn_ref(et), ret_fn])
            self.err_check()
            return v
        raise CodegenError("internal: wait")

    # ---------------------------------------------------------------- to-string
    def to_str(self, e):
        # str of a string is the string itself: no copy
        if resolve(self.ty(e)) is STR:
            return self.gen_expr(e)
        sb = self.build_string([e])
        return self.rt("soar_sb_finish", "ptr", ["ptr"], [sb])

    def append_value(self, sb, t, v, quoted=False):
        t = resolve(t)
        if t is STR:
            if quoted:
                self.rt("soar_sb_str_quoted", "void", ["ptr", "ptr"], [sb, v])
            else:
                self.rt("soar_sb_str", "void", ["ptr", "ptr"], [sb, v])
            return
        if t is CHAR:
            self.rt("soar_sb_char_quoted" if quoted else "soar_sb_char", "void", ["ptr", "i32"], [sb, v])
            return
        if t is BOOL:
            self.rt("soar_sb_bool", "void", ["ptr", "i1"], [sb, v])
            return
        if isinstance(t, Prim) and t.is_float:
            if t.bits == 32:
                self.rt("soar_sb_f32", "void", ["ptr", "float"], [sb, v])
            else:
                self.rt("soar_sb_f64", "void", ["ptr", "double"], [sb, v])
            return
        if isinstance(t, Prim) and t.is_int:
            if t.kind == "int":
                self.rt("soar_sb_i64", "void", ["ptr", "i64"], [sb, self.num_convert(v, t, INT)])
            else:
                self.rt("soar_sb_u64", "void", ["ptr", "i64"], [sb, self.num_convert(v, t, U64)])
            return
        if isinstance(t, PtrT) or t is CSTR:
            self.rt("soar_sb_ptr", "void", ["ptr", "ptr"], [sb, v])
            return
        if isinstance(t, VecT):
            self.sbc(sb, f"{t}(")
            for i in range(t.n):
                if i:
                    self.sbc(sb, ", ")
                x = self.tmp()
                self.emit(f"{x} = extractelement {self.lt(t)} {v}, i64 {i}")
                self.append_value(sb, t.elem, x)
            self.sbc(sb, ")")
            return
        if is_enum(t) and not t.info.has_payload and not self.checker.find_method(t, "text"):
            name = self.enum_name(t, v)
            self.rt("soar_sb_str", "void", ["ptr", "ptr"], [sb, name])
            return
        self.call("void", self.helper_tostr(t), [("ptr", sb), (self.lt(t), v)])

    def sbc(self, sb, s):
        if s:
            self.rt("soar_sb_cstr", "void", ["ptr", "ptr", "i64"], [sb, self.cstr(s), str(len(s.encode("utf-8")))])

    def helper_tostr(self, t):
        t = zonk(t)
        key = ("tostr", t.key())
        if key in self.helpers:
            return self.helpers[key]
        name = f"@\"tostr.{t}\""
        self.helpers[key] = name
        lt = self.lt(t)
        with self.new_fn():
            sb, v = "%sb", "%v"
            if isinstance(t, (ListT, ArrayT, ViewT)):
                et = zonk(t.elem)
                elt = self.lt(et)
                if isinstance(t, ListT):
                    self.list_type()
                    n = self.load("i64", self.gep("%SoarList", v, 0, 2))
                    data = self.load("ptr", self.gep("%SoarList", v, 0, 5))
                elif isinstance(t, ViewT):
                    n = self.extract(lt, v, 1)
                    data = self.extract(lt, v, 0)
                else:
                    n = str(t.n)
                    data = self.spill(t, v)
                self.sbc(sb, "[")
                i = self.alloca("i64")
                self.store("i64", "0", i)
                head, body, done = self.label("h"), self.label("b"), self.label("d")
                self.br(head)
                self.block(head)
                iv = self.load("i64", i)
                c = self.tmp()
                self.emit(f"{c} = icmp slt i64 {iv}, {n}")
                self.cbr(c, body, done)
                self.block(body)
                first = self.tmp()
                self.emit(f"{first} = icmp eq i64 {iv}, 0")
                sep, nosep = self.label("s"), self.label("ns")
                self.cbr(first, nosep, sep)
                self.block(sep)
                self.sbc(sb, ", ")
                self.br(nosep)
                self.block(nosep)
                ev = self.load(elt, self.gep(elt, data, f"i64 {iv}"))
                self.append_value(sb, et, ev, quoted=True)
                n2 = self.tmp()
                self.emit(f"{n2} = add i64 {iv}, 1")
                self.store("i64", n2, i)
                self.br(head)
                self.block(done)
                self.sbc(sb, "]")
            elif isinstance(t, (MapT, SetT)):
                is_map = isinstance(t, MapT)
                kt = zonk(t.k if is_map else t.elem)
                self.sbc(sb, "{")
                i = self.alloca("i64")
                firstp = self.alloca("i1")
                self.store("i1", "true", firstp)
                f0 = self.rt("soar_map_next", "i64", ["ptr", "i64"], [v, "0"])
                self.store("i64", f0, i)
                head, body, done = self.label("h"), self.label("b"), self.label("d")
                self.br(head)
                self.block(head)
                iv = self.load("i64", i)
                c = self.tmp()
                self.emit(f"{c} = icmp sge i64 {iv}, 0")
                self.cbr(c, body, done)
                self.block(body)
                fst = self.load("i1", firstp)
                sep, nosep = self.label("s"), self.label("ns")
                self.cbr(fst, nosep, sep)
                self.block(sep)
                self.sbc(sb, ", ")
                self.br(nosep)
                self.block(nosep)
                self.store("i1", "false", firstp)
                kp = self.rt("soar_map_key_at", "ptr", ["ptr", "i64"], [v, iv])
                self.append_value(sb, kt, self.load(self.lt(kt), kp), quoted=True)
                if is_map:
                    self.sbc(sb, ": ")
                    vt = zonk(t.v)
                    vp = self.rt("soar_map_val_at", "ptr", ["ptr", "i64"], [v, iv])
                    self.append_value(sb, vt, self.load(self.lt(vt), vp), quoted=True)
                n1 = self.tmp()
                self.emit(f"{n1} = add i64 {iv}, 1")
                nx = self.rt("soar_map_next", "i64", ["ptr", "i64"], [v, n1])
                self.store("i64", nx, i)
                self.br(head)
                self.block(done)
                self.sbc(sb, "}")
            elif isinstance(t, TupleT):
                self.sbc(sb, "(")
                for i, et in enumerate(t.elems):
                    if i:
                        self.sbc(sb, ", ")
                    self.append_value(sb, et, self.extract(lt, v, i), quoted=True)
                self.sbc(sb, ")")
            elif isinstance(t, OptT):
                flag = self.opt_has(t, v)
                yes, no, done = self.label("y"), self.label("n"), self.label("d")
                self.cbr(flag, yes, no)
                self.block(yes)
                self.append_value(sb, t.inner, self.opt_value(t, v), quoted=False)
                self.br(done)
                self.block(no)
                self.sbc(sb, "empty")
                self.br(done)
                self.block(done)
            elif isinstance(t, RangeT):
                self.append_value(sb, t.elem, self.extract(lt, v, 0))
                self.sbc(sb, "..<")
                self.append_value(sb, t.elem, self.extract(lt, v, 1))
            elif isinstance(t, FuncT):
                self.sbc(sb, "<task>")
            elif isinstance(t, (FutureT, ChannelT, GenT, WeakT)):
                self.sbc(sb, f"<{t}>")
            elif isinstance(t, UnionT):
                p = self.spill(t, v)
                tag = self.load("i32", self.gep(lt, p, 0, 0))
                done = self.label("d")
                cases = [(i, o, self.label("c")) for i, o in enumerate(t.options)]
                sw = " ".join(f"i32 {i}, label %{l}" for i, _, l in cases)
                self.emit(f"switch i32 {tag}, label %{done} [ {sw} ]")
                self.f.term = True
                for i, o, l in cases:
                    self.block(l)
                    ov = self.load(self.lt(o), self.gep(lt, p, 0, 1))
                    self.append_value(sb, o, ov)
                    self.br(done)
                self.block(done)
            elif isinstance(t, NominalT) and t.info.kind == "trait":
                self.sbc(sb, f"<{t}>")
            elif is_enum(t) and self.user_text(sb, t, v):
                pass
            elif is_enum(t):
                p = self.spill(t, v)
                tag = self.load("i32", self.gep(lt, p, 0, 0))
                done = self.label("d")
                cases = [(i, var, self.label("c")) for i, var in enumerate(t.info.variants)]
                sw = " ".join(f"i32 {i}, label %{l}" for i, _, l in cases)
                self.emit(f"switch i32 {tag}, label %{done} [ {sw} ]")
                self.f.term = True
                for i, (vname, _, fields), l in cases:
                    self.block(l)
                    self.sbc(sb, vname)
                    if fields:
                        self.sbc(sb, "(")
                        vs = self.layout.variant_struct(fields)
                        pl = self.gep(lt, p, 0, 1)
                        for j, (fname, ft) in enumerate(fields):
                            if j:
                                self.sbc(sb, ", ")
                            self.sbc(sb, f"{fname}: ")
                            fv = self.load(self.lt(ft), self.gep(vs, pl, 0, j))
                            self.append_value(sb, ft, fv, quoted=True)
                        self.sbc(sb, ")")
                    self.br(done)
                self.block(done)
            elif isinstance(t, NominalT) and t.info.kind in ("object", "shape"):
                self.tostr_nominal(sb, t, v)
            else:
                self.sbc(sb, f"<{t}>")
            self.ret("ret void")
            self.finish_helper(f"define internal void {name}(ptr %sb, {lt} %v)")
        return name

    def tostr_nominal(self, sb, t, v):
        if self.user_text(sb, t, v):
            return
        self.tostr_fields(sb, t, v)

    def user_text(self, sb, t, v):
        """Append the result of the type's own `text()` task, if it has one."""
        ch = self.checker
        ms = ch.find_method(t, "text")
        if ms:
            decl, owner = ms[0]
            if not decl.params and not decl.type_params:
                fi = ch.instantiate(decl, dict(owner.subst), owner)
                if resolve(fi.ret) is STR:
                    if is_shape(t) or is_enum(t):
                        recv = self.spill(t, v)
                    else:
                        recv = v
                    if is_object(t) and ch.is_virtual(t, "text"):
                        ch.record_virtual(t, "text", [])
                        vt = self.load("ptr", self.gep("{ i64, ptr, ptr }", recv, 0, 2))
                        fp = self.gep("{ i64, ptr, ptr, [0 x ptr] }", vt, 0, 3, self.vtable_slot(t, "text"))
                        fn = self.load("ptr", fp)
                        s = self.call("ptr", fn, [("ptr", recv)])
                    else:
                        s = self.call("ptr", self.fn_name(fi), [("ptr", recv)])
                    self.rt("soar_discard_error", "void", [], [])
                    self.rt("soar_sb_str", "void", ["ptr", "ptr"], [sb, s])
                    self.rt("soar_release", "void", ["ptr"], [s])
                    return True
        return False

    def tostr_fields(self, sb, t, v):
        ch = self.checker
        ch.ensure_fields(t)
        self.sbc(sb, f"{t.info.name}(")
        if is_object(t):
            st = self.layout.object_struct(t)
            null = self.tmp()
            self.emit(f"{null} = icmp eq ptr {v}, null")
            for i, f in enumerate(t.fields):
                if i:
                    self.sbc(sb, ", ")
                self.sbc(sb, f"{f[0]}: ")
                fv = self.load(self.lt(f[1]), self.gep(st, v, 0, self.layout.field_base(t) + i))
                ft = resolve(f[1])
                if is_object(ft) and ft.is_subclass_of(t) or is_object(ft) and t.is_subclass_of(ft):
                    self.sbc(sb, f"<{ft}>")
                else:
                    self.append_value(sb, f[1], fv, quoted=True)
        else:
            lt = self.lt(t)
            for i, f in enumerate(t.fields):
                if i:
                    self.sbc(sb, ", ")
                self.sbc(sb, f"{f[0]}: ")
                self.append_value(sb, f[1], self.extract(lt, v, i), quoted=True)
        self.sbc(sb, ")")

    # ---------------------------------------------------------------- builtins
    def gen_builtin(self, e):
        b = e.bname
        t = self.ty(e)
        args = e.cargs
        if b == "len":
            return self.gen_prop(args[0], "len")
        if b == "str":
            return self.to_str(args[0])
        if b == "numconv":
            src = self.ty(args[0])
            v = self.gen_expr(args[0])
            if resolve(e.target) is BOOL:
                r = self.tmp()
                self.emit(f"{r} = icmp ne {self.lt(src)} {v}, 0")
                return r
            return self.num_convert(v, src, e.target)
        if b == "enum2int":
            src = resolve(self.ty(args[0]))
            v = self.gen_expr(args[0])
            return self.num_convert(v, src.info.base_int, e.target)
        if b == "parse":
            s = self.gen_borrow(args[0])
            target = resolve(e.target)
            if target.is_float:
                v = self.rt("soar_str_toFloat", "double", ["ptr"], [s])
                self.err_check()
                return self.num_convert(v, FLOAT, target)
            v = self.rt("soar_str_toInt", "i64", ["ptr"], [s])
            self.err_check()
            return self.num_convert(v, INT, target)
        if b == "typeof":
            return self.const_str(str(self.ty(args[0])))
        if b == "panic":
            m = self.gen_borrow(args[0])
            self.rt("soar_panic_str", "void", ["ptr", "ptr"], [m, self.loc(e.span)])
            self.emit("unreachable")
            self.f.term = True
            return None
        if b == "unreachable":
            self.rt("soar_panic", "void", ["ptr", "ptr"], [self.cstr("reached code marked unreachable"), self.loc(e.span)])
            self.emit("unreachable")
            self.f.term = True
            return None
        if b == "assert":
            c = self.gen_expr(args[0])
            bad, ok = self.label("af"), self.label("aok")
            self.cbr(c, ok, bad)
            self.block(bad)
            m = self.gen_borrow(args[1]) if len(args) > 1 else "null"
            self.rt("soar_panic_assert", "void", ["ptr", "ptr"], [m, self.loc(e.span)])
            self.emit("unreachable")
            self.f.term = True
            self.block(ok)
            return None
        if b == "exit":
            c = self.gen_expr(args[0])
            self.rt("soar_exit", "void", ["i64"], [c])
            self.emit("unreachable")
            self.f.term = True
            return None
        if b == "spawn":
            ft = resolve(self.ty(args[0]))
            clo = self.gen_expr(args[0])
            rt_ = zonk(ft.ret)
            cp = self.spill(ft, clo)
            thunk = self.spawn_thunk(rt_)
            size = self.sizeof(self.lt(rt_)) if rt_ is not VOID else "0"
            return self.rt("soar_spawn", "ptr", ["ptr", "ptr", "i64", "ptr"],
                           [thunk, cp, size, self.drop_fn_ref(rt_) if rt_ is not VOID else "null"])
        if b == "channel":
            ct = resolve(t)
            et = zonk(ct.inner)
            cap = self.gen_expr(args[0]) if args else "64"
            return self.rt("soar_chan_new", "ptr", ["i64", "ptr", "i64"],
                           [self.sizeof(self.lt(et)), self.drop_fn_ref(et), cap])
        if b is None:
            raise CodegenError("internal: unnamed builtin")
        if b.startswith("vec."):
            return self.gen_vec_builtin(e, b, args)
        if "." in b:
            return self.gen_builtin_method(e, b, t, args)
        if b in ("isEmpty",):
            return self.gen_prop(e.recv, b)
        raise CodegenError(f"internal: builtin {b}")

    def spawn_thunk(self, rt_):
        key = ("spawn", rt_.key())
        if key in self.helpers:
            return self.helpers[key]
        name = f"@\"spawn.{rt_}\""
        self.helpers[key] = name
        with self.new_fn():
            fn = self.load("ptr", self.gep("{ ptr, ptr }", "%c", 0, 0))
            env = self.load("ptr", self.gep("{ ptr, ptr }", "%c", 0, 1))
            if rt_ is VOID:
                self.call("void", fn, [("ptr", env)])
            else:
                r = self.call(self.lt(rt_), fn, [("ptr", env)])
                self.store(self.lt(rt_), r, "%out")
            self.ret("ret void")
            self.finish_helper(f"define internal void {name}(ptr %c, ptr %out)")
        return name

    def gen_builtin_method(self, e, b, t, args):
        recv_e = e.recv
        rt_ = resolve(self.ty(recv_e))
        kind, name = b.split(".", 1)
        loc = self.loc(e.span)
        if kind == "list":
            # these run no code of the program: with simple arguments, a list that is a
            # place needs no reference count (clear and resize may run `drop` tasks)
            if name in LIST_PLACE_METHODS and all(self.simple(x) for x in args):
                l = self.gen_place(recv_e)
            else:
                l = self.gen_borrow(recv_e)
            et = zonk(rt_.elem)
            elt = self.lt(et)
            self.list_type()
            if name == "push":
                v = self.gen_expr(args[0])
                # with room in the list the item is stored in place; only a full list calls
                # the runtime, which grows it
                lenp = self.gep("%SoarList", l, 0, 2)
                n = self.load("i64", lenp)
                cap = self.load("i64", self.gep("%SoarList", l, 0, 3))
                full = self.tmp()
                self.emit(f"{full} = icmp sge i64 {n}, {cap}")
                grow, room = self.label("pgrow"), self.label("proom")
                done = self.label("pdone")
                self.emit(f"br i1 {full}, label %{grow}, label %{room}, !prof !{self.weights()}")
                self.f.term = True
                self.block(grow)
                p = self.spill(et, v)
                self.rt("soar_list_push", "void", ["ptr", "ptr"], [l, p])
                self.br(done)
                self.block(room)
                data = self.load("ptr", self.gep("%SoarList", l, 0, 5))
                self.store(elt, v, self.gep(elt, data, f"i64 {n}"))
                n1 = self.tmp()
                self.emit(f"{n1} = add nuw nsw i64 {n}, 1")
                self.store("i64", n1, lenp)
                self.br(done)
                self.block(done)
                return None
            if name == "pop":
                out = self.alloca(elt)
                self.rt("soar_list_pop", "void", ["ptr", "ptr", "ptr"], [l, out, loc])
                return self.load(elt, out)
            if name == "insert":
                i = self.gen_borrow(args[0])
                v = self.gen_expr(args[1])
                p = self.spill(et, v)
                self.rt("soar_list_insert", "void", ["ptr", "i64", "ptr", "ptr"], [l, i, p, loc])
                return None
            if name == "remove":
                i = self.gen_borrow(args[0])
                out = self.alloca(elt)
                self.rt("soar_list_remove", "void", ["ptr", "i64", "ptr", "ptr"], [l, i, out, loc])
                return self.load(elt, out)
            if name == "clear":
                self.rt("soar_list_clear", "void", ["ptr"], [l])
                return None
            if name == "reserve":
                n = self.gen_borrow(args[0])
                self.rt("soar_list_reserve", "void", ["ptr", "i64"], [l, n])
                return None
            if name == "resize":
                n = self.gen_borrow(args[0])
                fp = "null"
                if len(args) > 1:
                    fv = self.gen_borrow(args[1])
                    fp = self.spill(et, fv)
                self.rt("soar_list_resize", "void", ["ptr", "i64", "ptr", "ptr"], [l, n, fp, self.retain_fn_ref(et)])
                return None
            if name == "copy":
                return self.rt("soar_list_copy", "ptr", ["ptr", "ptr"], [l, self.retain_fn_ref(et)])
            if name == "extend":
                o = self.gen_borrow(args[0])
                self.rt("soar_list_extend", "void", ["ptr", "ptr", "ptr"], [l, o, self.retain_fn_ref(et)])
                return None
            if name == "reverse":
                self.rt("soar_list_reverse", "void", ["ptr"], [l])
                return None
            if name in ("contains", "indexOf"):
                x = self.gen_borrow(args[0])
                idx = self.call("i64", self.helper_index_of(et), [("ptr", l), (elt, x)])
                if name == "indexOf":
                    return idx
                c = self.tmp()
                self.emit(f"{c} = icmp sge i64 {idx}, 0")
                return c
            if name in ("last", "first"):
                n = self.load("i64", self.gep("%SoarList", l, 0, 2))
                self.rt("soar_list_check", "void", ["ptr", "ptr"], [l, loc])
                if name == "last":
                    i = self.tmp()
                    self.emit(f"{i} = sub i64 {n}, 1")
                else:
                    i = "0"
                data = self.load("ptr", self.gep("%SoarList", l, 0, 5))
                v = self.load(elt, self.gep(elt, data, f"i64 {i}"))
                self.retain(et, v)
                return v
            if name == "swap":
                # inline: two bounds checks and two plain loads/stores (ownership moves with
                # the values, so no retain/release is needed)
                i = self.gen_borrow(args[0])
                j = self.gen_borrow(args[1])
                pi = self.list_elem_addr(l, i, et, e.span)
                pj = self.list_elem_addr(l, j, et, e.span)
                a = self.load(elt, pi)
                b = self.load(elt, pj)
                self.store(elt, b, pi)
                self.store(elt, a, pj)
                return None
            if name == "view":
                n = self.load("i64", self.gep("%SoarList", l, 0, 2))
                data = self.load("ptr", self.gep("%SoarList", l, 0, 5))
                self.rt("soar_retain", "void", ["ptr"], [l])
                return self.make_view(data, n, l)
            if name == "data":
                return self.load("ptr", self.gep("%SoarList", l, 0, 5))
        if kind == "array":
            et = zonk(rt_.elem)
            if name == "view":
                base = self.gen_addr(recv_e)
                return self.make_view(base, str(rt_.n), "null")
            if name == "data":
                return self.gen_addr(recv_e)
            if name == "toList":
                av = self.gen_borrow(recv_e)
                p = self.spill(rt_, av)
                l = self.rt("soar_list_new", "ptr", ["i64", "ptr", "i64"],
                            [self.sizeof(self.lt(et)), self.drop_fn_ref(et), str(rt_.n)])
                for i in range(rt_.n):
                    ep = self.gep(self.lt(rt_), p, 0, i)
                    self.retain_ptr_val(et, ep)
                    self.rt("soar_list_push", "void", ["ptr", "ptr"], [l, ep])
                return l
            if name == "fill":
                base = self.gen_addr(recv_e)
                v = self.gen_borrow(args[0])
                for i in range(rt_.n):
                    ep = self.gep(self.lt(rt_), base, 0, i)
                    nv = v
                    self.retain(et, nv)
                    self.store_at(et, nv, ep)
                return None
        if kind == "view":
            vv = self.gen_borrow(recv_e)
            et = zonk(rt_.elem)
            if name == "data":
                return self.extract("{ ptr, i64, ptr }", vv, 0)
            if name == "toList":
                n = self.extract("{ ptr, i64, ptr }", vv, 1)
                d = self.extract("{ ptr, i64, ptr }", vv, 0)
                l = self.rt("soar_list_new", "ptr", ["i64", "ptr", "i64"],
                            [self.sizeof(self.lt(et)), self.drop_fn_ref(et), n])
                i = self.alloca("i64")
                self.store("i64", "0", i)
                head, body, done = self.label("h"), self.label("b"), self.label("d")
                self.br(head)
                self.block(head)
                iv = self.load("i64", i)
                c = self.tmp()
                self.emit(f"{c} = icmp slt i64 {iv}, {n}")
                self.cbr(c, body, done)
                self.block(body)
                ep = self.gep(self.lt(et), d, f"i64 {iv}")
                self.retain_ptr_val(et, ep)
                self.rt("soar_list_push", "void", ["ptr", "ptr"], [l, ep])
                n2 = self.tmp()
                self.emit(f"{n2} = add i64 {iv}, 1")
                self.store("i64", n2, i)
                self.br(head)
                self.block(done)
                return l
        if kind == "str":
            s = self.gen_borrow(recv_e)
            sigs = {
                "upper": ("ptr", []), "lower": ("ptr", []), "trim": ("ptr", []), "trimStart": ("ptr", []),
                "trimEnd": ("ptr", []), "contains": ("i1", ["ptr"]), "startsWith": ("i1", ["ptr"]),
                "endsWith": ("i1", ["ptr"]), "find": ("i64", ["ptr"]), "replace": ("ptr", ["ptr", "ptr"]),
                "split": ("ptr", ["ptr"]), "repeat": ("ptr", ["i64"]), "chars": ("ptr", []),
                "bytes": ("ptr", []), "toInt": ("i64", []), "toFloat": ("double", []), "lines": ("ptr", []),
                "charCount": ("i64", []), "padLeft": ("ptr", ["i64"]), "padRight": ("ptr", ["i64"]),
                "reverse": ("ptr", []), "hash": ("i64", []),
            }
            ret, ps = sigs[name]
            vals = [self.gen_borrow(a) for a in args]
            fname = "soar_str_" + name if name != "hash" else "soar_str_hash"
            r = self.rt(fname, ret, ["ptr"] + ps, [s] + vals)
            if name in ("toInt", "toFloat"):
                self.err_check()
            return r
        if kind == "map":
            m = self.gen_borrow(recv_e)
            kt, vt = zonk(rt_.k), zonk(rt_.v)
            if name in ("get", "has"):
                k = self.gen_borrow(args[0])
                kp = self.spill(kt, k)
                p = self.rt("soar_map_get", "ptr", ["ptr", "ptr"], [m, kp])
                c = self.tmp()
                self.emit(f"{c} = icmp ne ptr {p}, null")
                if name == "has":
                    return c
                ot = OptT(vt)
                olt = self.lt(ot)
                res = self.alloca(olt)
                self.store(olt, "zeroinitializer", res)
                yes, done = self.label("mg"), self.label("md")
                self.cbr(c, yes, done)
                self.block(yes)
                v = self.load(self.lt(vt), p)
                self.retain(vt, v)
                self.store(olt, self.opt_some(ot, v), res)
                self.br(done)
                self.block(done)
                return self.load(olt, res)
            if name == "remove":
                k = self.gen_borrow(args[0])
                kp = self.spill(kt, k)
                return self.rt("soar_map_remove", "i1", ["ptr", "ptr"], [m, kp])
            if name == "keys":
                return self.rt("soar_map_keys", "ptr", ["ptr", "ptr"], [m, self.retain_fn_ref(kt)])
            if name == "values":
                return self.rt("soar_map_values", "ptr", ["ptr", "ptr"], [m, self.retain_fn_ref(vt)])
            if name == "clear":
                self.rt("soar_map_clear", "void", ["ptr"], [m])
                return None
            if name == "set":
                self.map_set(m, rt_, self.gen_expr(args[0]), self.gen_expr(args[1]))
                return None
        if kind == "set":
            m = self.gen_borrow(recv_e)
            et = zonk(rt_.elem)
            if name == "add":
                self.set_add(m, et, self.gen_expr(args[0]))
                return None
            if name == "has":
                k = self.gen_borrow(args[0])
                kp = self.spill(et, k)
                p = self.rt("soar_map_get", "ptr", ["ptr", "ptr"], [m, kp])
                c = self.tmp()
                self.emit(f"{c} = icmp ne ptr {p}, null")
                return c
            if name == "remove":
                k = self.gen_borrow(args[0])
                kp = self.spill(et, k)
                return self.rt("soar_map_remove", "i1", ["ptr", "ptr"], [m, kp])
            if name == "items":
                return self.rt("soar_map_keys", "ptr", ["ptr", "ptr"], [m, self.retain_fn_ref(et)])
            if name == "clear":
                self.rt("soar_map_clear", "void", ["ptr"], [m])
                return None
        if kind == "weak":
            if name == "clear":
                # an assignment of the empty reference (null): the old one is released
                self.store_lvalue(recv_e, "null")
                return None
            w = self.gen_borrow(recv_e)
            if name == "alive":
                return self.rt("soar_weak_alive", "i1", ["ptr"], [w])
            if name == "get":
                o = self.rt("soar_weak_get", "ptr", ["ptr"], [w])   # retained, or null
                ot = OptT(zonk(rt_.inner))
                if self.layout.opt_is_ptr(ot):
                    return o
                olt = self.lt(ot)
                has = self.tmp()
                self.emit(f"{has} = icmp ne ptr {o}, null")
                a = self.insert(olt, "undef", "i1", has, 0)
                return self.insert(olt, a, "ptr", o, 1)
        if kind == "future":
            f = self.gen_borrow(recv_e)
            if name == "done":
                return self.rt("soar_future_done", "i1", ["ptr"], [f])
            if name == "wait":
                p = self.rt("soar_future_wait", "ptr", ["ptr"], [f])
                self.err_check()
                it = zonk(rt_.inner)
                if it is VOID:
                    return None
                v = self.load(self.lt(it), p)
                self.retain(it, v)
                return v
        if kind == "chan":
            c = self.gen_borrow(recv_e)
            it = zonk(rt_.inner)
            if name == "send":
                v = self.gen_expr(args[0])
                p = self.spill(it, v)
                self.rt("soar_chan_send", "void", ["ptr", "ptr"], [c, p])
                self.err_check()
                return None
            if name == "receive":
                out = self.alloca(self.lt(it))
                ok = self.rt("soar_chan_receive", "i1", ["ptr", "ptr"], [c, out])
                ot = OptT(it)
                olt = self.lt(ot)
                v = self.load(self.lt(it), out)
                res = self.alloca(olt)
                self.store(olt, "zeroinitializer", res)
                yes, done = self.label("cr"), self.label("cd")
                self.cbr(ok, yes, done)
                self.block(yes)
                self.store(olt, self.opt_some(ot, v), res)
                self.br(done)
                self.block(done)
                return self.load(olt, res)
            if name == "close":
                self.rt("soar_chan_close", "void", ["ptr"], [c])
                return None
        raise CodegenError(f"internal: builtin method {b}")

    def retain_ptr_val(self, t, p):
        t = resolve(t)
        if not self.needs_drop(t):
            return
        if self.is_managed_ptr(t):
            self.rt("soar_retain", "void", ["ptr"], [self.load("ptr", p)])
        else:
            self.call("void", self.helper_retain(t), [("ptr", p)])


def is_trait_t(t):
    t = resolve(t)
    return isinstance(t, NominalT) and t.info.kind == "trait"
