"""Checks the self-hosted compiler (selfhost/soarer.soar) as a whole against the Python
toolchain (bin/soarer with SOARER_USE_PYTHON=1): on every .soar program of the repository and the test folders,
`soarer check` and `soarer build --emit-ir` must give the same exit status, the same
diagnostics on standard error and the same LLVM IR, in debug and release builds.

It also bootstraps the compiler: stage 0 is built by the Python toolchain, stage 1 by
stage 0 and stage 2 by stage 1. All three must generate the same IR, and stages 1 and 2
must be the same executable.

    python3 tests/selfhost/check_native.py [--no-bootstrap] [--keep DIR] [files...]
"""
import glob
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from check_parser import default_files  # noqa: E402

PY = os.path.join(ROOT, "bin", "soarer")
SRC = os.path.join(ROOT, "selfhost", "soarer.soar")


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


TEMP_LL = re.compile(r"[^\s:]*\.ll\b")


def run(cmd, cwd):
    env = dict(os.environ, NO_COLOR="1", SOARER_HOME=ROOT)
    env.pop("SOARER_COLOR", None)
    env.pop("SOARER_USE_PYTHON", None)
    if cmd[0] == PY:
        env["SOARER_USE_PYTHON"] = "1"    # bin/soarer would otherwise run build/soarer
    try:
        # a stuck compiler fails the check instead of stalling CI
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env=env, timeout=300)
    except subprocess.TimeoutExpired:
        sys.exit(f"timed out after 300 s: {' '.join(cmd)}")
    # the name of the temporary IR file (in clang's messages) differs from run to run
    return r.returncode, TEMP_LL.sub("<ir>", r.stdout + r.stderr)


def bootstrap(tmp):
    """Stages 0, 1 and 2; gives the stage-2 compiler."""
    exes, irs = [], []
    compiler = [PY]
    for k in range(3):
        d = os.path.join(tmp, f"stage{k}")
        os.makedirs(d)
        exe, ir = os.path.join(d, "soarer"), os.path.join(d, "soarer.ll")
        code, out = run(compiler + ["build", "--release", "-q", SRC, "-o", exe, "--emit-ir", ir], ROOT)
        if code != 0:
            sys.exit(f"stage {k} failed:\n{out}")
        exes.append(exe)
        irs.append(ir)
        compiler = [exe]
    # stage 0 is linked by the Python toolchain (one module); stages 1 and 2 by the Soarer
    # driver, which compiles large release builds in parts with ThinLTO: all three must
    # generate the same IR, and stages 1 and 2 must be the same executable
    ir_hashes = {sha(p) for p in irs}
    exe_hashes = {sha(p) for p in exes[1:]}
    if len(ir_hashes) != 1 or len(exe_hashes) != 1:
        sys.exit(f"bootstrap is not reproducible: IR {sorted(ir_hashes)}, executables {sorted(exe_hashes)}")
    print(f"bootstrap: stages 0, 1 and 2 generate the same IR ({ir_hashes.pop()[:12]}); stages 1 and 2 are the "
          f"same executable ({exe_hashes.pop()[:12]}, {os.path.getsize(exes[2])} bytes)")
    return exes[2]


def compare_file(native, path, tmp, k):
    """Problems found for one program (an empty list when both sides agree)."""
    problems = []
    cwd = ROOT
    a = run([PY, "check", path], cwd)
    b = run([native, "check", path], cwd)
    if a != b:
        problems.append(("check", a, b))
    for mode in ([], ["--release"]):
        out_a = os.path.join(tmp, f"a{k}{len(mode)}")
        out_b = os.path.join(tmp, f"b{k}{len(mode)}")
        a = run([PY, "build", "-q", *mode, path, "-o", out_a, "--emit-ir", out_a + ".ll"], cwd)
        b = run([native, "build", "-q", *mode, path, "-o", out_b, "--emit-ir", out_b + ".ll"], cwd)
        if a != b:
            problems.append(("build " + " ".join(mode), a, b))
        elif a[0] == 0:
            with open(out_a + ".ll") as fa, open(out_b + ".ll") as fb:
                if fa.read() != fb.read():
                    problems.append(("IR " + " ".join(mode), (0, "IR differs"), (0, "")))
        for f in (out_a, out_b, out_a + ".ll", out_b + ".ll"):
            if os.path.exists(f):
                os.remove(f)
    return problems


def main():
    args = [os.path.abspath(a) for a in sys.argv[1:] if not a.startswith("--")]
    files = args or default_files() + sorted(glob.glob(os.path.join(ROOT, "tests", "*", "*.soar")))
    files = sorted(set(files))
    with tempfile.TemporaryDirectory() as tmp:
        tmp = os.path.realpath(tmp)
        if "--no-bootstrap" in sys.argv:
            native = os.path.join(tmp, "soarer")
            code, out = run([PY, "build", "--release", "-q", SRC, "-o", native], ROOT)
            if code != 0:
                sys.exit(out)
        else:
            native = bootstrap(tmp)
        with ThreadPoolExecutor(max_workers=os.cpu_count() or 4) as pool:
            results = list(pool.map(lambda kf: compare_file(native, kf[1], tmp, kf[0]), enumerate(files)))
        bad = 0
        for path, problems in zip(files, results):
            if problems:
                bad += 1
                if bad <= 5:
                    what, a, b = problems[0]
                    print(f"DIFF {os.path.relpath(path, ROOT)} ({what}):\n  python (exit {a[0]}): {a[1][-800:]!r}\n"
                          f"  soarer (exit {b[0]}): {b[1][-800:]!r}")
        print(f"native: {len(files) - bad}/{len(files)} programs give the same check and build results "
              f"(debug and release) as the Python toolchain")
        if "--keep" in sys.argv:
            shutil.copy(native, sys.argv[sys.argv.index("--keep") + 1])
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
