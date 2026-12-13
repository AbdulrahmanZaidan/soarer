"""Checks selfhost/project.soar against Python: SHA-256 against hashlib, and the TOML reader
against tomllib (on manifests it accepts; for text tomllib rejects, Soarer must reject it too,
except for the TOML features manifests do not use, which are skipped).

    python3 tests/selfhost/check_project.py [--seed N] [--count N]
"""
import hashlib
import json
import os
import random
import subprocess
import sys
import tempfile
import tomllib

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SOARER = os.path.join(ROOT, "bin", "soarer")

KEYS = ["name", "version", "entry", "lib", "a-b", "x_1", '"quoted key"', "'lit'"]
STRS = ['"plain"', '"esc \\" \\\\ \\n \\t \\u00e9 \\U0001F600"', "'literal \\n'", '"ünï €"', '""']


def value(rng, depth=0):
    r = rng.random()
    if r < 0.4:
        return rng.choice(STRS)
    if r < 0.55:
        return rng.choice(["1", "-7", "3.5", "1_000", "0", "true", "false", "1e3"])
    if r < 0.75 and depth < 2:
        return "[" + ", ".join(value(rng, depth + 1) for _ in range(rng.randint(0, 3))) + rng.choice(["", ","]) + "]"
    if depth < 2:
        items = {}
        for _ in range(rng.randint(0, 3)):
            items[rng.choice(KEYS)] = value(rng, depth + 1)
        return "{ " + ", ".join(f"{k} = {v}" for k, v in items.items()) + " }"
    return '"leaf"'


def manifest(rng):
    lines = []
    if rng.random() < 0.3:
        lines.append("# a comment")
    for table in rng.sample(["package", "dependencies", "build", "a.b"], rng.randint(1, 3)):
        lines.append(f"[{table}]" + rng.choice(["", "  # c"]))
        for k in rng.sample(KEYS, rng.randint(0, 4)):
            lines.append(f"{k} = {value(rng)}" + rng.choice(["", " # c"]))
        lines.append("")
    text = "\n".join(lines) + "\n"
    if rng.random() < 0.2:   # break it
        i = rng.randrange(len(text))
        text = text[:i] + rng.choice(["=", "[", '"', "}", "\n", "x"]) + text[i + 1:]
    return text


def main():
    seed = int(sys.argv[sys.argv.index("--seed") + 1]) if "--seed" in sys.argv else 1
    count = int(sys.argv[sys.argv.index("--count") + 1]) if "--count" in sys.argv else 300
    rng = random.Random(seed)
    with tempfile.TemporaryDirectory() as tmp:
        exe = os.path.join(tmp, "projdump")
        subprocess.run([SOARER, "build", "--release", "-q", os.path.join(ROOT, "selfhost", "projdump.soar"),
                        "-o", exe], check=True)
        files, want = [], []
        for k in range(count):
            n = rng.choice([0, 1, 55, 56, 63, 64, 65, 119, 120, 128, rng.randint(0, 3000)])
            data = "".join(rng.choice("abc\n é€😀") for _ in range(n))
            p = os.path.join(tmp, f"f{k}.txt")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(data)
            files.append(p)
            want.append("sha " + hashlib.sha256(data.encode()).hexdigest())
        for k in range(count):
            text = manifest(rng)
            p = os.path.join(tmp, f"m{k}.toml")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(text)
            try:
                doc = tomllib.loads(text)
                expect = "toml " + json.dumps(doc)
            except tomllib.TOMLDecodeError:
                expect = "toml error"
            files.append(p)
            want.append("sha " + hashlib.sha256(text.encode()).hexdigest())
            want.append(expect)
        out = subprocess.run([exe, *files], capture_output=True, text=True, check=True).stdout.splitlines()
        bad = 0
        for i, (w, g) in enumerate(zip(want, out)):
            if w == g:
                continue
            if w.startswith("toml {") and g.startswith("toml {") and json.loads(w[5:]) == json.loads(g[5:]):
                continue
            if w.startswith("toml {") and g == "toml error" or w == "toml error" and g.startswith("toml"):
                bad += 1
                if bad <= 5:
                    print(f"DIFF line {i}:\n  python: {w[:300]}\n  soarer: {g[:300]}")
                continue
            bad += 1
            if bad <= 5:
                print(f"DIFF line {i}:\n  python: {w[:300]}\n  soarer: {g[:300]}")
        if len(out) != len(want):
            print(f"line counts differ: {len(want)} vs {len(out)}")
            bad += 1
        print(f"project: {len(want) - bad}/{len(want)} results match (sha256 and TOML, seed {seed})")
        sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
