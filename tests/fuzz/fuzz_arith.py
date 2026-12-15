"""Differential fuzzer for arithmetic: random integer and float expressions are compiled by
Soarer (debug and release builds) and compared with the same expressions evaluated in
Python using Soarer's rules (64-bit integers, `/` truncates toward zero, `%` takes the
sign of the dividend; IEEE double arithmetic, with the fused multiply-adds the compiler
makes on 64-bit ARM).

Expressions whose exact value leaves the 64-bit range anywhere, or that divide by zero,
are not generated (debug builds would rightly panic on them).

    python3 tests/fuzz/fuzz_arith.py [--programs N] [--exprs K] [--seed S]
Exit status 1 on any mismatch.
"""
import argparse
import math
import os
import platform
import random
import subprocess
import sys
import tempfile
from fractions import Fraction

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SOARER = os.path.join(ROOT, "bin", "soarer")
if os.name == "nt":  # bin/soarer is a shell script; on Windows run the compiler itself
    SOARER = os.path.join(ROOT, "build", "soarer.exe")
I64_MIN, I64_MAX = -(1 << 63), (1 << 63) - 1


class Reject(Exception):
    pass


def chk(v):
    if not (I64_MIN <= v <= I64_MAX):
        raise Reject()
    return v


def tdiv(a, b):
    if b == 0:
        raise Reject()
    q = abs(a) // abs(b)
    return chk(q if (a >= 0) == (b >= 0) else -q)


def tmod(a, b):
    if b == 0:
        raise Reject()
    return chk(a - tdiv(a, b) * b)


INT_OPS = {
    "+": lambda a, b: chk(a + b),
    "-": lambda a, b: chk(a - b),
    "*": lambda a, b: chk(a * b),
    "/": tdiv,
    "%": tmod,
    "&": lambda a, b: a & b,
    "|": lambda a, b: a | b,
    "^": lambda a, b: a ^ b,
}


def gen_int(rng, vars_, depth):
    """(source, value) of a random integer expression."""
    if depth <= 0 or rng.random() < 0.25:
        if rng.random() < 0.5:
            name = rng.choice(list(vars_))
            return name, vars_[name]
        v = rng.choice([0, 1, 2, 3, 7, 10, 255, 1000, 65536, rng.randrange(-100, 100),
                        rng.randrange(-(1 << 40), 1 << 40)])
        return (f"({v})" if v < 0 else str(v)), v
    k = rng.random()
    if k < 0.6:
        op = rng.choice(list(INT_OPS))
        a, av = gen_int(rng, vars_, depth - 1)
        b, bv = gen_int(rng, vars_, depth - 1)
        return f"({a} {op} {b})", INT_OPS[op](av, bv)
    if k < 0.7:
        a, av = gen_int(rng, vars_, depth - 1)
        n = rng.randrange(0, 20)
        if rng.random() < 0.5:
            return f"({a} << {n})", chk(av << n)
        return f"({a} >> {n})", av >> n
    if k < 0.8:
        a, av = gen_int(rng, vars_, depth - 1)
        return f"(-{a})", chk(-av)
    if k < 0.9:
        c, cv = gen_bool(rng, vars_, depth - 1)
        a, av = gen_int(rng, vars_, depth - 1)
        b, bv = gen_int(rng, vars_, depth - 1)
        return f"(when {c} => {a} otherwise {b})", av if cv else bv
    a, av = gen_int(rng, vars_, depth - 1)
    b, bv = gen_int(rng, vars_, depth - 1)
    f = rng.choice(["min", "max"])
    return f"{f}({a}, {b})", (min if f == "min" else max)(av, bv)


def gen_bool(rng, vars_, depth):
    a, av = gen_int(rng, vars_, depth - 1)
    b, bv = gen_int(rng, vars_, depth - 1)
    op = rng.choice(["<", "<=", ">", ">=", "==", "!="])
    r = {"<": av < bv, "<=": av <= bv, ">": av > bv, ">=": av >= bv, "==": av == bv, "!=": av != bv}[op]
    return f"({a} {op} {b})", r


# On arm64 the compiler fuses a float `a*b + c`, `a*b - c`, `c + a*b` and `c - a*b` into one
# fused multiply-add (one rounding, like C compilers do there); elsewhere it rounds twice.
FUSED = platform.machine().lower() in ("arm64", "aarch64") and not os.environ.get("SOARER_TARGET")


