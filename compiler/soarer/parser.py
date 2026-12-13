"""Recursive-descent / Pratt parser for Soarer.  See specifications/grammar.md."""
from __future__ import annotations

from . import syntax as A
from .diagnostics import CompileError, Reporter, SourceFile, Span
from .lexer import Lexer, Token

BINARY_PREC = {
    "??": 1,
    "or": 2,
    "and": 3,
    "==": 5, "!=": 5, "<": 5, ">": 5, "<=": 5, ">=": 5, "is": 5, "in": 5,
    "..": 6, "..<": 6,
    "|": 7, "^": 8, "&": 9, "<<": 10, ">>": 10,
    "+": 11, "-": 11,
    "*": 12, "/": 12, "%": 12,
    "as": 13,
    "**": 15,
}
UNARY_PREC = 14
NOT_PREC = 4
COMPOUND = {"+=": "+", "-=": "-", "*=": "*", "/=": "/", "%=": "%", "&=": "&", "|=": "|",
            "^=": "^", "<<=": "<<", ">>=": ">>", "**=": "**"}
OPERATOR_METHODS = {"+", "-", "*", "/", "%", "==", "<", "[", "**", "&", "|", "^", "<<", ">>", "~"}


class ParseError(Exception):
    pass


class Parser:
    def __init__(self, tokens: list[Token], src: SourceFile, reporter: Reporter):
        self.toks = tokens
        self.src = src
        self.r = reporter
        self.p = 0
        self.nl_depth = 0  # newlines at other bracket depths are insignificant
        self.no_lambda_depth = -1  # `x => ...` is not a lambda at this depth (when/guard conditions)
        # formatter support: block depth of the first token on every line
        self.bd = -1
        self.line_depth: dict[int, int] = {}
        self.stmt_lines: set[int] = set()  # lines where a statement begins (for the formatter)
        self.cont_lines: set[int] = set()  # lines that continue an expression (for the formatter)
        self.stmt_stack = []  # spans of statements being parsed (for "block opened here" notes)
        self._last_line = -1
        self.in_foreign = None
        self.no_struct_lit = False

    # ------------------------------------------------------------ utilities
    def _visible(self, t: Token) -> bool:
        return t.kind != "newline" or t.depth == self.nl_depth

    @property
    def tok(self) -> Token:
        toks = self.toks
        while not self._visible(toks[self.p]) and self.p < len(toks) - 1:
            self.p += 1
        return toks[self.p]

    def peek(self, k=1) -> Token:
        self.tok
        i = self.p
        last = len(self.toks) - 1
        while k > 0 and i < last:
            i += 1
            if self._visible(self.toks[i]):
                k -= 1
        return self.toks[i]

    def at(self, text: str) -> bool:
        t = self.tok
        return t.text == text and t.kind in ("kw", "op")

    def split_angle(self):
        """In a type, `>>` (and `>=`, `>>=`) closing nested generics is really `>` followed
        by the rest: split the token so `List<Weak<A>>` parses."""
        t = self.tok
        if t.kind == "op" and t.text in (">>", ">=", ">>=") :
            import dataclasses
            first = dataclasses.replace(t, text=">", span=Span(t.span.file, t.span.start, t.span.start + 1))
            rest = dataclasses.replace(t, text=t.text[1:], span=Span(t.span.file, t.span.start + 1, t.span.end),
                                       space_before=False)
            self.toks[self.p:self.p + 1] = [first, rest]

    def at_kind(self, kind: str) -> bool:
        return self.tok.kind == kind

    def advance(self) -> Token:
        t = self.tok
        if t.kind not in ("newline", "eof"):
            line = t.span.line
            if line != self._last_line:
                if t.kind == "kw" and t.text in ("end", "otherwise", "recover"):
                    self.bd -= 1
                self.line_depth.setdefault(line, max(self.bd, 0))
            self._last_line = line
        if self.p < len(self.toks) - 1:
            self.p += 1
        return t

    def accept(self, text: str) -> Token | None:
        if self.at(text):
            return self.advance()
        return None

    def error(self, msg, span=None, help=None):
        self.r.error(msg, span or self.tok.span, help=help)
        raise ParseError(msg)

    def describe(self, t: Token) -> str:
        if t.kind == "newline":
            return "end of line"
        if t.kind == "eof":
            return "end of file"
        if t.kind == "kw":
            return f"keyword `{t.text}`"
        return f"`{t.text}`"

    def expect(self, text: str, help=None) -> Token:
        if self.at(text):
            return self.advance()
        self.error(f"expected `{text}` but found {self.describe(self.tok)}", help=help)

    def expect_ident(self, what="a name") -> Token:
        if self.tok.kind == "ident":
            return self.advance()
        help = None
        if self.tok.kind == "kw":
            help = f"`{self.tok.text}` is a reserved keyword and cannot be used as a name"
        self.error(f"expected {what} but found {self.describe(self.tok)}", help=help)

    def skip_newlines(self):
        while self.tok.kind == "newline":
            self.advance()

    def end_stmt(self):
        if self.tok.kind == "newline":
            self.advance()
            return
        if self.tok.kind == "eof" or self.at("end"):
            return
        help = None
        if self.tok.text == "then":
            help = "Soarer does not use `then`; start the block on the next line"
        elif self.tok.kind == "op" and self.tok.text == "=" :
            help = "did you mean `==` to compare values?"
        self.error(f"unexpected {self.describe(self.tok)} after statement", help=help)

    def sync(self):
        """Error recovery: skip to the start of the next statement."""
        depth = 0
        while self.tok.kind != "eof":
            if self.tok.kind == "newline" and depth <= 0:
                self.advance()
                return
            if self.tok.text in ("(", "[", "{") and self.tok.kind == "op":
                depth += 1
            if self.tok.text in (")", "]", "}") and self.tok.kind == "op":
                depth -= 1
            self.advance()

    # ------------------------------------------------------------ program
    def parse_module(self, name: str) -> A.Module:
        body = self.parse_block(top=True)
        return A.Module(name, self.src.path, body, self.src)

    def parse_block(self, terminators=("end",), top=False) -> list:
        self.bd += 1
        stmts = []
        self.skip_newlines()
        while True:
            if self.tok.kind == "eof":
                if not top:
                    want = " or ".join(f"`{t}`" for t in terminators)
                    notes = []
                    if self.stmt_stack:
                        opener = self.stmt_stack[-1]
                        notes.append((f"the block that is never closed starts here (line {opener.line})", opener))
                    self.r.error(f"unexpected end of file; expected {want} to close the block",
                                 self.tok.span, notes=notes,
                                 help="every `when`, `loop`, `each`, `task`, `object`, ... block is closed with `end`")
                    raise ParseError("eof")
                break
            if not top and self.tok.kind == "kw" and self.tok.text in terminators:
                break
            if top and self.at("end"):
                self.r.error("unexpected `end` with no open block", self.tok.span,
                             help="remove this `end`, or check for a missing `when`/`loop`/`task` above")
                self.advance()
                self.skip_newlines()
                continue
            try:
                s = self.parse_stmt()
                if s is not None:
                    stmts.append(s)
            except ParseError:
                self.sync()
            self.skip_newlines()
        return stmts

    # ------------------------------------------------------------ statements
    def parse_attrs(self) -> list:
        attrs = []
        while self.at("@"):
            start = self.advance().span
            name = self.expect_ident("an attribute name").text
            args = []
            if self.at("(") and not self.tok.space_before:
                self.advance()
                while not self.at(")"):
                    if self.tok.kind == "ident" and self.peek().is_(":"):
                        key = self.advance().text
                        self.advance()
                        args.append((key, self.parse_expr()))
                    else:
                        args.append(self.parse_expr())
                    if not self.accept(","):
                        break
                self.expect(")")
            attrs.append(A.Attribute(start.to(self.toks[self.p - 1].span), name, args))
            self.skip_newlines()
        return attrs

    def parse_stmt(self):
        self.stmt_lines.add(self.tok.span.line)
        self.stmt_stack.append(self.tok.span)
        try:
            return self._parse_stmt()
        finally:
            self.stmt_stack.pop()

    def _parse_stmt(self):
        t = self.tok
        if t.is_("@"):
            attrs = self.parse_attrs()
            s = self.parse_stmt()
            if isinstance(s, (A.FuncDecl, A.TypeDecl, A.EnumDecl, A.ForeignBlock)):
                s.attrs = attrs + s.attrs
            elif isinstance(s, A.Assign):
                s.attrs = attrs
            else:
                self.r.error("attributes can only be attached to declarations", attrs[0].span)
            return s
        if t.kind == "kw":
            m = getattr(self, "stmt_" + t.text, None)
            if m is not None:
                return m()
        return self.parse_simple_stmt()

    def parse_simple_stmt(self, inline=False):
        start = self.tok.span
        e = self.parse_expr()
        if self.at(","):
            targets = [e]
            while self.accept(","):
                targets.append(self.parse_expr())
            if not self.at("="):
                self.error("expected `=` after a list of assignment targets",
                           help="write `a, b = b, a` to assign several values at once")
            self.advance()
            val = self.parse_expr_list_as_tuple()
            if not inline:
                self.end_stmt()
            return A.Destructure(start.to(val.span), targets, val)
        if self.at(":") :
            self.advance()
            ty = self.parse_type()
            val = None
            if self.accept("="):
                val = self.parse_expr_list_as_tuple()
            if not inline:
                self.end_stmt()
            return A.Assign(start.to(self.toks[self.p - 1].span), e, val, None, ty)
        if self.at("="):
            self.advance()
            val = self.parse_expr_list_as_tuple()
            if not inline:
                self.end_stmt()
            return A.Assign(start.to(val.span), e, val)
        if self.tok.kind == "op" and self.tok.text in COMPOUND:
            op = COMPOUND[self.advance().text]
            val = self.parse_expr()
            if not inline:
                self.end_stmt()
            return A.Assign(start.to(val.span), e, val, op)
        if self.tok.kind == "op" and self.tok.text in ("++",):
            self.error("Soarer has no `++` operator", help="use `x += 1`")
        if not inline:
            if self.tok.kind not in ("newline", "eof") and not self.at("end"):
                help = None
                if isinstance(e, A.Name) and e.name in ("print", "println", "printf", "console", "puts", "echo"):
                    help = 'to print text use `show`, e.g. show "Hello"'
                elif isinstance(e, A.Name) and e.name in ("if", "else", "elif", "for", "def", "fn", "func",
                                                          "function", "return", "let", "var", "const", "class",
                                                          "struct", "enum", "import", "break", "continue", "try",
                                                          "catch", "switch", "case", "null", "nil", "None"):
                    help = _foreign_keyword_hint(e.name)
                self.error(f"unexpected {self.describe(self.tok)} after expression", help=help)
            self.end_stmt()
        if isinstance(e, A.Name) and e.name in ("break", "continue", "return", "None", "null", "nil", "pass"):
            self.r.error(f"`{e.name}` is not a Soarer keyword", e.span, help=_foreign_keyword_hint(e.name))
        return A.ExprStmt(e.span, e)

    def parse_expr_list_as_tuple(self):
        e = self.parse_expr()
        if self.at(","):
            items = [e]
            while self.accept(","):
                items.append(self.parse_expr())
            return A.TupleLit(e.span.to(items[-1].span), items)
        return e

    def stmt_show(self):
        start = self.advance().span
        args = []
        if self.tok.kind not in ("newline", "eof"):
            args.append(self.parse_expr())
            while self.accept(","):
                args.append(self.parse_expr())
        self.end_stmt()
        return A.Show(start, args)

    def stmt_ask(self):
        start = self.advance().span
        prompt = None
        if not self.at("into"):
            prompt = self.parse_expr()
        self.expect("into", help='write `ask "Question?" into variable`')
        target = self.parse_postfix(self.parse_primary())
        ty = None
        if isinstance(target, A.Name) and self.accept(":"):
            ty = self.parse_type()
        self.end_stmt()
        return A.Ask(start.to(target.span), prompt, target, ty)

    def parse_cond_block(self):
        """After a condition: either an inline statement or NEWLINE block."""
        if self.tok.kind == "newline":
            return None
        return self.parse_inline_stmt()

    def parse_inline_stmt(self):
        t = self.tok
        if t.kind == "kw" and t.text in ("give", "stop", "skip", "show", "fail", "free", "wait", "yield", "defer"):
            return getattr(self, "stmt_" + t.text)()
        return self.parse_simple_stmt()

    def stmt_when(self):
        kw = self.advance()
        start = kw.span
        saved = self.no_lambda_depth
        self.no_lambda_depth = kw.depth
        try:
            cond = self.parse_expr()
        finally:
            self.no_lambda_depth = saved
        if self.tok.kind != "newline":
            # inline form:  when x > 3 give x   or   when x > 3 => show x
            self.accept("=>")
            if self.at("end"):
                self.error("expected a statement after the condition")
            s = self.parse_inline_stmt()
            return A.When(start.to(s.span), [(cond, [s])], None)
        branches = [(cond, self.parse_block(("otherwise", "end")))]
        other = None
        while self.at("otherwise"):
            ot = self.advance()
            if self.at("when"):
                self.advance()
                c = self.parse_expr()
                branches.append((c, self.parse_block(("otherwise", "end"))))
            else:
                if self.tok.kind != "newline":
                    if other is None and self.tok.kind != "eof":
                        s = self.parse_inline_stmt() if not self.at("end") else None
                        other = [s] if s else []
                        self.skip_newlines()
                        if self.at("end"):
                            break
                        continue
                other = self.parse_block(("end", "otherwise"))
                if self.at("otherwise"):
                    self.error("`otherwise` without a condition must be the last branch", ot.span)
        end = self.expect("end")
        self.end_stmt()
        return A.When(start.to(end.span), branches, other)

    def stmt_loop(self):
        start = self.advance().span
        if self.tok.kind == "newline":
            body = self.parse_block()
            end = self.expect("end")
            self.end_stmt()
            return A.LoopWhile(start.to(end.span), None, body)
        if self.at("while") or self.at("until"):
            until = self.advance().text == "until"
            cond = self.parse_expr()
            body = self.parse_block()
            end = self.expect("end")
            self.end_stmt()
            return A.LoopWhile(start.to(end.span), cond, body, until)
        if self.tok.kind == "ident" and self.peek().is_("from"):
            var = self.advance()
            self.advance()
            lo = self.parse_expr()
            exclusive = False
            if self.at("until"):
                exclusive = True
                self.advance()
            else:
                self.expect("to", help="write `loop i from 1 to 10`")
            hi = self.parse_expr()
            step = None
            if self.accept("by"):
                step = self.parse_expr()
            body = self.parse_block()
            end = self.expect("end")
            self.end_stmt()
            return A.LoopRange(start.to(end.span), var.text, var.span, lo, hi, step, body, exclusive)
        count = self.parse_expr()
        self.expect("times", help="write `loop 10 times`, `loop i from 1 to 10`, `loop while cond` or `loop until cond`")
        body = self.parse_block()
        end = self.expect("end")
        self.end_stmt()
        return A.LoopTimes(start.to(end.span), count, body)

    def stmt_each(self, parallel=False):
        start = self.advance().span
        vars_ = []
        paren = self.accept("(")
        vars_.append((self.expect_ident("a loop variable").text, self.toks[self.p - 1].span))
        while self.accept(","):
            vars_.append((self.expect_ident("a loop variable").text, self.toks[self.p - 1].span))
        if paren:
            self.expect(")")
        self.expect("in", help="write `each item in list`")
        it = self.parse_expr()
        body = self.parse_block()
        end = self.expect("end")
        self.end_stmt()
        return A.Each(start.to(end.span), vars_, it, body, parallel)

    def parse_type_params(self):
        tps = []
        if self.at("<"):
            self.advance()
            while not self.at(">"):
                nt = self.expect_ident("a type parameter")
                bounds = []
                if self.accept(":"):
                    bounds.append(self.parse_type(allow_union=False))
                    while self.accept("+"):
                        bounds.append(self.parse_type(allow_union=False))
                tps.append(A.TypeParam(nt.span, nt.text, bounds))
                if not self.accept(","):
                    break
            self.expect(">")
        return tps

    def parse_params(self, allow_c_variadic=False):
        self.expect("(")
        params = []
        while not self.at(")"):
            self.skip_newlines()
            st = self.tok.span
            if self.at("...") and allow_c_variadic and self.peek().is_(")"):
                self.advance()
                params.append(A.Param(st, "...", None, variadic=True))
                break
            is_ref = bool(self.accept("ref"))
            variadic = bool(self.accept("..."))
            if self.at("me"):
                self.error("`me` is implicit inside methods; do not list it as a parameter")
            name = self.expect_ident("a parameter name")
            ty = None
            default = None
            if self.accept(":"):
                ty = self.parse_type()
                if self.accept("..."):  # `nums: int...` is the same as `...nums: int`
                    variadic = True
            if self.accept("="):
                default = self.parse_expr()
            params.append(A.Param(st.to(self.toks[self.p - 1].span), name.text, ty, default, is_ref, variadic))
            if not self.accept(","):
                break
        self.skip_newlines()
        self.expect(")")
        return params

    def stmt_task(self, owner=None, trait=False):
        if self.peek().is_("("):
            return self.parse_simple_stmt()  # anonymous task as expression statement
        start = self.advance().span
        if self.tok.kind == "op" and self.tok.text in OPERATOR_METHODS | {"!="}:
            nt = self.advance()
            name = nt.text
            if name == "[":
                self.expect("]")
                name = "[]"
                if self.at("=") and self.peek().is_("("):
                    self.advance()
                    name = "[]="
            if name == "!=":
                self.r.error("`!=` cannot be overloaded; it is derived from `==`", nt.span)
            name = "op" + name
            name_span = nt.span
        else:
            if owner is not None and self.tok.kind == "kw" and self.tok.text.isalpha() and \
                    self.tok.text not in ("task", "end") and self.peek().is_("("):
                nt = self.advance()  # methods may use keyword names: `arena.alloc()`
            else:
                nt = self.expect_ident("a task name")
            name, name_span = nt.text, nt.span
        tps = self.parse_type_params()
        params = self.parse_params(allow_c_variadic=self.in_foreign is not None)
        ret = None
        if self.accept("->"):
            ret = self.parse_type()
        elif self.at(":") and self.peek().kind in ("ident",):
            self.error("return types are written with `->`", help=f"write `task {name}(...) -> {self.peek().text}`")
        body = None
        if self.at("=>"):
            self.advance()
            e = self.parse_expr()
            body = [A.Give(e.span, e)]
            self.end_stmt()
            return A.FuncDecl(start.to(e.span), name, name_span, tps, params, ret, body, is_method=owner is not None,
                              owner=owner, foreign_lib=None)
        if self.in_foreign is not None:
            self.end_stmt()
            return A.FuncDecl(start.to(self.toks[self.p - 1].span), name, name_span, tps, params, ret, None,
                              foreign_lib=self.in_foreign)
        if trait:
            self.end_stmt()
            self.skip_newlines()
            if self.at("task") or self.at("end") or self.at("@"):
                return A.FuncDecl(start, name, name_span, tps, params, ret, None, is_method=True, owner=owner)
        body = self.parse_block()
        end = self.expect("end", help=f"close the task `{name}` with `end`")
        self.end_stmt()
        return A.FuncDecl(start.to(end.span), name, name_span, tps, params, ret, body,
                          is_method=owner is not None, owner=owner)

    def stmt_give(self):
        start = self.advance().span
        val = None
        if self.tok.kind not in ("newline", "eof") and not self.at("end"):
            val = self.parse_expr_list_as_tuple()
        self.end_stmt()
        return A.Give(start if val is None else start.to(val.span), val)

    def stmt_stop(self):
        t = self.advance()
        self.end_stmt()
        return A.Stop(t.span)

    def stmt_skip(self):
        t = self.advance()
        self.end_stmt()
        return A.Skip(t.span)

    def stmt_use(self):
        start = self.advance().span
        if self.tok.kind == "string":
            st = self.advance()
            path = "".join(p for p in st.parts if isinstance(p, str))
            alias = None
            if self.accept("as"):
                alias = self.expect_ident().text
            self.end_stmt()
            return A.UseDecl(start.to(st.span), [], alias, file=path)
        parts = [self.expect_ident("a module name").text]
        while self.accept("."):
            parts.append(self.expect_ident("a module name").text)
        alias = None
        if self.accept("as"):
            alias = self.expect_ident().text
        self.end_stmt()
        return A.UseDecl(start.to(self.toks[self.p - 1].span), parts, alias)

    def stmt_fixed(self):
        start = self.advance().span
        nt = self.expect_ident("a constant name")
        ty = None
        if self.accept(":"):
            ty = self.parse_type()
        self.expect("=", help="constants need a value: `fixed name = value`")
        val = self.parse_expr_list_as_tuple()
        self.end_stmt()
        return A.Assign(start.to(val.span), A.Name(nt.span, nt.text), val, None, ty, fixed=True)

    def parse_bases(self):
        bases = []
        if self.accept("from"):
            bases.append(self.parse_type(allow_union=False))
            while self.accept(","):
                bases.append(self.parse_type(allow_union=False))
        return bases

    def parse_type_body(self, decl: A.TypeDecl):
        self.skip_newlines()
        self.bd += 1
        while not self.at("end"):
            if self.tok.kind == "eof":
                self.error(f"unexpected end of file inside `{decl.name}`; expected `end`")
            try:
                attrs = self.parse_attrs()
                if self.at("task"):
                    f = self.stmt_task(owner=decl, trait=decl.kind == "trait")
                    f.attrs = attrs
                    decl.methods.append(f)
                elif self.at("fixed") or self.tok.kind == "ident":
                    fixed = bool(self.accept("fixed"))
                    nt = self.expect_ident("a field name")
                    ty = None
                    default = None
                    if self.accept(":"):
                        ty = self.parse_type()
                    if self.accept("="):
                        default = self.parse_expr()
                    if ty is None and default is None:
                        self.error(f"field `{nt.text}` needs a type or a default value",
                                   nt.span, help=f"write `{nt.text}: int` or `{nt.text} = 0`")
                    fd = A.FieldDecl(nt.span, nt.text, ty, default, fixed)
                    fd.attrs = attrs
                    decl.fields.append(fd)
                    self.end_stmt()
                else:
                    self.error(f"unexpected {self.describe(self.tok)} inside `{decl.kind} {decl.name}`",
                               help="type bodies contain fields (`name: type` or `name = value`) and tasks")
            except ParseError:
                self.sync()
            self.skip_newlines()
        end = self.expect("end")
        self.end_stmt()
        decl.span = decl.span.to(end.span)
        return decl

    def _type_decl(self, kind):
        start = self.advance().span
        nt = self.expect_ident(f"a {kind} name")
        if nt.text[0].islower():
            self.r.warning(f"{kind} names conventionally start with an uppercase letter", nt.span, code="style")
        tps = self.parse_type_params()
        bases = self.parse_bases()
        decl = A.TypeDecl(start, kind, nt.text, nt.span, tps, bases, [], [])
        return self.parse_type_body(decl)

    def stmt_object(self):
        return self._type_decl("object")

    def stmt_shape(self):
        return self._type_decl("shape")

    def stmt_trait(self):
        return self._type_decl("trait")

    def stmt_choices(self):
        start = self.advance().span
        nt = self.expect_ident("an enumeration name")
        base = None
        if self.accept(":"):
            base = self.parse_type()
        self.skip_newlines()
        variants = []
        methods = []
        self.bd += 1
        while not self.at("end"):
            if self.tok.kind == "eof":
                self.error("unexpected end of file; expected `end`")
            if self.at("task") or self.tok.is_("@"):
                m = self.parse_stmt()
                if isinstance(m, A.FuncDecl):
                    methods.append(m)
                else:
                    self.r.error("only tasks can be declared inside `choices` besides the choices themselves",
                                 m.span)
                self.skip_newlines()
                continue
            vt = self.expect_ident("a choice name")
            val = None
            fields = None
            if self.at("("):
                fields = self.parse_params()
            if self.accept("="):
                val = self.parse_expr()
            variants.append(A.Variant(vt.span, vt.text, val, fields))
            if not self.accept(","):
                self.end_stmt()
            self.skip_newlines()
        end = self.expect("end")
        self.end_stmt()
        d = A.EnumDecl(start.to(end.span), nt.text, nt.span, variants, base)
        d.methods = methods
        return d

    def stmt_alias(self):
        start = self.advance().span
        nt = self.expect_ident("an alias name")
        tps = self.parse_type_params()
        self.expect("=")
        ty = self.parse_type()
        self.end_stmt()
        return A.AliasDecl(start.to(ty.span), nt.text, tps, ty)

    def parse_pattern(self):
        st = self.tok.span
        if self.at("default"):
            self.advance()
            return A.PWild(st)
        if self.tok.kind == "ident" and self.tok.text == "_":
            self.advance()
            return A.PWild(st)
        if self.at("empty"):
            self.advance()
            return A.PEmpty(st)
        if self.at("("):
            self.advance()
            items = []
            while not self.at(")"):
                items.append(self.parse_pattern())
                if not self.accept(","):
                    break
            self.expect(")")
            return A.PTuple(st.to(self.toks[self.p - 1].span), items)
        if self.tok.kind == "ident":
            # binding, typed binding, variant, qualified variant or a constant
            if self.peek().is_(":") :
                nt = self.advance()
                self.advance()
                ty = self.parse_type(allow_union=False)
                return A.PBind(nt.span.to(ty.span), nt.text, ty)
            if self.peek().is_(".") and self.peek(2).kind == "ident":
                enum = self.advance().text
                self.advance()
                vt = self.advance()
                subs = self._variant_subpats()
                return A.PVariant(st.to(self.toks[self.p - 1].span), vt.text, enum, subs)
            if self.peek().is_("("):
                vt = self.advance()
                subs = self._variant_subpats()
                return A.PVariant(st.to(self.toks[self.p - 1].span), vt.text, None, subs)
            if not (self.peek().kind == "op" and self.peek().text in ("..", "..<")):
                nt = self.advance()
                return A.PBind(nt.span, nt.text)
        lo = self.parse_expr(min_prec=7)
        if self.at("..") or self.at("..<"):
            inclusive = self.advance().text == ".."
            hi = self.parse_expr(min_prec=7)
            return A.PRange(lo.span.to(hi.span), lo, hi, inclusive)
        return A.PValue(lo.span, lo)

    def _variant_subpats(self):
        if not self.at("("):
            return None
        self.advance()
        subs = []
        while not self.at(")"):
            subs.append(self.parse_pattern())
            if not self.accept(","):
                break
        self.expect(")")
        return subs

    def parse_arm(self, expr_arms=False):
        st = self.tok.span
        pats = [self.parse_pattern()]
        while self.accept(","):
            pats.append(self.parse_pattern())
        guard = None
        kw = self.accept("when")
        if kw:
            saved = self.no_lambda_depth
            self.no_lambda_depth = kw.depth
            try:
                guard = self.parse_expr()
            finally:
                self.no_lambda_depth = saved
        self.expect("=>", help="each match arm is written `pattern => statement`")
        if expr_arms:
            body = self.parse_expr()
            self.end_stmt()
        elif self.tok.kind == "newline":
            body = self.parse_block()
            self.expect("end", help="a multi-line match arm is closed with `end`")
            self.end_stmt()
        else:
            body = [self.parse_inline_stmt()]
        return A.MatchArm(st.to(self.toks[self.p - 1].span), pats, guard, body)

    def stmt_match(self):
        start = self.advance().span
        subject = self.parse_expr()
        self.skip_newlines()
        arms = []
        self.bd += 1
        while not self.at("end"):
            if self.tok.kind == "eof":
                self.error("unexpected end of file inside `match`; expected `end`")
            try:
                arms.append(self.parse_arm())
            except ParseError:
                self.sync()
            self.skip_newlines()
        end = self.expect("end")
        self.end_stmt()
        return A.Match(start.to(end.span), subject, arms)

    def stmt_attempt(self):
        start = self.advance().span
        body = self.parse_block(("recover", "end"))
        name = None
        rec = []
        if self.accept("recover"):
            if self.tok.kind == "ident":
                name = self.advance().text
            rec = self.parse_block()
        end = self.expect("end")
        self.end_stmt()
        return A.Attempt(start.to(end.span), body, name, rec)

    def stmt_defer(self):
        start = self.advance().span
        if self.tok.kind == "newline":
            body = self.parse_block()
            end = self.expect("end")
            self.end_stmt()
            return A.Defer(start.to(end.span), A.Block(start, body))
        s = self.parse_inline_stmt()
        return A.Defer(start.to(s.span), s)

    def stmt_parallel(self):
        start = self.tok.span
        if self.peek().is_("each"):
            self.advance()
            s = self.stmt_each(parallel=True)
            s.span = start.to(s.span)
            return s
        if self.peek().is_("loop"):
            self.advance()
            s = self.stmt_loop()
            if not isinstance(s, A.LoopRange):
                self.r.error("`parallel loop` needs a range: `parallel loop i from 0 to n`", s.span)
                return s
            # parallel range loop is represented as parallel each over a range
            rng = A.RangeExpr(s.start.span.to(s.stop.span), s.start, s.stop, not s.exclusive)
            if s.step is not None:
                self.r.error("`parallel loop` does not support `by`", s.step.span)
            return A.Each(start.to(s.span), [(s.var, s.var_span)], rng, s.body, True)
        self.advance()
        body = self.parse_block()
        end = self.expect("end")
        self.end_stmt()
        return A.Parallel(start.to(end.span), body)

    def stmt_unsafe(self):
        start = self.advance().span
        body = self.parse_block()
        end = self.expect("end")
        self.end_stmt()
        return A.Unsafe(start.to(end.span), body)

    def stmt_free(self):
        start = self.advance().span
        e = self.parse_expr()
        self.end_stmt()
        return A.Free(start.to(e.span), e)

    def stmt_fail(self):
        start = self.advance().span
        e = self.parse_expr()
        self.end_stmt()
        return A.Fail(start.to(e.span), e)

    def stmt_yield(self):
        start = self.advance().span
        e = self.parse_expr()
        self.end_stmt()
        return A.Yield(start.to(e.span), e)

    def stmt_wait(self):
        start = self.advance().span
        e = self.parse_expr()
        self.end_stmt()
        return A.Wait(start.to(e.span), e)

    def stmt_foreign(self):
        start = self.advance().span
        lib = None
        if self.tok.kind == "string":
            lib = "".join(p for p in self.advance().parts if isinstance(p, str))
        self.skip_newlines()
        funcs = []
        self.in_foreign = lib or ""
        try:
            self.bd += 1
            while not self.at("end"):
                if self.tok.kind == "eof":
                    self.error("unexpected end of file inside `foreign`; expected `end`")
                try:
                    attrs = self.parse_attrs()
                    if not self.at("task"):
                        self.error("a `foreign` block may only contain task signatures")
                    f = self.stmt_task()
                    f.attrs = attrs
                    funcs.append(f)
                except ParseError:
                    self.sync()
                self.skip_newlines()
        finally:
            self.in_foreign = None
        end = self.expect("end")
        self.end_stmt()
        return A.ForeignBlock(start.to(end.span), lib, funcs)

    # also allow keyword-led expression statements
    def stmt_value(self):
        return self.parse_simple_stmt()

    def stmt_me(self):
        return self.parse_simple_stmt()

    def stmt_otherwise(self):
        self.error("`otherwise` without a matching `when`")

    def stmt_recover(self):
        self.error("`recover` without a matching `attempt`")

    def stmt_end(self):
        self.error("unexpected `end`")

    # ------------------------------------------------------------ types
    def parse_type(self, allow_union=True) -> A.TypeExpr:
        t = self.parse_type_postfix()
        if allow_union and self.at("|"):
            opts = [t]
            while self.accept("|"):
                opts.append(self.parse_type_postfix())
            return A.TUnion(t.span.to(opts[-1].span), opts)
        return t

    def parse_type_postfix(self):
        t = self.parse_type_atom()
        while self.at("?") :
            q = self.advance()
            t = A.TOptional(t.span.to(q.span), t)
        return t

    def parse_type_atom(self) -> A.TypeExpr:
        st = self.tok.span
        if self.at("*"):
            self.advance()
            inner = self.parse_type_postfix()
            return A.TPtr(st.to(inner.span), inner)
        if self.at("["):
            self.advance()
            # [N]T  fixed array   vs   [T]  list
            if self.tok.kind == "int" and self.peek().is_("]"):
                n = self.advance()
                self.expect("]")
                elem = self.parse_type_postfix()
                return A.TArray(st.to(elem.span), elem, A.IntLit(n.span, n.value))
            if self.tok.kind == "ident" and self.peek().is_("]") and self.tok.text.isupper() and \
                    self.peek(2).kind in ("ident", "op") and self.peek(2).text not in (")", ",", "=", "]", ">", "|", "?"):
                n = self.advance()
                self.expect("]")
                elem = self.parse_type_postfix()
                return A.TArray(st.to(elem.span), elem, A.Name(n.span, n.text))
            elem = self.parse_type()
            end = self.expect("]")
            return A.TList(st.to(end.span), elem)
        if self.at("{"):
            self.advance()
            k = self.parse_type()
            if self.accept(":"):
                v = self.parse_type()
                end = self.expect("}")
                return A.TMap(st.to(end.span), k, v)
            end = self.expect("}")
            return A.TSet(st.to(end.span), k)
        if self.at("("):
            self.advance()
            elems = []
            while not self.at(")"):
                elems.append(self.parse_type())
                if not self.accept(","):
                    break
            end = self.expect(")")
            if len(elems) == 1:
                return elems[0]
            return A.TTuple(st.to(end.span), elems)
        if self.at("task"):
            self.advance()
            self.expect("(")
            ps = []
            while not self.at(")"):
                ps.append(self.parse_type())
                if not self.accept(","):
                    break
            self.expect(")")
            ret = None
            if self.accept("->"):
                ret = self.parse_type()
            return A.TFunc(st.to(self.toks[self.p - 1].span), ps, ret)
        if self.tok.kind == "ident":
            nt = self.advance()
            module = None
            name = nt.text
            if self.at(".") and self.peek().kind == "ident":
                self.advance()
                module = name
                name = self.advance().text
            args = []
            if self.at("<"):
                self.advance()
                while not self.at(">"):
                    args.append(self.parse_type())
                    self.split_angle()
                    if not self.accept(","):
                        break
                self.split_angle()
                self.expect(">")
            return A.TName(st.to(self.toks[self.p - 1].span), name, args, module)
        self.error(f"expected a type but found {self.describe(self.tok)}",
                   help="types look like `int`, `float`, `str`, `[int]`, `{str: int}`, `Player`, `int?`")

    # ------------------------------------------------------------ expressions
    def parse_expr(self, min_prec=0) -> A.Expr:
        left = self.parse_unary()
        while True:
            t = self.tok
            if t.kind not in ("op", "kw"):
                break
            op = t.text
            prec = BINARY_PREC.get(op)
            if prec is None or prec < min_prec:
                break
            if op == "not" or (t.kind == "op" and op in ("and", "or")):
                break
            if t.kind == "kw" and op not in ("and", "or", "is", "in", "as"):
                break
            self.advance()
            if op == "as":
                ty = self.parse_type(allow_union=False)
                left = A.Cast(left.span.to(ty.span), left, ty)
                continue
            if op == "is":
                if self.at("empty"):
                    e = self.advance()
                    left = A.IsExpr(left.span.to(e.span), left, None)
                elif self.at("not") and self.peek().is_("empty"):
                    self.advance()
                    e = self.advance()
                    left = A.Unary(left.span.to(e.span), "not", A.IsExpr(left.span.to(e.span), left, None))
                else:
                    ty = self.parse_type(allow_union=False)
                    left = A.IsExpr(left.span.to(ty.span), left, ty)
                continue
            next_min = prec if op == "**" else prec + 1
            right = self.parse_expr(next_min)
            if op in ("..", "..<"):
                left = A.RangeExpr(left.span.to(right.span), left, right, op == "..")
            else:
                left = A.Binary(left.span.to(right.span), op, left, right)
        return left

    def parse_unary(self) -> A.Expr:
        t = self.tok
        st = t.span
        if t.is_("not"):
            self.advance()
            e = self.parse_expr(NOT_PREC)
            return A.Unary(st.to(e.span), "not", e)
        if t.is_("-") or t.is_("~"):
            self.advance()
            e = self.parse_expr(UNARY_PREC)
            if isinstance(e, A.IntLit) and t.text == "-":
                return A.IntLit(st.to(e.span), -e.value)
            if isinstance(e, A.FloatLit) and t.text == "-":
                return A.FloatLit(st.to(e.span), -e.value)
            return A.Unary(st.to(e.span), t.text, e)
        if t.is_("!"):
            self.error("use `not` for logical negation", help="write `not done` instead of `!done`")
        if t.is_("address"):
            self.advance()
            e = self.parse_expr(UNARY_PREC)
            return A.AddressOf(st.to(e.span), e)
        if t.is_("value"):
            self.advance()
            e = self.parse_expr(UNARY_PREC)
            return A.Deref(st.to(e.span), e)
        if t.is_("alloc"):
            self.advance()
            ty = self.parse_type(allow_union=False)
            count = None
            if self.accept(","):
                count = self.parse_expr(UNARY_PREC)
            return A.Alloc(st.to(self.toks[self.p - 1].span), ty, count)
        if t.is_("sizeof"):
            self.advance()
            paren = self.accept("(")
            ty = self.parse_type()
            if paren:
                self.expect(")")
            return A.SizeOf(st.to(self.toks[self.p - 1].span), ty)
        if t.is_("wait"):
            self.advance()
            e = self.parse_expr(UNARY_PREC)
            return A.WaitExpr(st.to(e.span), e)
        return self.parse_postfix(self.parse_primary())

    def parse_args(self):
        self.expect("(")
        args = []
        while True:
            self.skip_newlines()
            if self.at(")"):
                break
            st = self.tok.span
            name = None
            is_ref = False
            spread = False
            if self.tok.kind == "ident" and self.peek().is_(":"):
                name = self.advance().text
                self.advance()
            if self.accept("ref"):
                is_ref = True
            if self.accept("..."):
                spread = True
            v = self.parse_expr()
            args.append(A.Arg(st.to(v.span), v, name, is_ref, spread))
            self.skip_newlines()
            if not self.accept(","):
                break
        self.skip_newlines()
        self.expect(")", help="arguments are separated by commas")
        return args

    def try_type_args(self):
        """Speculatively parse `<T, U>` followed by `(`."""
        save = self.p
        nerr = len(self.r.diags)
        quiet = self.r.quiet
        self.r.quiet = True
        try:
            self.advance()
            args = []
            while not self.at(">"):
                args.append(self.parse_type())
                self.split_angle()
                if not self.accept(","):
                    break
            self.split_angle()
            self.expect(">")
            if self.at("(") and not self.tok.space_before:
                return args
        except (ParseError, CompileError):
            pass
        finally:
            self.r.quiet = quiet
            del self.r.diags[nerr:]
        self.p = save
        return None

    def parse_postfix(self, e: A.Expr) -> A.Expr:
        while True:
            t = self.tok
            if t.is_("(") and not t.space_before:
                args = self.parse_args()
                e = A.Call(e.span.to(self.toks[self.p - 1].span), e, args)
            elif t.is_("<") and not t.space_before and isinstance(e, (A.Name, A.Member)):
                targs = self.try_type_args()
                if targs is None:
                    break
                args = self.parse_args()
                e = A.Call(e.span.to(self.toks[self.p - 1].span), e, args, targs)
            elif t.is_("[") and not t.space_before:
                self.advance()
                idx = self.parse_expr()
                end = self.expect("]")
                e = A.Index(e.span.to(end.span), e, idx)
            elif t.is_("."):
                self.advance()
                if self.tok.kind == "int":  # tuple field  t.0
                    nt = self.advance()
                    e = A.Member(e.span.to(nt.span), e, str(nt.value), nt.span)
                    continue
                if self.tok.kind == "float":  # t.0.1 lexed as float
                    a, _, b = self.tok.text.partition(".")
                    if not (a.isascii() and a.isdigit() and b.isascii() and b.isdigit()):
                        self.error(f"expected a field or method name but found {self.describe(self.tok)}",
                                   help="tuple fields are numbered: `t.0`, `t.1`")
                    nt = self.advance()
                    e = A.Member(e.span.to(nt.span), e, a, nt.span)
                    e = A.Member(e.span.to(nt.span), e, b, nt.span)
                    continue
                if self.tok.kind == "kw" and self.tok.text in ("value", "free", "alloc", "to", "from", "in",
                                                               "times", "end", "default", "empty", "wait",
                                                               "show", "match", "is", "until", "into"):
                    nt = self.advance()  # allow keywords as member names (e.g. map.value)
                else:
                    nt = self.expect_ident("a field or method name")
                e = A.Member(e.span.to(nt.span), e, nt.text, nt.span)
            else:
                break
        return e

    def parse_primary(self) -> A.Expr:
        t = self.tok
        st = t.span
        k = t.kind
        if k == "int":
            self.advance()
            return A.IntLit(st, t.value)
        if k == "float":
            self.advance()
            return A.FloatLit(st, t.value)
        if k == "char":
            self.advance()
            return A.CharLit(st, t.value)
        if k == "string":
            self.advance()
            return self.string_expr(t)
        if k == "ident":
            if self.peek().is_("=>") and t.depth != self.no_lambda_depth:
                self.advance()
                self.advance()
                body = self.parse_expr()
                return A.Lambda(st.to(body.span), [A.Param(st, t.text, None)], body)
            self.advance()
            return A.Name(st, t.text)
        if k == "kw":
            if t.text in ("true", "false"):
                self.advance()
                return A.BoolLit(st, t.text == "true")
            if t.text == "empty":
                self.advance()
                return A.EmptyLit(st)
            if t.text == "me":
                self.advance()
                return A.Me(st)
            if t.text == "task":
                return self.parse_block_lambda()
            if t.text == "match":
                return self.parse_match_expr()
            if t.text == "when":
                return self.parse_when_expr()
        if t.is_("("):
            if self.is_lambda_params():
                return self.parse_paren_lambda()
            self.advance()
            self.skip_newlines()
            if self.at(")"):
                end = self.advance()
                return A.TupleLit(st.to(end.span), [])
            e = self.parse_expr()
            self.skip_newlines()
            if self.at(","):
                items = [e]
                while self.accept(","):
                    self.skip_newlines()
                    if self.at(")"):
                        break
                    items.append(self.parse_expr())
                end = self.expect(")")
                return A.TupleLit(st.to(end.span), items)
            self.expect(")")
            return e
        if t.is_("["):
            self.advance()
            items = []
            while True:
                self.skip_newlines()
                if self.at("]"):
                    break
                items.append(self.parse_expr())
                self.skip_newlines()
                if not self.accept(","):
                    break
            self.skip_newlines()
            end = self.expect("]")
            return A.ListLit(st.to(end.span), items)
        if t.is_("{"):
            self.advance()
            self.skip_newlines()
            if self.at("}"):
                end = self.advance()
                return A.MapLit(st.to(end.span), [], [])
            first = self.parse_expr()
            if self.accept(":"):
                keys, vals = [first], [self.parse_expr()]
                while self.accept(","):
                    self.skip_newlines()
                    if self.at("}"):
                        break
                    keys.append(self.parse_expr())
                    self.expect(":")
                    vals.append(self.parse_expr())
                self.skip_newlines()
                end = self.expect("}")
                return A.MapLit(st.to(end.span), keys, vals)
            items = [first]
            while self.accept(","):
                self.skip_newlines()
                if self.at("}"):
                    break
                items.append(self.parse_expr())
            self.skip_newlines()
            end = self.expect("}")
            return A.SetLit(st.to(end.span), items)
        help = None
        if t.kind == "newline":
            msg = "expected an expression but the line ended"
        else:
            msg = f"expected an expression but found {self.describe(t)}"
            if t.kind == "kw":
                help = f"`{t.text}` is a keyword and cannot be used here"
        self.error(msg, help=help)

    def is_lambda_params(self) -> bool:
        j = self.p + 1
        depth = 1
        while j < len(self.toks):
            tk = self.toks[j]
            if tk.kind == "op" and tk.text in ("(", "[", "{"):
                depth += 1
            elif tk.kind == "op" and tk.text in (")", "]", "}"):
                depth -= 1
                if depth == 0:
                    break
            elif tk.kind == "eof" or (tk.kind == "newline" and tk.depth < self.toks[self.p].depth):
                return False
            j += 1
        j += 1
        while j < len(self.toks) and self.toks[j].kind == "newline" and not self._visible(self.toks[j]):
            j += 1
        nxt = self.toks[j] if j < len(self.toks) else None
        # in `when (a > b) => ...` the arrow belongs to the `when`, not to a lambda
        return nxt is not None and nxt.kind == "op" and nxt.text in ("=>", "->") and \
            not (nxt.text == "=>" and nxt.depth == self.no_lambda_depth)

    def parse_paren_lambda(self):
        st = self.tok.span
        params = self.parse_params()
        ret = None
        if self.accept("->"):
            ret = self.parse_type()
        self.expect("=>")
        body = self.parse_expr()
        return A.Lambda(st.to(body.span), params, body, ret)

    def parse_block_lambda(self):
        kw = self.advance()
        st = kw.span
        params = self.parse_params()
        saved = self.nl_depth
        self.nl_depth = kw.depth
        try:
            ret = None
            if self.accept("->"):
                ret = self.parse_type()
            if self.accept("=>"):
                body = self.parse_expr()
                return A.Lambda(st.to(body.span), params, body, ret)
            bd = self.bd
            body = self.parse_block()
            end = self.expect("end")
            # advance() lowers the block depth only for an `end` that starts a line; an empty
            # lambda written on one line (`task() end`) would otherwise leave it one too deep
            self.bd = bd
        finally:
            self.nl_depth = saved
        return A.Lambda(st.to(end.span), params, body, ret, is_block=True)

    def parse_match_expr(self):
        st = self.advance().span
        subject = self.parse_expr()
        self.skip_newlines()
        arms = []
        self.bd += 1
        while not self.at("end"):
            if self.tok.kind == "eof":
                self.error("unexpected end of file inside `match`")
            arms.append(self.parse_arm(expr_arms=True))
            self.skip_newlines()
        end = self.expect("end")
        return A.MatchExpr(st.to(end.span), subject, arms)

    def parse_when_expr(self):
        # value form:  when cond => a otherwise b
        kw = self.advance()
        st = kw.span
        saved = self.no_lambda_depth
        self.no_lambda_depth = kw.depth
        try:
            cond = self.parse_expr()
        finally:
            self.no_lambda_depth = saved
        self.expect("=>", help="a `when` expression is written `when cond => a otherwise b`")
        a = self.parse_expr()
        # a long `when` expression may continue on the next line with `otherwise`
        if self.tok.kind == "newline" and self.peek().is_("otherwise"):
            self.advance()
            self.cont_lines.add(self.tok.span.line)
        # advance() lowers the block depth for an `otherwise` that starts a line, as for a
        # `when` statement's branch; an expression's `otherwise` opens no block, so undo it
        bd = self.bd
        self.expect("otherwise")
        self.bd = bd
        b = self.parse_expr()
        return A.WhenExpr(st.to(b.span), cond, a, b)

    def string_expr(self, t: Token) -> A.Expr:
        if len(t.parts) == 1 and isinstance(t.parts[0], str):
            return A.StrLit(t.span, t.parts[0])
        parts = []
        for p in t.parts:
            if isinstance(p, str):
                parts.append(p)
            else:
                srcs, off = p
                lx = Lexer(self.src, self.r, base=off, text=srcs)
                toks = lx.lex()
                sub = Parser(toks, self.src, self.r)
                e = sub.parse_expr()
                sub.skip_newlines()
                if sub.tok.kind != "eof":
                    self.r.error("unexpected text inside `${...}`", sub.tok.span)
                parts.append(e)
        return A.Interp(t.span, parts)


