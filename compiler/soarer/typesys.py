"""Soarer's semantic types.

Value types: integers, floats, bool, char, shapes, tuples, fixed arrays,
optionals, ranges, enums (plain), raw pointers.
Managed (reference-counted) types: str, lists, maps, sets, objects, closures,
trait objects, futures.  Managed values are pointers to a heap block whose first
word is an atomic reference count.
"""
from __future__ import annotations

import itertools
import re


class Type:
    managed = False

    def key(self):
        raise NotImplementedError

    def __eq__(self, other):
        if not isinstance(other, Type):
            return False
        a, b = resolve(self), resolve(other)
        if isinstance(a, TypeVar) or isinstance(b, TypeVar):
            return a is b
        return a.key() == b.key()

    def __hash__(self):
        t = resolve(self)
        if isinstance(t, TypeVar):
            return id(t)
        return hash(t.key())

    def __repr__(self):
        return str(self)

    def needs_drop(self) -> bool:
        """True if values of this type own references that must be released."""
        return self.managed

    def children(self):
        return []


class Prim(Type):
    def __init__(self, name, kind, bits):
        self.name, self.kind, self.bits = name, kind, bits

    def key(self):
        return ("prim", self.name)

    def __str__(self):
        return self.name

    @property
    def is_int(self):
        return self.kind in ("int", "uint")

    @property
    def is_signed(self):
        return self.kind == "int"

    @property
    def is_float(self):
        return self.kind == "float"

    @property
    def is_numeric(self):
        return self.kind in ("int", "uint", "float")


I8 = Prim("i8", "int", 8)
I16 = Prim("i16", "int", 16)
I32 = Prim("i32", "int", 32)
INT = Prim("int", "int", 64)
U8 = Prim("u8", "uint", 8)
U16 = Prim("u16", "uint", 16)
U32 = Prim("u32", "uint", 32)
U64 = Prim("u64", "uint", 64)
F32 = Prim("f32", "float", 32)
FLOAT = Prim("float", "float", 64)
BOOL = Prim("bool", "bool", 1)
CHAR = Prim("char", "char", 32)
VOID = Prim("void", "void", 0)
NEVER = Prim("never", "never", 0)
CSTR = Prim("cstr", "cstr", 64)  # NUL-terminated C string (foreign calls only)

PRIM_NAMES = {
    "i8": I8, "i16": I16, "i32": I32, "i64": INT, "int": INT,
    "u8": U8, "byte": U8, "u16": U16, "u32": U32, "u64": U64, "uint": U64,
    "f32": F32, "f64": FLOAT, "float": FLOAT,
    "bool": BOOL, "char": CHAR, "void": VOID, "cstr": CSTR,
}


class VecT(Type):
    """A SIMD vector: `n` lanes of a number type, e.g. f32x4, held in one machine register.
    At most 128 bits, the width SSE2 and NEON share, so every target runs them natively
    and their 16-byte alignment matches what malloc returns."""

    def __init__(self, elem, n):
        self.elem, self.n = elem, n

    def key(self):
        return ("vec", self.elem.name, self.n)

    def __str__(self):
        return f"{_VEC_ELEM_NAME.get(self.elem.name, self.elem.name)}x{self.n}"


_VEC_ELEM_NAME = {"int": "i64", "float": "f64"}
_VEC_RE = re.compile(r"^(i8|i16|i32|i64|u8|u16|u32|u64|f32|f64)x(2|4|8|16)$")


def vec_type(name):
    """The vector type named `name` (f32x4, i32x4, u8x16 ...), or None."""
    m = _VEC_RE.match(name)
    if not m:
        return None
    elem = PRIM_NAMES[m.group(1)]
    n = int(m.group(2))
    if elem.bits * n > 128:
        return None
    return VecT(elem, n)


def vec_name_too_wide(name):
    m = _VEC_RE.match(name)
    return bool(m) and PRIM_NAMES[m.group(1)].bits * int(m.group(2)) > 128


