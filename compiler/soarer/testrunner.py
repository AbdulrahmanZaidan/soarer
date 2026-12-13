"""`soarer test`: compile and run test programs.

A test is any `.soar` file in the given directories (default: `tests/`).
* If `name.out` exists, the program's standard output must equal it.
* If the file contains `-- expect-error: TEXT` lines, compilation must fail and
  every TEXT must appear in the diagnostics.
* `-- debug-only` skips the test in release mode (e.g. overflow checks, full stack traces).
* If it contains `-- expect-panic: TEXT`, the program must exit with status 101
  and print TEXT to standard error.
* Otherwise the program must exit with status 0 (use `assert`).
"""
from __future__ import annotations

import io
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

from .diagnostics import CompileError, Reporter


def find_tests(paths):
    out = []
    for p in paths:
        if os.path.isfile(p):
            out.append(p)
            continue
        for root, dirs, files in os.walk(p):
            dirs.sort()
            for f in sorted(files):
                if f.endswith(".soar") and not f.startswith(("_", ".")):
                    out.append(os.path.join(root, f))
    return out


def run_one(path, tmpdir, release=False):
    from .driver import build
    with open(path, encoding="utf-8") as fh:
        src = fh.read()
    expect_err = re.findall(r"--\s*expect-error:\s*(.+)", src)
    expect_panic = re.findall(r"--\s*expect-panic:\s*(.+)", src)
    if release and re.search(r"--\s*debug-only\b", src):
        return True, "skipped (debug-only)"
    out_file = os.path.splitext(path)[0] + ".out"
    in_file = os.path.splitext(path)[0] + ".in"
    stream = io.StringIO()
    r = Reporter(stream=stream)
    r.color = False
    exe = os.path.join(tmpdir, re.sub(r"[^A-Za-z0-9]", "_", path))
    t0 = time.time()
    try:
        build(path, exe, debug=not release, reporter=r)
    except CompileError as ex:
        diag = stream.getvalue() + str(ex)
        if expect_err:
            missing = [e.strip() for e in expect_err if e.strip() not in diag]
            if missing:
                return False, f"diagnostics did not mention: {missing}\n{diag}"
            return True, ""
        return False, "compile error:\n" + diag
    if expect_err:
        return False, f"expected a compile error mentioning {expect_err}, but it compiled"
    stdin = open(in_file, "rb") if os.path.exists(in_file) else subprocess.DEVNULL
    try:
        res = subprocess.run([exe], stdin=stdin, capture_output=True, timeout=60,
                             env=dict(os.environ, SOARER_NO_COLOR="1"))
    except subprocess.TimeoutExpired:
        return False, "timed out after 60s"
    finally:
        if stdin is not subprocess.DEVNULL:
            stdin.close()
        try:
            os.remove(exe)
        except OSError:
            pass
    stdout = res.stdout.decode("utf-8", "replace")
    stderr = res.stderr.decode("utf-8", "replace")
    if expect_panic:
        if res.returncode == 0:
            return False, f"expected the program to fail, but it exited normally\n{stderr}"
        missing = [e.strip() for e in expect_panic if e.strip() not in stderr]
        if missing:
            return False, f"panic output did not mention {missing}:\n{stderr}"
        return True, ""
    if os.path.exists(out_file):
        with open(out_file, encoding="utf-8") as fh:
            want = fh.read()
        if stdout != want:
            import difflib
            diff = "".join(difflib.unified_diff(want.splitlines(True), stdout.splitlines(True),
                                                "expected", "actual"))
            return False, f"output differs (exit {res.returncode}):\n{diff}\n{stderr}"
        if res.returncode != 0:
            return False, f"exit status {res.returncode}\n{stderr}"
        return True, ""
    if res.returncode != 0:
        return False, f"exit status {res.returncode}\n{stdout}{stderr}"
    return True, ""


def main(paths, jobs=None, release=False, verbose=False, filter=None):
    tests = find_tests(paths or ["tests"])
    if filter:
        tests = [t for t in tests if filter in t]
    if not tests:
        print("no tests found", file=sys.stderr)
        return 1
    tmpdir = tempfile.mkdtemp(prefix="soarer-test-")
    t0 = time.time()
    failed = []
    jobs = jobs or min(8, os.cpu_count() or 2)
    with ThreadPoolExecutor(jobs) as ex:
        results = list(ex.map(lambda p: (p, *run_one(p, tmpdir, release)), tests))
    for p, ok, msg in results:
        if ok:
            if verbose:
                print(f"  ok    {p}")
        else:
            failed.append(p)
            print(f"  FAIL  {p}\n" + "\n".join("        " + l for l in msg.splitlines()[:60]))
    dt = time.time() - t0
    print(f"\n{len(tests) - len(failed)} passed, {len(failed)} failed ({dt:.1f}s)")
    return 1 if failed else 0
