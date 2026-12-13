"""`soarer format`: re-indent Soarer source using the parser's view of block structure.

What it normalises:
  * indentation (4 spaces per block level; continuation lines keep their offset)
  * trailing whitespace, tabs used for indentation, runs of blank lines
  * a single newline at the end of the file
Text inside multi-line strings is never changed.  Files with syntax errors are
left untouched.
"""
from __future__ import annotations

from .diagnostics import Reporter, SourceFile
from .lexer import Lexer
from .parser import Parser

INDENT = 4


def format_source(text: str, path: str = "<input>") -> str | None:
    """Return formatted text, or None if the source has syntax errors."""
    import io
    r = Reporter(stream=io.StringIO())
    r.quiet = True
    src = SourceFile(path, text)
    toks = Lexer(src, r).lex()
    if r.error_count:
        return None
    p = Parser(toks, src, r)
    try:
        p.parse_module("fmt")
    except Exception:
        return None
    if r.error_count:
        return None
    lines = text.split("\n")
    n = len(lines)
    # lines inside multi-line strings (excluding the line where the string starts)
    frozen = set()
    first_tok = {}  # line -> index of first raw token on that line
    for i, t in enumerate(toks):
        if t.kind in ("newline", "eof"):
            continue
        a, b = t.span.line, src.line_col(max(t.span.start, t.span.end - 1))[0]
        for ln in range(a + 1, b + 1):
            frozen.add(ln)
        first_tok.setdefault(a, i)

    def is_start(ln):
        i = first_tok[ln]
        if i == 0:
            return True
        prev, t = toks[i - 1], toks[i]
        if prev.kind != "newline" or ln in p.cont_lines:
            return False
        # Inside brackets the lexer keeps newlines (block lambdas need them), so a line there
        # starts a statement only if the parser began one on it; otherwise it continues an
        # expression, such as `or x == 2)` on its own line, and keeps its hanging indent.
        if prev.depth > 0 and ln not in p.stmt_lines:
            return t.kind == "kw" and t.text in ("end", "otherwise", "recover")
        return True

    out = []
    blank_run = 0
    base_orig = 0
    base_new = 0
    for idx, raw in enumerate(lines):
        ln = idx + 1
        if ln in frozen:
            out.append(raw)
            blank_run = 0
            continue
        stripped = raw.strip()
        if not stripped:
            blank_run += 1
            if blank_run <= 2:
                out.append("")
            continue
        blank_run = 0
        orig_indent = len(raw.expandtabs(INDENT)) - len(raw.expandtabs(INDENT).lstrip())
        if ln in first_tok:
            depth = p.line_depth.get(ln, 0)
            if is_start(ln):
                new = depth * INDENT
                base_orig, base_new = orig_indent, new
            else:
                delta = orig_indent - base_orig
                t = toks[first_tok[ln]]
                if delta <= 0 and t.kind == "op" and t.text in (")", "]", "}"):
                    new = base_new  # a closing bracket lines up with the statement it closes
                else:
                    new = base_new + (delta if delta > 0 else INDENT)
        else:
            # comment-only line: indent like the next code line
            new = None
            for j in range(ln + 1, n + 1):
                if j in first_tok:
                    d = p.line_depth.get(j, 0)
                    t = toks[first_tok[j]]
                    if t.kind == "kw" and t.text in ("end", "otherwise", "recover") and is_start(j):
                        d += 1
                    new = d * INDENT if is_start(j) else base_new + INDENT
                    break
            if new is None:
                new = 0
        out.append(" " * new + stripped)
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out) + "\n"
