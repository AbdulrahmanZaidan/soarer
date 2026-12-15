"""Mutation fuzzer for the Soarer compiler front end and code generator.

Takes the test and example programs, mutates them (tokens and lines deleted, duplicated,
swapped or replaced), and compiles each mutant in-process. A mutant may fail to compile:
that is reported as ordinary errors (CompileError). Anything else is a compiler bug:

  - an unexpected Python exception (crash) in the lexer, parser, checker or code generator
  - a hang (no result within --timeout seconds)
  - with --ir N: every Nth mutant that compiles is assembled by clang; IR that clang
    rejects is a code generator bug

Crashing inputs are written to --out (default: a temporary directory) and summarised.

    python3 tests/fuzz/fuzz_frontend.py [--cases N] [--seed S] [--ir N] [--out DIR]
Exit status 1 if any bug was found.
"""
import argparse
import glob
import io
import os
import random
import re
import signal
import subprocess
import sys
import tempfile
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "compiler"))
sys.setrecursionlimit(20000)

from soarer import driver  # noqa: E402
from soarer.diagnostics import CompileError, Reporter  # noqa: E402

TOKEN_RE = re.compile(r'"(?:[^"\\\n]|\\.)*"|\d[\d_]*(?:\.\d+)?|[A-Za-z_]\w*|==|!=|<=|>=|=>|->|\.\.<|\.\.|\?\?|[^\s\w]|\n')

KEYWORDS = ("show ask into when otherwise loop times from to while until each in task give stop skip use "
            "fixed object shape choices empty wait address value alloc free ref sizeof unsafe match "
            "default attempt recover defer parallel end yield is not and or true false me").split()
PUNCT = list("()[]{}<>=+-*/%,.:?!&|^") + ["==", "=>", "->", "..", "..<", "??", "\n"]
SNIPPETS = ["0", "1", "-1", "9223372036854775807", "0.5", '""', '"x"', "[]", "{}", "empty", "x", "me",
            "int", "str", "float", "[int]", "{str: int}", "int?", "Weak<int>", "Generator<int>",
            "task f() -> int\n give 1\nend\n", "object O\n a: int\nend\n", "shape S\n a: int\nend\n",
            "loop i from 0 until 3\nend\n", "when true\nend\n", "match 1\n default => 0\nend\n"]


class Timeout(Exception):
    pass


def on_alarm(signum, frame):
    raise Timeout()


def tokens(src):
    return TOKEN_RE.findall(src)


def mutate(src, rng):
    kind = rng.randrange(10)
    if kind < 6:
        toks = tokens(src)
        if not toks:
            return src + rng.choice(SNIPPETS)
        for _ in range(rng.choice((1, 1, 1, 2, 3))):
            i = rng.randrange(len(toks))
            op = rng.randrange(6)
            if op == 0:
                del toks[i]
            elif op == 1:
                toks.insert(i, toks[i])
            elif op == 2 and i + 1 < len(toks):
                toks[i], toks[i + 1] = toks[i + 1], toks[i]
            elif op == 3:
                toks[i] = rng.choice(KEYWORDS)
            elif op == 4:
                toks[i] = rng.choice(PUNCT)
            else:
                toks.insert(i, rng.choice(SNIPPETS))
            if not toks:
                break
        return " ".join(t if t != "\n" else "\n" for t in toks)
    lines = src.split("\n")
    i = rng.randrange(len(lines))
    if kind == 6:
        del lines[i]
    elif kind == 7:
        lines.insert(i, lines[rng.randrange(len(lines))])
    elif kind == 8:
        j = rng.randrange(len(lines))
        lines[i], lines[j] = lines[j], lines[i]
    else:
        cut = rng.randrange(len(src) + 1)
        return src[:cut]
    return "\n".join(lines)


