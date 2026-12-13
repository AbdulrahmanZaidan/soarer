"""Abstract syntax tree for Soarer.

Every node carries a `span`.  Expression nodes gain a `ty` attribute (and some
gain resolution info) during semantic analysis.  Function bodies are deep-copied
per generic instantiation, so annotations never clash.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from .diagnostics import Span


class Node:
    span: Span


# ----------------------------------------------------------------- type syntax
@dataclass
class TypeExpr(Node):
    span: Span


@dataclass
class TName(TypeExpr):
    name: str
    args: list = field(default_factory=list)
    module: Optional[str] = None


@dataclass
class TList(TypeExpr):
    elem: TypeExpr


@dataclass
class TArray(TypeExpr):
    elem: TypeExpr
    size: Any  # Expr (must be constant)


@dataclass
class TMap(TypeExpr):
    key: TypeExpr
    val: TypeExpr


@dataclass
class TSet(TypeExpr):
    elem: TypeExpr


@dataclass
class TTuple(TypeExpr):
    elems: list


@dataclass
class TOptional(TypeExpr):
    inner: TypeExpr


@dataclass
class TUnion(TypeExpr):
    options: list


@dataclass
class TPtr(TypeExpr):
    pointee: TypeExpr


@dataclass
class TFunc(TypeExpr):
    params: list
    ret: Optional[TypeExpr]


# ----------------------------------------------------------------- expressions
@dataclass
class Expr(Node):
    span: Span


@dataclass
class IntLit(Expr):
    value: int


@dataclass
class FloatLit(Expr):
    value: float


@dataclass
class BoolLit(Expr):
    value: bool


@dataclass
class CharLit(Expr):
    value: str


@dataclass
class StrLit(Expr):
    value: str


@dataclass
class Interp(Expr):
    parts: list  # str | Expr


@dataclass
class EmptyLit(Expr):
    pass


@dataclass
class Name(Expr):
    name: str


@dataclass
class Me(Expr):
    pass


@dataclass
class ListLit(Expr):
    items: list


@dataclass
class MapLit(Expr):
    keys: list
    vals: list


@dataclass
class SetLit(Expr):
    items: list


@dataclass
class TupleLit(Expr):
    items: list


@dataclass
class Unary(Expr):
    op: str  # '-', 'not', '~'
    operand: Expr


@dataclass
class Binary(Expr):
    op: str
    left: Expr
    right: Expr


@dataclass
class RangeExpr(Expr):
    lo: Expr
    hi: Expr
    inclusive: bool


@dataclass
class Call(Expr):
    callee: Expr
    args: list  # list[Arg]
    type_args: list = field(default_factory=list)


@dataclass
class Arg(Node):
    span: Span
    value: Expr
    name: Optional[str] = None
    is_ref: bool = False
    spread: bool = False


@dataclass
class Member(Expr):
    obj: Expr
    name: str
    name_span: Optional[Span] = None


@dataclass
class Index(Expr):
    obj: Expr
    index: Expr


@dataclass
class Lambda(Expr):
    params: list  # list[Param]
    body: Any  # Expr | list[Stmt]
    ret: Optional[TypeExpr] = None
    is_block: bool = False


@dataclass
class Cast(Expr):
    expr: Expr
    target: TypeExpr


@dataclass
class IsExpr(Expr):
    expr: Expr
    target: Any  # TypeExpr or Expr (empty)


@dataclass
class AddressOf(Expr):
    expr: Expr


@dataclass
class Deref(Expr):
    expr: Expr


@dataclass
class Alloc(Expr):
    type: TypeExpr
    count: Optional[Expr] = None


@dataclass
class SizeOf(Expr):
    type: TypeExpr


@dataclass
class MatchExpr(Expr):
    subject: Expr
    arms: list


@dataclass
class WhenExpr(Expr):
    cond: Expr
    then: Expr
    other: Expr


@dataclass
class WaitExpr(Expr):
    expr: Expr


@dataclass
class Convert(Expr):
    """Implicit conversion inserted by the checker."""
    expr: Expr
    kind: str  # 'num', 'opt', 'upcast', 'trait', 'view', 'fnwrap'


# ------------------------------------------------------------------ statements
@dataclass
class Stmt(Node):
    span: Span


@dataclass
class ExprStmt(Stmt):
    expr: Expr


@dataclass
class Show(Stmt):
    args: list


@dataclass
class Ask(Stmt):
    prompt: Optional[Expr]
    target: Expr
    type: Optional["TypeExpr"] = None


@dataclass
class Assign(Stmt):
    target: Expr
    value: Expr
    op: Optional[str] = None  # '+', '-' ... for compound
    annot: Optional[TypeExpr] = None
    fixed: bool = False


@dataclass
class Destructure(Stmt):
    targets: list  # list[Expr]
    value: Expr


@dataclass
class When(Stmt):
    branches: list  # list[(cond, block)]
    otherwise: Optional[list] = None


@dataclass
class LoopTimes(Stmt):
    count: Expr
    body: list


@dataclass
class LoopRange(Stmt):
    var: str
    var_span: Span
    start: Expr
    stop: Expr
    step: Optional[Expr]
    body: list
    exclusive: bool = False


@dataclass
class LoopWhile(Stmt):
    cond: Optional[Expr]  # None = forever
    body: list
    until: bool = False


@dataclass
class Each(Stmt):
    vars: list  # list[(name, span)]
    iterable: Expr
    body: list
    parallel: bool = False


@dataclass
class Give(Stmt):
    value: Optional[Expr]


@dataclass
class Stop(Stmt):
    pass


@dataclass
class Skip(Stmt):
    pass


@dataclass
class MatchArm(Node):
    span: Span
    patterns: list  # list[Pattern]
    guard: Optional[Expr]
    body: Any  # list[Stmt] or Expr (match expression)


@dataclass
class Match(Stmt):
    subject: Expr
    arms: list


@dataclass
class Attempt(Stmt):
    body: list
    err_name: Optional[str]
    recover: list


@dataclass
class Defer(Stmt):
    stmt: Stmt


@dataclass
class Parallel(Stmt):
    body: list


@dataclass
class Unsafe(Stmt):
    body: list


@dataclass
class Free(Stmt):
    expr: Expr


@dataclass
class Fail(Stmt):
    value: Expr


@dataclass
class Yield(Stmt):
    value: Expr


@dataclass
class Wait(Stmt):
    expr: Expr


@dataclass
class Block(Stmt):
    body: list


# --------------------------------------------------------------------- patterns
@dataclass
class Pattern(Node):
    span: Span


@dataclass
class PWild(Pattern):
    pass


@dataclass
class PValue(Pattern):
    value: Expr


@dataclass
class PRange(Pattern):
    lo: Expr
    hi: Expr
    inclusive: bool = True


@dataclass
class PBind(Pattern):
    name: str
    type: Optional[TypeExpr] = None


@dataclass
class PVariant(Pattern):
    name: str
    enum: Optional[str]
    subpats: Optional[list]  # None = no parens


@dataclass
class PTuple(Pattern):
    items: list


@dataclass
class PEmpty(Pattern):
    pass


# ------------------------------------------------------------------ declarations
@dataclass
class Attribute(Node):
    span: Span
    name: str
    args: list


@dataclass
class Param(Node):
    span: Span
    name: str
    type: Optional[TypeExpr]
    default: Optional[Expr] = None
    is_ref: bool = False
    variadic: bool = False


@dataclass
class TypeParam(Node):
    span: Span
    name: str
    bounds: list = field(default_factory=list)  # list[TypeExpr]


@dataclass
class FuncDecl(Stmt):
    name: str
    name_span: Span
    type_params: list
    params: list
    ret: Optional[TypeExpr]
    body: Optional[list]  # None for foreign/trait-required
    attrs: list = field(default_factory=list)
    is_method: bool = False
    owner: Any = None  # TypeDecl for methods
    foreign_lib: Optional[str] = None
    is_generator: bool = False
    module: Any = None


@dataclass
class FieldDecl(Node):
    span: Span
    name: str
    type: Optional[TypeExpr]
    default: Optional[Expr]
    fixed: bool = False


@dataclass
class TypeDecl(Stmt):
    kind: str  # 'object' | 'shape' | 'trait'
    name: str
    name_span: Span
    type_params: list
    bases: list  # list[TypeExpr]
    fields: list
    methods: list
    attrs: list = field(default_factory=list)
    module: Any = None


@dataclass
class Variant(Node):
    span: Span
    name: str
    value: Optional[Expr]
    fields: Optional[list]  # list[Param] when payload


@dataclass
class EnumDecl(Stmt):
    name: str
    name_span: Span
    variants: list
    base: Optional[TypeExpr]
    attrs: list = field(default_factory=list)
    module: Any = None
    methods: list = field(default_factory=list)


@dataclass
class AliasDecl(Stmt):
    name: str
    type_params: list
    target: TypeExpr
    module: Any = None


@dataclass
class UseDecl(Stmt):
    path: list  # list[str]
    alias: Optional[str]
    file: Optional[str] = None


@dataclass
class ForeignBlock(Stmt):
    lib: Optional[str]
    funcs: list
    attrs: list = field(default_factory=list)


@dataclass
class Module:
    name: str
    path: str
    body: list
    file: Any = None
