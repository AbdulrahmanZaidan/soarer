"""Source files, spans and human-friendly diagnostics for the Soarer compiler."""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field


def display_path(path: str) -> str:
    """Path relative to the working directory when it is below it, else absolute."""
    if path.startswith("<"):
        return path
    std = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "stdlib")
    if os.path.abspath(path).startswith(std + os.sep):
        return "<std>/" + os.path.relpath(os.path.abspath(path), std)
    try:
        rel = os.path.relpath(path)
    except ValueError:
        return path
    return path if rel.startswith("..") else rel


class SourceFile:
    def __init__(self, path: str, text: str):
        self.path = path
        self.text = text
        self.line_starts = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                self.line_starts.append(i + 1)

    def __deepcopy__(self, memo):
        return self

    def line_col(self, offset: int) -> tuple[int, int]:
        lo, hi = 0, len(self.line_starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.line_starts[mid] <= offset:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1, offset - self.line_starts[lo] + 1

    def line_text(self, line: int) -> str:
        start = self.line_starts[line - 1]
        end = self.text.find("\n", start)
        if end < 0:
            end = len(self.text)
        return self.text[start:end]


@dataclass(frozen=True)
class Span:
    file: SourceFile
    start: int
    end: int

    def __deepcopy__(self, memo):
        return self

    def to(self, other: "Span") -> "Span":
        return Span(self.file, self.start, max(self.end, other.end))

    @property
    def line(self) -> int:
        return self.file.line_col(self.start)[0]

    @property
    def col(self) -> int:
        return self.file.line_col(self.start)[1]

    def __repr__(self):
        return f"{os.path.basename(self.file.path)}:{self.line}:{self.col}"


@dataclass
class Diagnostic:
    level: str  # "error" | "warning" | "note"
    message: str
    span: Span | None
    help: str | None = None
    notes: list = field(default_factory=list)  # list[(str, Span|None)]
    code: str | None = None


class CompileError(Exception):
    """Raised to abort compilation after errors have been reported."""


def _use_color(stream) -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("SOARER_COLOR") == "1":
        return True
    return hasattr(stream, "isatty") and stream.isatty()


class Reporter:
    def __init__(self, stream=None, max_errors: int = 40):
        self.stream = stream or sys.stderr
        self.diags: list[Diagnostic] = []
        self.max_errors = max_errors
        self.color = _use_color(self.stream)
        self.quiet = False

    @property
    def error_count(self) -> int:
        return sum(1 for d in self.diags if d.level == "error")

    def error(self, msg, span=None, help=None, notes=None, code=None):
        d = Diagnostic("error", msg, span, help, notes or [], code)
        self._add(d)
        return d

    def warning(self, msg, span=None, help=None, notes=None, code=None):
        d = Diagnostic("warning", msg, span, help, notes or [], code)
        self._add(d)
        return d

    def _add(self, d: Diagnostic):
        # de-duplicate identical diagnostics (same message, same place)
        for o in self.diags:
            if o.message == d.message and o.span == d.span and o.level == d.level:
                return
        self.diags.append(d)
        if not self.quiet:
            self.stream.write(self.render(d) + "\n")
            self.stream.flush()
        if self.error_count >= self.max_errors:
            raise CompileError("too many errors")

    def check(self):
        if self.error_count:
            raise CompileError(f"{self.error_count} error(s)")

    # -------------------------------------------------------------- render
    def _c(self, code: str, s: str) -> str:
        return f"\x1b[{code}m{s}\x1b[0m" if self.color else s

    def render(self, d: Diagnostic) -> str:
        colors = {"error": "1;31", "warning": "1;33", "note": "1;36"}
        head = self._c(colors[d.level], d.level)
        if d.code:
            head += self._c(colors[d.level], f"[{d.code}]")
        out = [f"{head}{self._c('1', ': ' + d.message)}"]
        if d.span is not None:
            out.extend(self._snippet(d.span, colors[d.level]))
        for msg, sp in d.notes:
            out.append(f"  {self._c('1;36', 'note')}: {msg}")
            if sp is not None:
                out.extend(self._snippet(sp, "1;36"))
        if d.help:
            for i, line in enumerate(d.help.split("\n")):
                prefix = self._c("1;32", "help") + ": " if i == 0 else "      "
                out.append(f"  {prefix}{line}")
        return "\n".join(out)

    def _snippet(self, span: Span, color: str) -> list[str]:
        f = span.file
        line, col = f.line_col(span.start)
        end_line, end_col = f.line_col(max(span.start, span.end - 1))
        rel = display_path(f.path)
        gutter = len(str(end_line)) + 1
        res = [f"{' ' * (gutter - 1)}{self._c('1;34', '-->')} {rel}:{line}:{col}"]
        res.append(f"{' ' * gutter}{self._c('1;34', '|')}")
        text = f.line_text(line)
        res.append(f"{self._c('1;34', str(line).rjust(gutter - 1) + ' |')} {text}")
        width = (end_col - col + 1) if end_line == line else max(1, len(text) - col + 1)
        width = max(1, width)
        # account for tabs in the prefix
        prefix = "".join("\t" if ch == "\t" else " " for ch in text[: col - 1])
        res.append(f"{' ' * gutter}{self._c('1;34', '|')} {prefix}{self._c(color, '^' * width)}")
        return res


def did_you_mean(name: str, candidates) -> str | None:
    """Suggest the closest candidate using edit distance."""
    best, best_d = None, 99
    for c in candidates:
        if not c or c == name:
            continue
        d = _lev(name.lower(), c.lower(), best_d)
        if d < best_d:
            best, best_d = c, d
    if best is not None and best_d <= max(1, len(name) // 3):
        return best
    return None


def _lev(a: str, b: str, cap: int) -> int:
    """Edit distance where swapping two adjacent letters counts as one edit."""
    if abs(len(a) - len(b)) >= cap:
        return cap
    pp = None
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            d = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            if pp is not None and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                d = min(d, pp[j - 2] + 1)
            cur.append(d)
        pp, prev = prev, cur
    return prev[-1]
