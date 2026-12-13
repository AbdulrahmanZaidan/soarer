"""Lexer for Soarer.

Newlines are significant (they end statements) except inside (), [] and {},
after a trailing binary operator or comma, or before a line that starts with
'.' (method chains).  Comments start with `--`; block comments are `-[ ... ]-`.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .diagnostics import Reporter, SourceFile, Span

KEYWORDS = {
    # mandated by the language brief
    "show", "ask", "into", "when", "otherwise", "loop", "times", "from", "to",
    "while", "until", "each", "in", "task", "give", "stop", "skip", "use",
    "fixed", "object", "shape", "choices", "empty", "wait", "address", "value",
    "alloc", "free", "ref", "sizeof", "unsafe", "match", "default", "attempt",
    "recover", "defer", "parallel", "end",
    # additional keywords (kept deliberately small)
    "and", "or", "not", "true", "false", "as", "is", "me", "trait", "foreign",
    "fail", "yield", "by", "alias",
}

# multi-char operators, longest first
OPERATORS = [
    "..<", "**=", "<<=", ">>=", "...",
    "=>", "->", "==", "!=", "<=", ">=", "+=", "-=", "*=", "/=", "%=", "&=", "|=",
    "^=", "<<", ">>", "**", "..", "??",
    "+", "-", "*", "/", "%", "=", "<", ">", "(", ")", "[", "]", "{", "}", ",",
    ".", ":", "&", "|", "^", "~", "@", "?", "!",
]

# number literals use ASCII digits only: str.isdigit() also accepts characters such as
# `²` that int() rejects, which crashed the compiler
DIGITS = frozenset("0123456789")

# a line ending in one of these continues on the next line
CONTINUATION = {
    "+", "-", "*", "/", "%", "=", "==", "!=", "<", "<=", ">=", "and", "or",
    "not", ",", "->", "+=", "-=", "*=", "/=", "%=", "&", "|", "^", "<<",
    "**", "..", "..<", "??", "(", "[", "{", ".", "&=", "|=", "^=", "as", "is",
}


@dataclass
class Token:
    kind: str  # 'ident','int','float','string','char','kw','op','newline','eof'
    text: str
    span: Span
    value: object = None
    # for strings: list of parts; str for literal text, (src, offset) for ${expr}
    parts: list = field(default_factory=list)
    space_before: bool = False
    depth: int = 0  # bracket nesting depth where the token appears

    def is_(self, kind_or_text: str) -> bool:
        return self.text == kind_or_text and self.kind in ("kw", "op")

    def __repr__(self):
        return f"Token({self.kind},{self.text!r})"


class Lexer:
    def __init__(self, src: SourceFile, reporter: Reporter, base: int = 0, text: str | None = None):
        self.src = src
        self.r = reporter
        self.text = src.text if text is None else text
        self.base = base  # absolute offset of self.text[0] within src
        self.i = 0
        self.tokens: list[Token] = []
        self.depth = 0

    def span(self, a: int, b: int) -> Span:
        return Span(self.src, self.base + a, self.base + b)

    def error(self, msg, a, b=None, help=None):
        self.r.error(msg, self.span(a, b if b is not None else a + 1), help=help)

    def add(self, kind, text, a, b, value=None, parts=None, space=False):
        t = Token(kind, text, self.span(a, b), value, parts or [], space, self.depth)
        self.tokens.append(t)
        return t

    def newline(self, at: int):
        # Newlines inside brackets are kept (tagged with their depth) so that block
        # lambdas such as `spawn(task() ... end)` can use them; the parser ignores
        # newlines whose depth differs from the block it is parsing.
        if not self.tokens or self.tokens[-1].kind == "newline":
            return
        last = self.tokens[-1]
        if last.kind in ("op", "kw") and last.text in CONTINUATION:
            return
        self.add("newline", "\\n", at, at + 1)

    def lex(self) -> list[Token]:
        t = self.text
        n = len(t)
        space = False
        while self.i < n:
            c = t[self.i]
            if c == "\n":
                self.newline(self.i)
                self.i += 1
                space = True
                continue
            if c in " \t\r":
                self.i += 1
                space = True
                continue
            if c == "\\" and self.i + 1 < n and t[self.i + 1] == "\n":
                self.i += 2
                continue
            if t.startswith("-[", self.i):
                end = t.find("]-", self.i + 2)
                if end < 0:
                    self.error("unterminated block comment", self.i, self.i + 2,
                               help="block comments are written -[ ... ]-")
                    self.i = n
                else:
                    self.i = end + 2
                space = True
                continue
            if t.startswith("--", self.i):
                end = t.find("\n", self.i)
                self.i = n if end < 0 else end
                space = True
                continue
            # method chain continuation: newline followed by '.' (not '..')
            if c == "." and self.tokens and self.tokens[-1].kind == "newline" \
                    and not t.startswith("..", self.i):
                self.tokens.pop()
            start = self.i
            if c.isalpha() or c == "_":
                while self.i < n and (t[self.i].isalnum() or t[self.i] == "_"):
                    self.i += 1
                word = t[start:self.i]
                if word == "r" and self.i < n and t[self.i] == '"':
                    self.lex_string(start, raw=True, space=space)
                else:
                    self.add("kw" if word in KEYWORDS else "ident", word, start, self.i, space=space)
            elif c in DIGITS:
                self.lex_number(space)
            elif c == '"':
                self.lex_string(start, raw=False, space=space)
            elif c == "'":
                self.lex_char(space)
            else:
                for op in OPERATORS:
                    if t.startswith(op, self.i):
                        self.i += len(op)
                        if op in "([{":
                            self.depth += 1
                        elif op in ")]}":
                            self.depth = max(0, self.depth - 1)
                        self.add("op", op, start, self.i, space=space)
                        break
                else:
                    hint = None
                    if c == ";":
                        hint = "Soarer does not use semicolons; put each statement on its own line"
                    elif c == "#":
                        hint = "comments in Soarer start with `--`"
                    elif c == "`":
                        hint = "strings use double quotes, e.g. \"text\""
                    self.error(f"unexpected character `{c}`", start, help=hint)
                    self.i += 1
            space = False
        self.newline(n)
        self.depth = 0
        self.newline(n)
        self.add("eof", "<end of file>", n, n)
        return self.tokens

    def lex_number(self, space):
        t, start = self.text, self.i
        n = len(t)
        is_float = False
        if t.startswith(("0x", "0X", "0b", "0B", "0o", "0O"), self.i):
            base = {"x": 16, "b": 2, "o": 8}[t[self.i + 1].lower()]
            self.i += 2
            digits = "0123456789abcdefABCDEF_"[: (base if base != 16 else 22)] + "_"
            if base == 16:
                digits = "0123456789abcdefABCDEF_"
            while self.i < n and t[self.i] in digits:
                self.i += 1
            txt = t[start + 2:self.i].replace("_", "")
            try:
                val = int(txt, base)
            except ValueError:
                self.error("malformed number literal", start, self.i)
                val = 0
            self.add("int", t[start:self.i], start, self.i, val, space=space)
            return
        while self.i < n and (t[self.i] in DIGITS or t[self.i] == "_"):
            self.i += 1
        if self.i + 1 < n and t[self.i] == "." and t[self.i + 1] in DIGITS:
            is_float = True
            self.i += 1
            while self.i < n and (t[self.i] in DIGITS or t[self.i] == "_"):
                self.i += 1
        if self.i < n and t[self.i] in "eE":
            j = self.i + 1
            if j < n and t[j] in "+-":
                j += 1
            if j < n and t[j] in DIGITS:
                is_float = True
                self.i = j
                while self.i < n and t[self.i] in DIGITS:
                    self.i += 1
        txt = t[start:self.i].replace("_", "")
        if is_float:
            self.add("float", t[start:self.i], start, self.i, float(txt), space=space)
        else:
            self.add("int", t[start:self.i], start, self.i, int(txt), space=space)
        if self.i < n and (t[self.i].isalpha() or t[self.i] == "_"):
            s = self.i
            while self.i < n and (t[self.i].isalnum() or t[self.i] == "_"):
                self.i += 1
            self.error(f"unexpected suffix `{t[s:self.i]}` after number", s, self.i,
                       help=f"to give a literal a specific type use a cast, e.g. `{txt} as {t[s:self.i]}`")

    ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", "\\": "\\", '"': '"', "'": "'", "$": "$",
               "e": "\x1b"}

    def read_escape(self) -> str:
        t = self.text
        c = t[self.i + 1] if self.i + 1 < len(t) else ""
        if c in self.ESCAPES:
            self.i += 2
            return self.ESCAPES[c]
        if c == "u" and self.i + 2 < len(t) and t[self.i + 2] == "{":
            end = t.find("}", self.i + 3)
            cp = _hex(t[self.i + 3:end]) if end > 0 else None
            # a Unicode scalar value: not a surrogate, at most U+10FFFF
            if cp is not None and cp <= 0x10FFFF and not 0xD800 <= cp <= 0xDFFF:
                self.i = end + 1
                return chr(cp)
        if c == "x" and self.i + 3 < len(t):
            cp = _hex(t[self.i + 2:self.i + 4])
            if cp is not None:
                self.i += 4
                return chr(cp)
        self.error(f"unknown escape sequence `\\{c}`", self.i, self.i + 2,
                   help="valid escapes: \\n \\t \\r \\0 \\\\ \\\" \\$ \\u{hex} \\xHH")
        self.i += 2
        return c

    def lex_string(self, start, raw, space):
        t = self.text
        n = len(t)
        triple = t.startswith('"""', self.i)
        self.i += 3 if triple else 1
        parts: list = []
        buf = []
        while True:
            if self.i >= n:
                self.error("unterminated string literal", start, self.i,
                           help='add a closing `"`')
                break
            c = t[self.i]
            if triple and t.startswith('"""', self.i):
                self.i += 3
                break
            if not triple and c == '"':
                self.i += 1
                break
            if not triple and c == "\n":
                self.error("unterminated string literal", start, self.i,
                           help='strings cannot span lines; use """triple quotes""" for multi-line text')
                break
            if c == "\\" and not raw:
                buf.append(self.read_escape())
                continue
            if c == "$" and not raw and self.i + 1 < n:
                nx = t[self.i + 1]
                if nx == "{":
                    # find matching brace
                    j, d = self.i + 2, 1
                    while j < n and d > 0:
                        if t[j] == "{":
                            d += 1
                        elif t[j] == "}":
                            d -= 1
                        elif t[j] == '"':
                            j += 1
                            while j < n and t[j] != '"':
                                j += 2 if t[j] == "\\" else 1
                        elif t[j] == "\n" and not triple:
                            break
                        j += 1
                    if d != 0:
                        self.error("unterminated `${` in string", self.i, self.i + 2)
                        self.i = j
                        continue
                    if buf:
                        parts.append("".join(buf))
                        buf = []
                    parts.append((t[self.i + 2:j - 1], self.base + self.i + 2))
                    self.i = j
                    continue
                if nx.isalpha() or nx == "_":
                    j = self.i + 1
                    while j < n and (t[j].isalnum() or t[j] == "_"):
                        j += 1
                    if buf:
                        parts.append("".join(buf))
                        buf = []
                    parts.append((t[self.i + 1:j], self.base + self.i + 1))
                    self.i = j
                    continue
            buf.append(c)
            self.i += 1
        if buf or not parts:
            parts.append("".join(buf))
        if triple:
            parts = _dedent_parts(parts)
        self.add("string", t[start:self.i], start, self.i, None, parts, space=space)

    def lex_char(self, space):
        t, start = self.text, self.i
        self.i += 1
        if self.i < len(t) and t[self.i] == "\\":
            ch = self.read_escape()
        elif self.i < len(t):
            ch = t[self.i]
            self.i += 1
        else:
            ch = "\0"
        if self.i < len(t) and t[self.i] == "'":
            self.i += 1
        else:
            self.error("unterminated character literal", start, self.i,
                       help="character literals hold exactly one character, e.g. 'a'; use \"...\" for text")
            while self.i < len(t) and t[self.i] not in "'\n":
                self.i += 1
            if self.i < len(t) and t[self.i] == "'":
                self.i += 1
        self.add("char", t[start:self.i], start, self.i, ch, space=space)


