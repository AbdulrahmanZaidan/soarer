"""Checks that the parser written in Soarer (selfhost/parser.soar) builds exactly the same
syntax tree, and reports the same errors and warnings, as the Python parser
(compiler/soarer/parser.py).

It builds selfhost/parsedump.soar, runs it over every .soar file in the repository plus
the cases in tests/selfhost/parse_cases/ (and the lexer cases), prints the same dump from
the Python parser, and compares them. Positions are byte offsets in both dumps.

The dump writes a node as `(Kind begin-end field...)` with the fields in the order the
dataclasses in compiler/soarer/syntax.py declare them. Fields that only the checker fills
in (a declaration's `module`, a method's `owner`) are left out.

    python3 tests/selfhost/check_parser.py [--release] [files...]
"""
import dataclasses
import glob
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "compiler"))

from soarer import syntax as A  # noqa: E402
from soarer.diagnostics import CompileError, Reporter, SourceFile, Span  # noqa: E402
from soarer.lexer import Lexer  # noqa: E402
from soarer.parser import Parser  # noqa: E402

I64_MIN, I64_MAX = -2 ** 63, 2 ** 63 - 1
# fields the checker fills in: the declaring module and a method's owner
SKIP = {"span", "owner"}
DECLS_WITH_MODULE = {"FuncDecl", "TypeDecl", "EnumDecl", "AliasDecl"}


def esc(s):
    return '"' + (s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
                  .replace("\r", "\\r").replace("\0", "\\0")) + '"'


class Dumper:
    def __init__(self, text):
        # the Python compiler counts characters; the Soarer one counts UTF-8 bytes
        self.offs = [0]
        for ch in text:
            self.offs.append(self.offs[-1] + len(ch.encode("utf-8")))
        self.n = len(text)

    def b(self, k):
        return self.offs[k] if k <= self.n else self.offs[-1] + (k - self.n)

    def span(self, s):
        return f"{self.b(s.start)}-{self.b(s.end)}"

    def value(self, v):
        if v is None:
            return "_"
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, int):
            return str(v) if I64_MIN <= v <= I64_MAX else "too-big"
        if isinstance(v, float):
            return repr(v)
        if isinstance(v, str):
            return esc(v)
        if isinstance(v, Span):
            return "@" + self.span(v)
        if isinstance(v, list):
            return "[" + " ".join(self.value(x) for x in v) + "]"
        if isinstance(v, tuple):
            return "(" + " ".join(self.value(x) for x in v) + ")"
        if dataclasses.is_dataclass(v):
            fields = [f.name for f in dataclasses.fields(v)]
            out = [type(v).__name__ + " " + self.span(v.span)]
            skip = SKIP | ({"module"} if type(v).__name__ in DECLS_WITH_MODULE else set())
            out += [self.value(getattr(v, f)) for f in fields if f not in skip]
            # the parser attaches attributes to fields and to assignments outside the dataclass
            if "attrs" not in fields and "attrs" in vars(v):
                out.append("attrs=" + self.value(v.attrs))
            return "(" + " ".join(out) + ")"
        raise TypeError(f"cannot dump {type(v).__name__}")


def python_dump(path):
    text = open(path, encoding="utf-8").read()
    src = SourceFile(path, text)
    r = Reporter(stream=open(os.devnull, "w"))
    r.quiet = True
    d = Dumper(text)
    out = [f"file\t{path}"]
    try:
        toks = Lexer(src, r).lex()
        body = Parser(toks, src, r).parse_module("main").body
        out += [d.value(s) for s in body]
    except CompileError:
        out.append("aborted")
    for g in r.diags:
        line = f"{g.level}\t{d.span(g.span)}\t{esc(g.message)}\t{esc(g.help or '')}\t{esc(g.code or '')}"
        for msg, sp in g.notes:
            line += f"\tnote {d.span(sp)} {esc(msg)}"
        out.append(line)
    return out


def default_files():
    files = glob.glob(os.path.join(ROOT, "**", "*.soar"), recursive=True)
    return sorted(f for f in files if "node_modules" not in f and "/.soar-cache/" not in f)


def run(files, release=False, show=5):
    with tempfile.TemporaryDirectory() as tmp:
        exe = os.path.join(tmp, "parsedump")
        subprocess.run([os.path.join(ROOT, "bin", "soarer"), "build", "-q", *(["--release"] if release else []),
                        os.path.join(ROOT, "selfhost", "parsedump.soar"), "-o", exe], check=True)
        bad = 0
        for k in range(0, len(files), 50):  # many files per process
            chunk = files[k:k + 50]
            r = subprocess.run([exe, *chunk], capture_output=True, text=True)
            if r.returncode != 0:
                print(f"parsedump failed on one of {chunk[0]} ...:\n{r.stderr[-3000:]}")
                return len(files)
            got = r.stdout.rstrip("\n").split("\nfile\t")
            for i, path in enumerate(chunk):
                mine = (got[i] if i == 0 else "file\t" + got[i]).split("\n")
                want = python_dump(path)
                if mine != want:
                    bad += 1
                    if bad <= show:
                        for j, (x, y) in enumerate(zip(mine + [""] * len(want), want + [""] * len(mine))):
                            if x != y:
                                where = next((c for c in range(min(len(x), len(y))) if x[c] != y[c]),
                                             min(len(x), len(y)))
                                lo = max(0, where - 150)
                                print(f"DIFF {os.path.relpath(path, ROOT)} line {j}, column {where}:\n"
                                      f"  soarer: ...{x[lo:where + 150]}\n  python: ...{y[lo:where + 150]}")
                                break
        return bad


def split_cases(path, tmp):
    """A `.cases` file holds many small sources separated by `-- case` lines; each becomes a
    file of its own, so that one error cannot hide the next."""
    text = open(path, encoding="utf-8").read()
    out = []
    for k, chunk in enumerate(text.split("\n-- case\n")):
        name = os.path.join(tmp, f"_{os.path.basename(path)}_{k:03}.soar")
        with open(name, "w", encoding="utf-8") as fh:
            fh.write(chunk)
        out.append(name)
    return out


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        args = default_files() + sorted(glob.glob(os.path.join(ROOT, "tests", "selfhost", "parse_cases", "*.cases")))
    with tempfile.TemporaryDirectory() as tmp:
        files = []
        for a in args:
            files += split_cases(a, tmp) if a.endswith(".cases") else [a]
        bad = run(files, release="--release" in sys.argv)
    print(f"parser: {len(files) - bad}/{len(files)} files identical")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
