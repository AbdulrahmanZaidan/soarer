"""Differential fuzzer for the json module.

Random JSON documents (nested arrays and objects, Unicode and control characters, escapes,
integers and floats) are written one per line, together with mutated copies (bytes
deleted, inserted or replaced). A Soarer program parses every line with `parse_json` and
prints `to_json` of the result, or ERROR. Python's `json` module is the reference:

  - a document Python accepts must parse, and must print back to an equal value
  - a document Python rejects must give ERROR (never a crash or a wrong value)

Python also accepts NaN/Infinity, which JSON does not allow; Soarer may reject those.
All numbers are compared as floats, since Soarer's Json numbers are 64-bit floats.

    python3 tests/fuzz/fuzz_json.py [--docs N] [--seed S]
Exit status 1 on any mismatch or crash.
"""
import argparse
import json
import math
import os
import random
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SOARER = os.path.join(ROOT, "bin", "soarer")
if os.name == "nt":  # bin/soarer is a shell script; on Windows run the compiler itself
    SOARER = os.path.join(ROOT, "build", "soarer.exe")

PROGRAM = '''use fs
use json

each line in read_lines(arg_path())
    attempt
        v = parse_json(line)
        show to_json(v)
    recover err
        show "ERROR"
    end
end
'''
CHARS = ["a", "Z", " ", "é", "€", "😀", "\"", "\\", "/", "\n", "\t", "\r", "\b", "\f", "\x01", "\x1f", "$", "{", "]"]


def rand_value(rng, depth):
    k = rng.random()
    if depth <= 0 or k < 0.45:
        c = rng.randrange(6)
        if c == 0:
            return None
        if c == 1:
            return rng.random() < 0.5
        if c == 2:
            return rng.randrange(-(1 << 53), 1 << 53) if rng.random() < 0.3 else rng.randrange(-1000, 1000)
        if c == 3:
            return rng.choice([0.5, -2.25, 1e-7, 6.02e23, 3.141592653589793, -0.0, 1e300, rng.uniform(-1e6, 1e6)])
        return "".join(rng.choice(CHARS) for _ in range(rng.randrange(0, 8)))
    if k < 0.7:
        return [rand_value(rng, depth - 1) for _ in range(rng.randrange(0, 5))]
    obj = {}
    for _ in range(rng.randrange(0, 5)):
        obj["".join(rng.choice(CHARS) for _ in range(rng.randrange(0, 5)))] = rand_value(rng, depth - 1)
    return obj


def floats(v):
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, list):
        return [floats(x) for x in v]
    if isinstance(v, dict):
        return {k: floats(x) for k, x in v.items()}
    return v


def same(a, b):
    if isinstance(a, float) and isinstance(b, float):
        return a == b or (math.isnan(a) and math.isnan(b))
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return list(a.keys()) == list(b.keys()) and all(same(a[k], b[k]) for k in a)
    return a == b


def has_surrogate(v):
    if isinstance(v, str):
        return any(0xD800 <= ord(c) <= 0xDFFF for c in v)
    if isinstance(v, list):
        return any(has_surrogate(x) for x in v)
    if isinstance(v, dict):
        return any(has_surrogate(k) or has_surrogate(x) for k, x in v.items())
    return False


def has_inf(v):
    if isinstance(v, float):
        return math.isinf(v)
    if isinstance(v, list):
        return any(has_inf(x) for x in v)
    if isinstance(v, dict):
        return any(has_inf(x) for x in v.values())
    return False


def mutate(text, rng):
    b = bytearray(text.encode())
    for _ in range(rng.randrange(1, 4)):
        if not b:
            break
        i = rng.randrange(len(b))
        op = rng.randrange(3)
        if op == 0:
            del b[i]
        elif op == 1:
            b.insert(i, rng.choice(b'{}[]",:\\0123456789eE.-+ntfu'))
        else:
            b[i] = rng.choice(b'{}[]",:\\0123456789eE.-+ntfu \x00')
    return b.decode("utf-8", errors="replace").replace("\n", " ")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", type=int, default=400)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    rng = random.Random(a.seed)
    docs = []
    for _ in range(a.docs):
        v = rand_value(rng, rng.randrange(0, 5))
        t = json.dumps(v, ensure_ascii=rng.random() < 0.5, separators=rng.choice([(",", ":"), (", ", ": ")]))
        docs.append(t)
        docs.append(mutate(t, rng))
    docs += ["", " ", "[", "]", "{", "}", '"', '"\\u12"', '"\\ud800"', "01", "-", "1e", "[1,]", '{"a":}',
             "tru", "nul", "[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[1]]]]]]]]]]]]]]]]]]]]]]]]]]]]]", '"\\u00e9\\n"',
             "1E400", "-0", "[1 2]", '{"a" 1}', "\"\x01\""]
    tmp = tempfile.mkdtemp(prefix="soarer-jsonfuzz-")
    data = os.path.join(tmp, "docs.txt")
    with open(data, "w") as fh:
        fh.write("\n".join(docs) + "\n")
    src = os.path.join(tmp, "j.soar")
    with open(src, "w") as fh:
        fh.write(PROGRAM.replace("arg_path()", json.dumps(data)))
    bad = 0
    for mode in ([], ["--release"]):
        exe = src[:-5] + ("_r" if mode else "_d")
        subprocess.run([SOARER, "build", "-q", src, "-o", exe] + mode, check=True)
        r = subprocess.run([exe], capture_output=True, timeout=120)
        if r.returncode != 0:
            print(f"{' '.join(mode) or 'debug'}: exit {r.returncode}\n{r.stderr.decode(errors='replace')[-1500:]}")
            bad += 1
            continue
        got = r.stdout.decode("utf-8", errors="replace").split("\n")
        for i, doc in enumerate(docs):
            g = got[i] if i < len(got) else "<missing>"
            try:
                want = floats(json.loads(doc))
                ok_py = "NaN" not in doc and "Infinity" not in doc
            except (ValueError, RecursionError):
                want, ok_py = None, False
            if ok_py and (has_surrogate(want) or has_inf(want)):
                # Python keeps lone UTF-16 surrogates and reads 1e999 as infinity; Soarer
                # rejects lone surrogates and prints non-finite numbers as null
                continue
            if not ok_py:
                if g != "ERROR" and "NaN" not in doc and "Infinity" not in doc:
                    bad += 1
                    if bad <= 12:
                        print(f"ACCEPTED INVALID ({' '.join(mode) or 'debug'}): {doc!r}\n   gave {g!r}")
                continue
            if g == "ERROR":
                bad += 1
                if bad <= 12:
                    print(f"REJECTED VALID ({' '.join(mode) or 'debug'}): {doc!r}")
                continue
            try:
                back = floats(json.loads(g))
            except ValueError:
                bad += 1
                if bad <= 12:
                    print(f"INVALID OUTPUT ({' '.join(mode) or 'debug'}): {doc!r}\n   gave {g!r}")
                continue
            if not same(back, want):
                bad += 1
                if bad <= 12:
                    print(f"WRONG VALUE ({' '.join(mode) or 'debug'}): {doc!r}\n   gave {g!r}")
    print(f"{len(docs)} documents (valid and mutated), debug and release: {bad} problems")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
