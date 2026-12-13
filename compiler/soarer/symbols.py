"""Symbols, scopes and function instances used by the checker and code generator."""
from __future__ import annotations

import itertools

from .typesys import resolve

_var_ids = itertools.count(1)


class Var:
    def __init__(self, name, ty, kind="local", mutable=True, span=None, fn=None):
        self.name = name
        self.ty = ty
        self.kind = kind  # local | param | global | me | narrow
        self.mutable = mutable
        self.span = span
        self.fn = fn  # FnInst that owns the storage (None for globals)
        self.id = next(_var_ids)
        self.captured = False
        self.used = False
        self.assigned_after_decl = False
        self.is_ref = False  # `ref` parameter: storage is a pointer
        self.const_value = None  # compile-time constant (fixed)
        self.safe_ptr = False  # pointer obtained from `address` of a live local
        self.base = None  # narrow: the original variable
        self.narrow = None  # 'opt' | 'cast'
        self.module = None
        self.is_fixed = False
        self.outside_use = False  # global used by code other than its module's top level
        self.addressed = False

    def root(self):
        v = self
        while v.kind == "narrow":
            v = v.base
        return v

    def __repr__(self):
        return f"Var({self.name}:{self.ty})"


class OverloadSet:
    def __init__(self, name):
        self.name = name
        self.decls = []


class ModuleRef:
    def __init__(self, mod):
        self.mod = mod


class AliasInfo:
    def __init__(self, decl, module):
        self.decl = decl
        self.module = module


class Scope:
    def __init__(self, parent=None, kind="block", fn=None):
        self.parent = parent
        self.kind = kind  # module | fn | block | loop | unsafe | attempt
        self.vars = {}
        self.fn = fn if fn is not None else (parent.fn if parent else None)

    def lookup(self, name):
        s = self
        while s is not None:
            v = s.vars.get(name)
            if v is not None:
                return v
            s = s.parent
        return None

    def lookup_local_fn(self, name):
        """Lookup that stops at the module scope (returns (var, crossed_fn))."""
        s = self
        while s is not None and s.kind != "module":
            v = s.vars.get(name)
            if v is not None:
                return v
            s = s.parent
        return None

    def in_kind(self, kind, stop_at_fn=True):
        s = self
        while s is not None:
            if s.kind == kind:
                return True
            if stop_at_fn and s.kind == "fn":
                return False
            s = s.parent
        return False


class ModuleInfo:
    def __init__(self, name, ast_mod, is_main=False):
        self.name = name
        self.ast = ast_mod
        self.symbols = {}  # name -> TypeInfo | OverloadSet | Var | AliasInfo | ModuleRef
        self.imports = []  # list[ModuleInfo] (unqualified lookup)
        self.is_main = is_main
        self.scope = None  # module Scope (globals)
        self.init_fn = None


_inst_ids = itertools.count(1)


class FnInst:
    def __init__(self, decl, name, module):
        self.decl = decl
        self.name = name
        self.module = module
        self.id = next(_inst_ids)
        self.mangled = None
        self.params = []  # list[Var]
        self.ret = None
        self.body = None
        self.locals = []
        self.captures = []
        self.is_lambda = False
        self.parent = None
        self.owner = None  # NominalT for methods
        self.me_var = None
        self.static = False
        self.subst = {}
        self.may_fail = False
        self.fails_directly = False
        self.callees = set()  # FnInst called outside attempt
        self.calls_unknown = False  # closure/virtual call outside attempt
        self.foreign = False
        self.cname = None
        self.c_variadic = False
        self.is_main = False
        self.is_init = False
        self.checked = False
        self.in_progress = False
        self.deferred = []
        self.loop_depth = 0
        self.attempt_depth = 0
        self.unsafe = False
        self.is_generator = False
        self.yield_type = None
        self.exported = False
        self.inline = None
        self.is_drop = False
        self.kind = "fn"  # fn | lambda | new | main | init

    def __repr__(self):
        return f"FnInst({self.name})"

    def display(self):
        ps = ", ".join(f"{p.name}: {resolve(p.ty)}" for p in self.params)
        return f"{self.name}({ps})"
