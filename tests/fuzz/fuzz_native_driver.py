"""Differential fuzzing of the self-hosted compiler as a whole (selfhost/soarer.soar):
mutants of real Soarer programs (the checker fuzzer's mutations, plus random characters)
must give the same exit status and the same printed diagnostics from `soarer check` with
build/soarer as with the Python toolchain. Some mutants are also built (debug and release)
and must give the same result.

    python3 tests/fuzz/fuzz_native_driver.py [count] [seed]
"""
import glob
import os
import random
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests", "selfhost"))

from fuzz_selfhost_checker import mutate  # noqa: E402
from check_native import TEMP_LL  # noqa: E402

PY = os.path.join(ROOT, "bin", "soarer")
NATIVE = os.path.join(ROOT, "build", "soarer")
JUNK = ["\t", "\"", "'", "\\", "é", "€", "😀", "²", "\r", "\x00", "{", "(", "#", "--", "$", "`", "\n"]


def run(cmd, cwd, python):
    env = dict(os.environ, NO_COLOR="1", SOARER_HOME=ROOT)
    env.pop("SOARER_COLOR", None)
    env.pop("SOARER_USE_PYTHON", None)
    if python:
        env["SOARER_USE_PYTHON"] = "1"
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, env=env)
    out = (r.stdout + r.stderr).decode("utf-8", "replace")
    return r.returncode, TEMP_LL.sub("<ir>", out)


def junk(text):
    for _ in range(random.randint(1, 3)):
        k = random.randrange(len(text) + 1)
        text = text[:k] + random.choice(JUNK) + text[k:]
    return text


def compare(case):
    path, build, tmp, k = case
    out = []
    a = run([PY, "check", path], tmp, True)
    b = run([NATIVE, "check", path], tmp, False)
    if a != b:
        out.append(("check", a, b))
    if build and a[0] == 0:
        for mode in ([], ["--release"]):
            ea, eb = os.path.join(tmp, f"a{k}"), os.path.join(tmp, f"b{k}")
            a = run([PY, "build", "-q", *mode, path, "-o", ea], tmp, True)
            b = run([NATIVE, "build", "-q", *mode, path, "-o", eb], tmp, False)
            a = (a[0], a[1].replace(ea, "<exe>"))
            b = (b[0], b[1].replace(eb, "<exe>"))
            if a != b:
                out.append(("build " + " ".join(mode), a, b))
            for e in (ea, eb):
                if os.path.exists(e):
                    os.remove(e)
    return out


def main():
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 200
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    random.seed(seed)
    if not os.path.exists(NATIVE):
        sys.exit("build/soarer is missing: run bootstrap/build.sh first")
    sources = sorted(glob.glob(os.path.join(ROOT, "tests", "run", "*.soar")) +
                     glob.glob(os.path.join(ROOT, "examples", "**", "*.soar"), recursive=True))
    texts = [open(f, encoding="utf-8").read() for f in sources]
    with tempfile.TemporaryDirectory() as tmp:
        tmp = os.path.realpath(tmp)
        cases = []
        for k in range(count):
            text = random.choice(texts)
            text = junk(text) if random.random() < 0.25 else mutate(text)
            p = os.path.join(tmp, f"_mut{k}.soar")
            with open(p, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            cases.append((p, random.random() < 0.15, tmp, k))
        with ThreadPoolExecutor(max_workers=os.cpu_count() or 4) as pool:
            results = list(pool.map(compare, cases))
        bad = [(c, r) for c, r in zip(cases, results) if r]
        for (p, _, _, _), r in bad[:5]:
            what, a, b = r[0]
            print(f"DIFF {os.path.basename(p)} ({what}):\n  python (exit {a[0]}): {a[1][-600:]!r}\n"
                  f"  soarer (exit {b[0]}): {b[1][-600:]!r}")
            keep = os.path.join(ROOT, "build", "fuzz-native-" + os.path.basename(p))
            with open(p, encoding="utf-8") as fh, open(keep, "w", encoding="utf-8", newline="") as out:
                out.write(fh.read())
            print(f"  kept as {os.path.relpath(keep, ROOT)}")
        print(f"native driver fuzz: {count - len(bad)}/{count} mutants agree (seed {seed})")
        sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
