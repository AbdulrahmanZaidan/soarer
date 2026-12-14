"""Checks `soarer format`, `lint`, `docs` and `repl` of the self-hosted compiler
(build/soarer) against the Python toolchain (compiler/soarer/fmt.py, docgen.py, repl.py, cli.py).

`format`: every .soar file of the repository, and mangled copies of them (lines re-indented
at random, tabs, trailing spaces, extra blank lines, Windows line ends), are formatted by
both; the resulting files, the output and the exit status must be the same, with and
without --check.

`lint`: run by both on a sample of the files and of the mangled copies; the output and the
exit status must be the same.

`repl`: scripted sessions (statements, bare expressions, blocks and brackets over several
lines, compile and run-time errors, the commands) must print the same.

`docs`: both write the pages for all the files (except those made to stop the parser, on
which the Python version fails); the pages must be the same.

    python3 tests/selfhost/check_format.py [--native PATH] [--seed N] [--copies N]
"""
import argparse
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from check_parser import default_files  # noqa: E402


def run(cmd, cwd, python):
    env = dict(os.environ, NO_COLOR="1", SOARER_HOME=ROOT)
    env.pop("SOARER_COLOR", None)
    env.pop("SOARER_USE_PYTHON", None)
    if python:
        env["PYTHONPATH"] = os.path.join(ROOT, "compiler")
        cmd = [sys.executable, "-m", "soarer.cli"] + cmd
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, env=env, timeout=600)
    except subprocess.TimeoutExpired:
        sys.exit(f"timed out: {' '.join(cmd)}")
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


REPL_SESSIONS = [
    "x = 41\nx + 1\nshow \"hi\"\nwhen x > 40\nshow \"big\"\nend\ny = undefined_name\n:history\nshow x\n",
    ":help\nxs = [1, 2,\n3]\nxs\nxs[10]\nshow xs.len\n:reset\n:history\nz = 5 +\nwhen true\nshow 1\n",
    "task sq(n: int) -> int\ngive n * n\nend\nsq(7)\nloop i from 0 until 3\nshow i\nend\n:quit\nshow 9\n",
    "\n   \n\"text\"\n1 / 0\nnames = {\"a\": 1}\nnames\n",
]
TEMP_REPL = re.compile(r"soarer-repl-[^/\s]*")


def mangle(text, rnd):
    lines = text.split("\n")
    out = []
    for line in lines:
        k = rnd.random()
        body = line.lstrip(" ")
        if k < 0.15:
            line = " " * rnd.randrange(0, 13) + body
        elif k < 0.2:
            line = "\t" * rnd.randrange(1, 3) + body
        elif k < 0.25:
            line = line + " " * rnd.randrange(1, 4)
        elif k < 0.28:
            out.append("")
        out.append(line)
    text = "\n".join(out)
    if rnd.random() < 0.2:
        text = text.replace("\n", "\r\n")
    if rnd.random() < 0.3:
        text = text.rstrip("\n")
    if rnd.random() < 0.3:
        text += "\n\n\n"
    return text