class StrT(Type):
    managed = True

    def key(self):
        return ("str",)

    def __str__(self):
        return "str"


STR = StrT()


class ListT(Type):
    managed = True

    def __init__(self, elem):
        self.elem = elem

    def key(self):
        return ("list", _k(self.elem))

    def __str__(self):
        return f"[{self.elem}]"

    def children(self):
        return [self.elem]


class MapT(Type):
    managed = True

    def __init__(self, k, v):
        self.k, self.v = k, v

    def key(self):
        return ("map", _k(self.k), _k(self.v))

    def __str__(self):
        return f"{{{self.k}: {self.v}}}"

    def children(self):
        return [self.k, self.v]


class SetT(Type):
    managed = True

    def __init__(self, elem):
        self.elem = elem

    def key(self):
        return ("set", _k(self.elem))

    def __str__(self):
        return f"{{{self.elem}}}"

    def children(self):
        return [self.elem]


class ArrayT(Type):
    def __init__(self, elem, n):
        self.elem, self.n = elem, n

    def key(self):
        return ("array", _k(self.elem), self.n)

    def __str__(self):
        return f"[{self.n}]{self.elem}"

    def needs_drop(self):
        return resolve(self.elem).needs_drop()

    def children(self):
        return [self.elem]


class TupleT(Type):
    def __init__(self, elems):
        self.elems = list(elems)

    def key(self):
        return ("tuple",) + tuple(_k(e) for e in self.elems)

    def __str__(self):
        return "(" + ", ".join(str(e) for e in self.elems) + ")"

    def needs_drop(self):
        return any(resolve(e).needs_drop() for e in self.elems)

    def children(self):
        return list(self.elems)


class OptT(Type):
    def __init__(self, inner):
        self.inner = inner

    def key(self):
        return ("opt", _k(self.inner))

    def __str__(self):
        s = str(self.inner)
        if isinstance(resolve(self.inner), (FuncT, UnionT)):
            s = f"({s})"
        return s + "?"

    def needs_drop(self):
        return resolve(self.inner).needs_drop()

    def children(self):
        return [self.inner]


class PtrT(Type):
    def __init__(self, pointee):
        self.pointee = pointee

    def key(self):
        return ("ptr", _k(self.pointee))

    def __str__(self):
        return f"*{self.pointee}"

    def children(self):
        return [self.pointee]


class RefT(Type):
    """Type of a `ref` parameter slot (second-class; never stored)."""

    def __init__(self, inner):
        self.inner = inner

    def key(self):
        return ("ref", _k(self.inner))

    def __str__(self):
        return f"ref {self.inner}"


class FuncT(Type):
    managed = True

    def __init__(self, params, ret):
        self.params, self.ret = list(params), ret

    def key(self):
        return ("fn",) + tuple(_k(p) for p in self.params) + ("->", _k(self.ret))

    def __str__(self):
        r = resolve(self.ret)
        s = f"task({', '.join(str(p) for p in self.params)})"
        if r is not VOID:
            s += f" -> {self.ret}"
        return s

    def children(self):
        return list(self.params) + [self.ret]


class RangeT(Type):
    def __init__(self, elem):
        self.elem = elem

    def key(self):
        return ("range", _k(self.elem))

    def __str__(self):
        return f"range<{self.elem}>"


class ViewT(Type):
    """Non-owning-in-spirit slice: (data, len, owner).  The owner reference keeps
    the storage alive, so a view can never dangle in safe code."""

    def __init__(self, elem):
        self.elem = elem

    def key(self):
        return ("view", _k(self.elem))

    def __str__(self):
        return f"view<{self.elem}>"

    def needs_drop(self):
        return True

    def children(self):
        return [self.elem]


class FutureT(Type):
    managed = True

    def __init__(self, inner):
        self.inner = inner

    def key(self):
        return ("future", _k(self.inner))

    def __str__(self):
        return f"Future<{self.inner}>"

    def children(self):
        return [self.inner]