def compile_case(path, text, timeout):
    """'ok' | 'error' | ('crash', traceback) | ('hang', None), plus the IR when ok."""
    rep = Reporter(stream=io.StringIO())
    rep.quiet = True
    # (Windows has no SIGALRM: no time limit there)
    if hasattr(signal, "SIGALRM"):
        signal.signal(signal.SIGALRM, on_alarm)
        signal.alarm(timeout)
    try:
        ir, _ = driver.compile_ir(path, rep, text=text, debug=True)
        return "ok", ir
    except CompileError:
        return "error", None
    except Timeout:
        return ("hang", None), None
    except RecursionError:
        tb = traceback.format_exc().splitlines()
        return ("crash", "\n".join(tb[:12] + ["..."] + tb[-30:])), None
    except Exception:
        return ("crash", traceback.format_exc()), None
    finally:
        if hasattr(signal, "SIGALRM"):
            signal.alarm(0)


def ir_ok(ir, tmp):
    ll = os.path.join(tmp, "case.ll")
    with open(ll, "w") as fh:
        fh.write(driver.for_clang(ir, "clang"))   # as the drivers hand it to this clang
    r = subprocess.run(["clang", "-c", "-O0", "-Wno-override-module", "-x", "ir", ll, "-o",
                        os.path.join(tmp, "case.o")], capture_output=True, text=True)
    return r.returncode == 0, r.stderr


def signature(tb):
    """Group crashes by the innermost compiler frame and exception type."""
    lines = [l for l in tb.strip().splitlines() if l.strip()]
    last = lines[-1] if lines else "?"
    frames = [l for l in lines if l.strip().startswith('File "') and "soarer" in l]
    where = frames[-1].strip() if frames else "?"
    where = re.sub(r'File ".*/(soarer/[^"]+)"', r"\1", where)
    return f"{last.split(':')[0]} at {where}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", type=int, default=500)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--timeout", type=int, default=10)
    ap.add_argument("--ir", type=int, default=0, help="assemble every Nth compiling mutant with clang")
    ap.add_argument("--out")
    a = ap.parse_args()
    seeds = sorted(glob.glob(os.path.join(ROOT, "tests", "run", "*.soar")) +
                   glob.glob(os.path.join(ROOT, "tests", "fail", "*.soar")) +
                   glob.glob(os.path.join(ROOT, "examples", "*.soar")))
    seeds = [(p, open(p).read()) for p in seeds]
    out = a.out or tempfile.mkdtemp(prefix="soarer-fuzz-")
    os.makedirs(out, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="soarer-fuzz-ir-")
    rng = random.Random(a.seed)
    stats = {"ok": 0, "error": 0, "crash": 0, "hang": 0, "bad_ir": 0}
    found = {}
    compiled = 0
    for n in range(a.cases):
        path, src = rng.choice(seeds)
        text = src
        for _ in range(rng.choice((1, 1, 2, 3))):
            text = mutate(text, rng)
        res, ir = compile_case(path, text, a.timeout)
        if res in ("ok", "error"):
            stats[res] += 1
            if res == "ok":
                compiled += 1
                if a.ir and compiled % a.ir == 0:
                    good, err = ir_ok(ir, tmp)
                    if not good:
                        stats["bad_ir"] += 1
                        sig = "bad IR: " + (err.strip().splitlines() or ["?"])[0][-120:]
                        sig = re.sub(r"/\S+\.ll:\d+:\d+", "case.ll", sig)
                        found.setdefault(sig, (text, err))
            continue
        kind, tb = res
        stats[kind] += 1
        sig = "hang" if kind == "hang" else signature(tb)
        if sig not in found:
            found[sig] = (text, tb or "no result within the time limit")
    print(f"{a.cases} mutants (seed {a.seed}): {stats['ok']} compiled, {stats['error']} rejected with errors, "
          f"{stats['crash']} crashes, {stats['hang']} hangs, {stats['bad_ir']} invalid IR")
    for i, (sig, (text, detail)) in enumerate(sorted(found.items())):
        f = os.path.join(out, f"bug{i}.soar")
        with open(f, "w") as fh:
            fh.write(text)
        with open(f + ".txt", "w") as fh:
            fh.write(detail)
        print(f"  [{i}] {sig}\n      input: {f}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