HEX = frozenset("0123456789abcdefABCDEF")


def _hex(s):
    """The value of s if it is made of ASCII hex digits only (int() also accepts other
    scripts' digits, spaces, signs and `_`), else None."""
    if not s or len(s) > 8 or any(ch not in HEX for ch in s):
        return None
    return int(s, 16)


def _dedent_parts(parts):
    """Triple-quoted strings: drop a leading newline and common indentation."""
    if parts and isinstance(parts[0], str) and parts[0].startswith("\n"):
        parts[0] = parts[0][1:]
    text = "".join(p if isinstance(p, str) else "\x00" for p in parts)
    lines = text.split("\n")
    indents = [len(l) - len(l.lstrip(" ")) for l in lines if l.strip()]
    ind = min(indents) if indents else 0
    out = []
    for p in parts:
        if isinstance(p, str):
            ls = p.split("\n")
            ls = [ls[0]] + [l[ind:] if l[:ind].strip() == "" else l.lstrip() for l in ls[1:]]
            out.append("\n".join(ls))
        else:
            out.append(p)
    if out and isinstance(out[0], str) and out[0][:ind].strip() == "":
        out[0] = out[0][ind:]
    if out and isinstance(out[-1], str):
        tail = out[-1]
        k = tail.rfind("\n")
        if k >= 0 and tail[k + 1:].strip() == "":
            out[-1] = tail[:k]  # closing quotes on their own line add no newline (as in Swift)
    return out


def tokenize(src: SourceFile, reporter: Reporter) -> list[Token]:
    return Lexer(src, reporter).lex()