class ChannelT(Type):
    managed = True

    def __init__(self, inner):
        self.inner = inner

    def key(self):
        return ("chan", _k(self.inner))

    def __str__(self):
        return f"Channel<{self.inner}>"

    def children(self):
        return [self.inner]


class GenT(Type):
    """Generator handle produced by calling a task that uses `yield`."""
    managed = True

    def __init__(self, inner):
        self.inner = inner

    def key(self):
        return ("gen", _k(self.inner))

    def __str__(self):
        return f"Generator<{self.inner}>"

    def children(self):
        return [self.inner]


class WeakT(Type):
    """A weak reference to an object: does not keep it alive; `get()` gives `T?`."""
    managed = True

    def __init__(self, inner):
        self.inner = inner

    def key(self):
        return ("weak", _k(self.inner))

    def __str__(self):
        return f"Weak<{self.inner}>"

    def children(self):
        return [self.inner]


class UnionT(Type):
    def __init__(self, options):
        self.options = list(options)

    def key(self):
        return ("union",) + tuple(sorted((_k(o) for o in self.options), key=repr))

    def __str__(self):
        return " | ".join(str(o) for o in self.options)

    def needs_drop(self):
        return any(resolve(o).needs_drop() for o in self.options)

    def tag_of(self, t):
        for i, o in enumerate(self.options):
            if o == t:
                return i
        return -1

    def children(self):
        return list(self.options)


class TypeInfo:
    """Declaration-level info for a nominal type (object / shape / trait / enum)."""
    _ids = itertools.count(1)

    def __init__(self, kind, name, decl, module):
        self.kind = kind  # object | shape | trait | enum | builtin
        self.name = name
        self.decl = decl
        self.module = module
        self.type_params = []  # names
        self.id = next(TypeInfo._ids)
        self.instances = {}  # args key -> NominalT
        # enum
        self.variants = []  # list[(name, value, fields|None)]
        self.has_payload = False
        self.base_int = INT
        self.methods = {}  # name -> list[FuncDecl]
        self.extern = False


class NominalT(Type):
    """An instantiated nominal type."""

    def __init__(self, info: TypeInfo, args=()):
        self.info = info
        self.args = list(args)
        self.fields = None  # list[(name, Type, default_expr, fixed)] resolved lazily
        self.base = None  # NominalT (objects)
        self.traits = []  # list[NominalT]
        self.subst = {}
        self.resolved = False
        self.vtable = None  # list[(method name, FnInst)]
        self.subclasses = []

    @property
    def managed(self):
        return self.info.kind in ("object", "trait") or (self.info.kind == "enum" and False)

    @property
    def kind(self):
        return self.info.kind

    def key(self):
        return ("nom", self.info.id) + tuple(_k(a) for a in self.args)

    def __str__(self):
        if self.args:
            return f"{self.info.name}<{', '.join(str(a) for a in self.args)}>"
        return self.info.name

    def needs_drop(self):
        if self.info.kind in ("object", "trait"):
            return True
        if self.info.kind == "shape":
            return any(resolve(f[1]).needs_drop() for f in (self.fields or []))
        if self.info.kind == "enum":
            if not self.info.has_payload:
                return False
            return any(resolve(t).needs_drop() for t in self.payload_types())
        return False

    def payload_types(self):
        out = []
        for v in getattr(self, "variant_fields", []) or []:
            if v:
                out.extend(t for _, t in v)
        return out

    def field(self, name):
        for f in self.fields or []:
            if f[0] == name:
                return f
        return None

    def field_index(self, name):
        for i, f in enumerate(self.fields or []):
            if f[0] == name:
                return i
        return -1

    def is_subclass_of(self, other) -> bool:
        t = self
        while t is not None:
            if t == other:
                return True
            t = t.base
        return False

    def children(self):
        return list(self.args)


