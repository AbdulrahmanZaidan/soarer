"""Checks that the lexer written in Soarer (selfhost/lexer.soar) produces exactly the same
tokens and errors as the Python lexer (compiler/soarer/lexer.py).

It builds selfhost/lexdump.soar, runs it over every .soar file in the repository plus the
edge cases in tests/selfhost/lex_cases/, prints the same dump from the Python lexer, and
compares them line by line. Positions are byte offsets in both dumps.

    python3 tests/selfhost/check_lexer.py [--release] [files...]
"""
import glob
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "compiler"))

from soarer.diagnostics import SourceFile  # noqa: E402
from soarer.lexer import Lexer  # noqa: E402

I64_MAX = 2 ** 63 - 1


class Capture:
    """Stands in for the Reporter: records every error the lexer reports, in order."""

    def __init__(self):
        self.errors = []

    def error(self, msg, span=None, help=None, notes=None, code=None):
        self.errors.append((msg, span.start, span.end, help or ""))


def esc(s):
    return (s.replace("\\", "\\\\").replace("\n", "\\n").replace("\t", "\\t")
            .replace("\r", "\\r").replace("\0", "\\0"))


def python_dump(path):
    text = open(path, encoding="utf-8").read()
    # the Python lexer counts characters; the Soarer one counts UTF-8 bytes
    offs = [0]
    for ch in text:
        offs.append(offs[-1] + len(ch.encode("utf-8")))

    def b(k):
        return offs[k] if k < len(offs) else offs[-1] + (k - len(text))

    cap = Capture()
    tokens = Lexer(SourceFile(path, text), cap).lex()
    out = [f"file\t{path}"]
    for t in tokens:
        extra = ""
        if t.kind == "int":
            extra = "too-big" if t.value > I64_MAX else str(t.value)
        elif t.kind == "char":
            extra = str(ord(t.value)) if t.value else "-1"
        line = (f"{t.kind}\t{b(t.span.start)}\t{b(t.span.end)}\t{t.depth}\t{int(t.space_before)}"
                f"\t{esc(t.text)}\t{extra}")
        if t.kind == "string":
            pieces = [f"L:{esc(p)}" if isinstance(p, str) else f"E{b(p[1])}:{esc(p[0])}" for p in t.parts]
            line += "\t" + "\t".join(pieces)
        out.append(line)
    for msg, a, z, hlp in cap.errors:
        out.append(f"error\t{b(a)}\t{b(z)}\t{esc(msg)}\t{esc(hlp)}")
    return out


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    mode = ["--release"] if "--release" in sys.argv else []
    files = args or sorted(
        f for f in glob.glob(os.path.join(ROOT, "**", "*.soar"), recursive=True)
        if "node_modules" not in f and "/.soar-cache/" not in f)
    with tempfile.TemporaryDirectory() as tmp:
        exe = os.path.join(tmp, "lexdump")
        subprocess.run([os.path.join(ROOT, "bin", "soarer"), "build", "-q", *mode,
                        os.path.join(ROOT, "selfhost", "lexdump.soar"), "-o", exe], check=True)
        bad = 0
        for k in range(0, len(files), 50):  # many files per run: one process start each 50
            chunk = files[k:k + 50]
            got = subprocess.run([exe, *chunk], capture_output=True, text=True, check=True).stdout
            got_files = got.rstrip("\n").split("\nfile\t")
            for i, path in enumerate(chunk):
                mine = (got_files[i] if i == 0 else "file\t" + got_files[i]).split("\n")
                want = python_dump(path)
                if mine != want:
                    bad += 1
                    for j, (x, y) in enumerate(zip(mine, want)):
                        if x != y:
                            print(f"DIFF {os.path.relpath(path, ROOT)} line {j}:\n  soarer: {x}\n  python: {y}")
                            break
                    else:
                        print(f"DIFF {os.path.relpath(path, ROOT)}: {len(mine)} lines vs {len(want)}")
    print(f"lexer: {len(files) - bad}/{len(files)} files identical")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