def fma(a, b, c):
    """a * b + c with one rounding (math.fma is new in Python 3.13; exact fractions round once)."""
    if hasattr(math, "fma"):
        return math.fma(a, b, c)
    return float(Fraction(a) * Fraction(b) + Fraction(c))


def gen_float(rng, fvars, depth):
    """A random float expression: (source, value, the operand values if it is a product)."""
    if depth <= 0 or rng.random() < 0.25:
        if rng.random() < 0.5:
            name = rng.choice(list(fvars))
            return name, fvars[name], None
        v = rng.choice([0.0, 1.0, 0.5, 0.1, 3.25, 1e10, 1e-7, round(rng.uniform(-1000, 1000), 3)])
        return (f"({v!r})" if v < 0 else repr(v)), v, None
    op = rng.choice("+-*/")
    a, av, ap = gen_float(rng, fvars, depth - 1)
    b, bv, bp = gen_float(rng, fvars, depth - 1)
    if op == "/" and bv == 0.0:
        raise Reject()
    r = {"+": av + bv, "-": av - bv, "*": av * bv, "/": av / bv if bv else 0.0}[op]
    if FUSED and op in "+-" and ap is not None:  # a*b +- c
        r = fma(ap[0], ap[1], bv if op == "+" else -bv)
    elif FUSED and op in "+-" and bp is not None:  # c +- a*b
        r = fma(bp[0] if op == "+" else -bp[0], bp[1], av)
    if not math.isfinite(r):
        raise Reject()
    return f"({a} {op} {b})", r, ((av, bv) if op == "*" else None)


def make_program(rng, n_exprs):
    ivars = {c: rng.choice([rng.randrange(-50, 50), rng.randrange(-(1 << 31), 1 << 31)]) for c in "abcde"}
    fvars = {c: round(rng.uniform(-100, 100), 4) for c in ("fx", "fy", "fz")}
    lines, expect = [], []
    # parsed at run time, so the release build cannot fold the expressions away
    for c, v in ivars.items():
        lines.append(f'{c} = "{v}".toInt()')
    for c, v in fvars.items():
        lines.append(f'{c} = "{v!r}".toFloat()')
    while len(expect) < n_exprs:
        try:
            if rng.random() < 0.75:
                src, v = gen_int(rng, ivars, rng.randrange(1, 6))
                lines.append(f"show {src}")
                expect.append(("int", v))
            else:
                src, v, _ = gen_float(rng, fvars, rng.randrange(1, 5))
                lines.append(f"show {src}")
                expect.append(("float", v))
        except Reject:
            continue
    lines.insert(0, "-- generated by fuzz_arith.py")
    return "\n".join(lines) + "\n", expect


def compare(out, expect):
    got = out.split("\n")
    for i, (kind, v) in enumerate(expect):
        if i >= len(got):
            return i, "<missing>"
        g = got[i].strip()
        if kind == "int":
            ok = g == str(v)
        else:
            try:
                ok = float(g) == v
            except ValueError:
                ok = False
        if not ok:
            return i, g
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--programs", type=int, default=40)
    ap.add_argument("--exprs", type=int, default=40)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    rng = random.Random(a.seed)
    tmp = tempfile.mkdtemp(prefix="soarer-arith-")
    bad = 0
    total = 0
    for p in range(a.programs):
        src, expect = make_program(rng, a.exprs)
        path = os.path.join(tmp, f"p{p}.soar")
        with open(path, "w") as fh:
            fh.write(src)
        for mode in ([], ["--release"]):
            exe = path[:-5] + ("_r" if mode else "_d")
            b = subprocess.run([SOARER, "build", "-q", path, "-o", exe] + mode, capture_output=True, text=True)
            if b.returncode != 0:
                print(f"program {p} {mode}: build failed\n{b.stdout}{b.stderr}")
                bad += 1
                continue
            r = subprocess.run([exe], capture_output=True, text=True, timeout=30)
            res = compare(r.stdout, expect)
            total += len(expect)
            if res is not None or r.returncode != 0:
                i, g = res if res else (-1, r.stderr.strip()[:200])
                line = [l for l in src.splitlines() if l.startswith("show ")][i] if i >= 0 else ""
                print(f"MISMATCH program {p} {' '.join(mode) or 'debug'}: `{line}` gave {g}, "
                      f"expected {expect[i][1] if i >= 0 else 'exit 0'}  ({path})")
                bad += 1
    print(f"{a.programs} programs, {total} expression results checked (debug and release): "
          f"{bad} mismatches")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