class TypeVar(Type):
    _ids = itertools.count(1)

    def __init__(self, kind=None, origin=None):
        self.id = next(TypeVar._ids)
        self.kind = kind  # None | 'int' (integer literal) | 'float' (float literal)
        self.ref = None
        self.origin = origin  # span for diagnostics

    def key(self):
        r = resolve(self)
        if r is not self:
            return r.key()
        return ("tv", self.id)

    def __str__(self):
        r = resolve(self)
        if r is not self:
            return str(r)
        if self.kind == "int":
            return "{integer}"
        if self.kind == "float":
            return "{float}"
        return "?"


class ErrorT(Type):
    """Poison type used after an error to avoid cascading diagnostics."""

    def key(self):
        return ("error",)

    def __str__(self):
        return "<error>"


ERR = ErrorT()


def _k(t):
    t = resolve(t)
    if isinstance(t, TypeVar):
        return ("tv", t.id)
    return t.key()


def resolve(t):
    while isinstance(t, TypeVar) and t.ref is not None:
        t = t.ref
    return t


def zonk(t):
    """Fully resolve type variables inside a type."""
    t = resolve(t)
    if isinstance(t, TypeVar):
        return t
    if isinstance(t, ListT):
        return ListT(zonk(t.elem))
    if isinstance(t, MapT):
        return MapT(zonk(t.k), zonk(t.v))
    if isinstance(t, SetT):
        return SetT(zonk(t.elem))
    if isinstance(t, ArrayT):
        return ArrayT(zonk(t.elem), t.n)
    if isinstance(t, VecT):
        return t
    if isinstance(t, TupleT):
        return TupleT([zonk(e) for e in t.elems])
    if isinstance(t, OptT):
        return OptT(zonk(t.inner))
    if isinstance(t, PtrT):
        return PtrT(zonk(t.pointee))
    if isinstance(t, FuncT):
        return FuncT([zonk(p) for p in t.params], zonk(t.ret))
    if isinstance(t, RangeT):
        return RangeT(zonk(t.elem))
    if isinstance(t, ViewT):
        return ViewT(zonk(t.elem))
    if isinstance(t, FutureT):
        return FutureT(zonk(t.inner))
    if isinstance(t, ChannelT):
        return ChannelT(zonk(t.inner))
    if isinstance(t, GenT):
        return GenT(zonk(t.inner))
    if isinstance(t, WeakT):
        return WeakT(zonk(t.inner))
    if isinstance(t, UnionT):
        return UnionT([zonk(o) for o in t.options])
    return t


def has_tvars(t) -> bool:
    t = resolve(t)
    if isinstance(t, TypeVar):
        return True
    return any(has_tvars(c) for c in t.children())


def is_int(t):
    t = resolve(t)
    return (isinstance(t, Prim) and t.is_int) or (isinstance(t, TypeVar) and t.kind == "int")


def is_float(t):
    t = resolve(t)
    return (isinstance(t, Prim) and t.is_float) or (isinstance(t, TypeVar) and t.kind == "float")


def is_numeric(t):
    t = resolve(t)
    return (isinstance(t, Prim) and t.is_numeric) or (isinstance(t, TypeVar) and t.kind in ("int", "float"))


def is_signed(t):
    t = resolve(t)
    return isinstance(t, Prim) and t.kind == "int"


def is_enum(t):
    t = resolve(t)
    return isinstance(t, NominalT) and t.info.kind == "enum"


def is_object(t):
    t = resolve(t)
    return isinstance(t, NominalT) and t.info.kind == "object"


def is_shape(t):
    t = resolve(t)
    return isinstance(t, NominalT) and t.info.kind == "shape"


def is_trait(t):
    t = resolve(t)
    return isinstance(t, NominalT) and t.info.kind == "trait"


def int_range(t: Prim):
    if t.kind == "int":
        return -(1 << (t.bits - 1)), (1 << (t.bits - 1)) - 1
    return 0, (1 << t.bits) - 1