def tree(d):
    out = {}
    for base, _, files in os.walk(d):
        for f in files:
            p = os.path.join(base, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, d)] = fh.read()
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--native", default=os.path.join(ROOT, "build", "soarer"))
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--copies", type=int, default=2, help="mangled copies of each file")
    a = ap.parse_args()
    native = os.path.abspath(a.native)
    rnd = random.Random(a.seed)
    files = sorted(set(default_files()))
    tmp = tempfile.mkdtemp(prefix="soarer-fmtcheck-")
    try:
        src = os.path.join(tmp, "src")
        stoppers = set()      # files made to stop the parser (the Python docs command fails on them)
        for i, f in enumerate(files):
            with open(f, "rb") as fh:
                data = fh.read()
            name = f"f{i:04d}"
            if os.path.basename(f).startswith("_too_many"):
                stoppers.add(name)
            dst = os.path.join(src, "orig", name + ".soar")
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, "wb") as fh:
                fh.write(data)
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                continue
            for c in range(a.copies):
                d = os.path.join(src, f"m{c}", name + ".soar")
                os.makedirs(os.path.dirname(d), exist_ok=True)
                with open(d, "wb") as fh:
                    fh.write(mangle(text, rnd).encode("utf-8"))
        n_files = sum(len(v) for v in [tree(src)])
        problems = []
        for check in (["--check"], []):
            res = {}
            for side, python in (("native", False), ("python", True)):
                d = os.path.join(tmp, side)
                shutil.copytree(src, d)
                cmd = ([] if python else [native]) + ["format"] + check + ["."]
                res[side] = run(cmd, d, python) + (tree(d),)
                shutil.rmtree(d)
            (cn, on, en, tn), (cp, op, ep, tp) = res["native"], res["python"]
            what = "format " + " ".join(check)
            if cn != cp:
                problems.append(f"{what}: exit status {cn} (native) vs {cp} (Python)")
            if sorted(on.splitlines()) != sorted(op.splitlines()):
                problems.append(f"{what}: different output\n--- native\n{on[:2000]}\n--- Python\n{op[:2000]}")
            if sorted(en.splitlines()) != sorted(ep.splitlines()):
                problems.append(f"{what}: different errors\n--- native\n{en[:2000]}\n--- Python\n{ep[:2000]}")
            diff = [k for k in tp if tn.get(k) != tp[k]]
            for k in diff[:5]:
                problems.append(f"{what}: {k} formatted differently")
        # lint on a sample (it runs the checker, which is slower)
        sample = sorted(tree(src))
        rnd.shuffle(sample)
        sample = sample[:60]
        lint_same = 0
        for rel in sample:
            r = [run(([] if py else [native]) + ["lint", rel], src, py) for py in (False, True)]
            if r[0] != r[1]:
                problems.append(f"lint {rel}: native {r[0]!r:.1500} vs Python {r[1]!r:.1500}")
            else:
                lint_same += 1
        # repl
        for i, session in enumerate(REPL_SESSIONS):
            r = []
            for python in (False, True):
                env = dict(os.environ, NO_COLOR="1", SOARER_HOME=ROOT)
                env.pop("SOARER_USE_PYTHON", None)
                cmd = [native, "repl"]
                if python:
                    env["PYTHONPATH"] = os.path.join(ROOT, "compiler")
                    cmd = [sys.executable, "-m", "soarer.cli", "repl"]
                p = subprocess.run(cmd, input=session.encode(), capture_output=True, env=env, timeout=600)
                r.append((p.returncode, p.stdout.decode(), TEMP_REPL.sub("<tmp>", p.stderr.decode())))
            if r[0] != r[1]:
                problems.append(f"repl session {i}: native {r[0]!r:.1500} vs Python {r[1]!r:.1500}")
        # docs
        doc_files = [k for k in sorted(tree(src)) if os.path.basename(k)[:-5] not in stoppers]
        pages = {}
        for side, python in (("native", False), ("python", True)):
            d = os.path.join(tmp, "docs-" + side)
            r = run(([] if python else [native]) + ["docs"] + doc_files + ["-o", d], src, python)
            if r[0] != 0:
                problems.append(f"docs ({side}) failed: {r[2][-1500:]}")
            pages[side] = tree(d) if os.path.isdir(d) else {}
        if pages["native"] != pages["python"]:
            diff = sorted(k for k in set(pages["native"]) | set(pages["python"])
                          if pages["native"].get(k) != pages["python"].get(k))
            problems.append(f"docs: {len(diff)} page(s) differ, e.g. {diff[:5]}")
        if problems:
            for p in problems[:10]:
                print(p)
            sys.exit(f"format: {len(problems)} difference(s)")
        print(f"format: {n_files} files formatted alike (with and without --check); "
              f"lint: {lint_same}/{len(sample)} files alike; docs: {len(pages['native'])} pages alike; "
              f"repl: {len(REPL_SESSIONS)} sessions alike")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
