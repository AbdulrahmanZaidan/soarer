"""LLVM type mapping and C-compatible memory layout for Soarer types."""
from __future__ import annotations

from .typesys import (
    BOOL, CSTR, NEVER, VOID, ArrayT, ChannelT, ErrorT, FuncT, FutureT, GenT, WeakT, ListT, MapT, NominalT,
    OptT, Prim, PtrT, RangeT, SetT, StrT, TupleT, TypeVar, UnionT, ViewT, VecT, resolve, zonk,
)


class Layout:
    def __init__(self, cg):
        self.cg = cg
        self.named = {}  # key -> llvm name
        self.defs = []  # type definition lines
        self.ids = {}
        self.ensure_fields = cg.checker.ensure_fields

    def tid(self, t):
        k = zonk(t).key()
        if k not in self.ids:
            self.ids[k] = len(self.ids) + 1
        return self.ids[k]

    def opt_is_ptr(self, t) -> bool:
        """An optional of a reference-counted pointer (object, str, list, map, ...) is the
        pointer itself, null when empty: such pointers are never null otherwise."""
        inner = resolve(resolve(t).inner)
        return not isinstance(inner, OptT) and inner.managed and self.lt(inner) == "ptr"

    def lt(self, t) -> str:
        t = resolve(t)
        if isinstance(t, Prim):
            if t is VOID or t is NEVER:
                return "void"
            if t is CSTR:
                return "ptr"
            if t.kind == "float":
                return "float" if t.bits == 32 else "double"
            if t is BOOL:
                return "i1"
            return f"i{t.bits}"
        if isinstance(t, (StrT, ListT, MapT, SetT, FutureT, ChannelT, GenT, WeakT, PtrT)):
            return "ptr"
        if isinstance(t, FuncT):
            return "{ ptr, ptr }"
        if isinstance(t, ArrayT):
            return f"[{t.n} x {self.lt(t.elem)}]"
        if isinstance(t, VecT):
            return f"<{t.n} x {self.lt(t.elem)}>"
        if isinstance(t, TupleT):
            if not t.elems:
                return "{}"
            return "{ " + ", ".join(self.lt(e) for e in t.elems) + " }"
        if isinstance(t, OptT):
            if self.opt_is_ptr(t):
                return "ptr"
            return "{ i1, " + self.lt(t.inner) + " }"
        if isinstance(t, RangeT):
            e = self.lt(t.elem)
            return "{ " + e + ", " + e + " }"
        if isinstance(t, ViewT):
            return "{ ptr, i64, ptr }"
        if isinstance(t, UnionT):
            return "{ i32, " + self.payload_words(self.union_payload_size(t)) + " }"
        if isinstance(t, NominalT):
            k = t.info.kind
            if k in ("object",):
                return "ptr"
            if k == "trait":
                return "{ ptr, ptr }"
            if k == "enum":
                self.ensure_fields(t)
                if not t.info.has_payload:
                    return self.lt(t.info.base_int)
                return "{ i32, " + self.payload_words(self.enum_payload_size(t)) + " }"
            if k == "shape":
                return self.shape_name(t)
        if isinstance(t, TypeVar):
            raise RuntimeError(f"internal: unresolved type variable reached codegen ({t.origin})")
        if isinstance(t, ErrorT):
            raise RuntimeError("internal: error type reached codegen")
        raise RuntimeError(f"internal: no LLVM type for {t}")

    def payload_words(self, size):
        n = max(1, (size + 7) // 8)
        return f"[{n} x i64]"

    def shape_name(self, t: NominalT):
        key = t.key()
        if key in self.named:
            return self.named[key]
        name = f'%"S.{t}"'
        self.named[key] = name
        self.ensure_fields(t)
        body = ", ".join(self.lt(f[1]) for f in t.fields)
        attrs = getattr(t.info, "attrs", {})
        packed = "packed" in attrs
        if packed:
            self.defs.append(f"{name} = type <{{ {body} }}>")
        else:
            self.defs.append(f"{name} = type {{ {body} }}")
        return name

    @staticmethod
    def has_vtable(t) -> bool:
        """Objects carry a vtable pointer (virtual calls, `as T?`, `is T`) only when the type
        takes part in inheritance or traits: it names a base or trait, or another object
        names it as base. Other objects are { refcount, drop, fields... }."""
        info = resolve(t).info
        return bool(info.decl.bases) or bool(getattr(info, "subs", None))

    def field_base(self, t) -> int:
        """Index of an object's first field in its LLVM struct."""
        return 3 if self.has_vtable(t) else 2

    def object_struct(self, t: NominalT):
        key = ("obj",) + t.key()
        if key in self.named:
            return self.named[key]
        name = f'%"O.{t}"'
        self.named[key] = name
        self.ensure_fields(t)
        head = ["i64", "ptr", "ptr"] if self.has_vtable(t) else ["i64", "ptr"]
        fields = head + [self.lt(f[1]) for f in t.fields]
        self.defs.append(f"{name} = type {{ {', '.join(fields)} }}")
        return name

    def variant_struct(self, fields):
        return "{ " + ", ".join(self.lt(ft) for _, ft in fields) + " }" if fields else "{}"

    def enum_payload_size(self, t):
        best = 0
        for fields in t.info.variant_fields:
            if fields:
                best = max(best, self.size_align_fields([ft for _, ft in fields])[0])
        return best

    def union_payload_size(self, t):
        return max(self.size_align(o)[0] for o in t.options)

    def size_align_fields(self, tys, packed=False):
        off = 0
        maxa = 1
        for ft in tys:
            s, a = self.size_align(ft)
            if packed:
                a = 1
            off = (off + a - 1) // a * a
            off += s
            maxa = max(maxa, a)
        off = (off + maxa - 1) // maxa * maxa
        return off, maxa

    def size_align(self, t):
        t = resolve(t)
        if isinstance(t, Prim):
            if t is VOID or t is NEVER:
                return 0, 1
            if t is CSTR:
                return 8, 8
            if t is BOOL:
                return 1, 1
            b = max(1, t.bits // 8)
            return b, b
        if isinstance(t, VecT):
            s = t.n * (t.elem.bits // 8)
            return s, s
        lt = self.lt(t)
        if lt == "ptr":
            return 8, 8
        if isinstance(t, FuncT) or (isinstance(t, NominalT) and t.info.kind == "trait"):
            return 16, 8
        if isinstance(t, ArrayT):
            s, a = self.size_align(t.elem)
            return s * t.n, a
        if isinstance(t, TupleT):
            return self.size_align_fields(t.elems)
        if isinstance(t, OptT):
            if self.opt_is_ptr(t):
                return 8, 8
            return self.size_align_fields([BOOL, t.inner])
        if isinstance(t, RangeT):
            return self.size_align_fields([t.elem, t.elem])
        if isinstance(t, ViewT):
            return 24, 8
        if isinstance(t, UnionT):
            n = max(1, (self.union_payload_size(t) + 7) // 8)
            return 8 + 8 * n, 8
        if isinstance(t, NominalT):
            if t.info.kind == "enum":
                if not t.info.has_payload:
                    return self.size_align(t.info.base_int)
                n = max(1, (self.enum_payload_size(t) + 7) // 8)
                return 8 + 8 * n, 8
            if t.info.kind == "shape":
                self.ensure_fields(t)
                return self.size_align_fields([f[1] for f in t.fields], "packed" in getattr(t.info, "attrs", {}))
        return 8, 8