def _foreign_keyword_hint(name: str) -> str:
    return {
        "if": "Soarer uses `when cond ... otherwise ... end`",
        "else": "Soarer uses `otherwise`",
        "elif": "Soarer uses `otherwise when cond`",
        "for": "Soarer uses `each x in items` or `loop i from 1 to 10`",
        "def": "Soarer declares functions with `task name(params) ... end`",
        "fn": "Soarer declares functions with `task name(params) ... end`",
        "func": "Soarer declares functions with `task name(params) ... end`",
        "function": "Soarer declares functions with `task name(params) ... end`",
        "return": "Soarer returns values with `give value`",
        "let": "Soarer declares variables by assigning: `x = 5`",
        "var": "Soarer declares variables by assigning: `x = 5`",
        "const": "Soarer declares constants with `fixed name = value`",
        "class": "Soarer declares classes with `object Name ... end`",
        "struct": "Soarer declares value types with `shape Name ... end`",
        "enum": "Soarer declares enumerations with `choices Name ... end`",
        "import": "Soarer imports modules with `use name`",
        "break": "Soarer leaves a loop with `stop`",
        "continue": "Soarer jumps to the next iteration with `skip`",
        "try": "Soarer handles errors with `attempt ... recover err ... end`",
        "catch": "Soarer handles errors with `attempt ... recover err ... end`",
        "switch": "Soarer uses `match value ... end`",
        "case": "Soarer uses `match value` with arms `pattern => statement`",
        "null": "Soarer uses `empty` for missing values",
        "nil": "Soarer uses `empty` for missing values",
        "None": "Soarer uses `empty` for missing values",
        "pass": "an empty block is allowed in Soarer; just write nothing",
    }.get(name, "")


def parse_source(src: SourceFile, reporter: Reporter, module_name: str = "main") -> A.Module:
    toks = Lexer(src, reporter).lex()
    p = Parser(toks, src, reporter)
    return p.parse_module(module_name)
