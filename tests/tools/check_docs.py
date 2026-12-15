"""Compile every ```soarer block in the docs and README; run those that read no input.

A block whose first line is `-- fragment` is skipped. Blocks that `use window` or `gl`
are type-checked only.  Exit status 1 if any block fails.
"""
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SOARER = os.path.join(ROOT, "bin", "soarer")
if os.name == "nt":  # bin/soarer is a shell script; on Windows run the compiler itself
    SOARER = os.path.join(ROOT, "build", "soarer.exe")
files = [os.path.join(ROOT, "README.md")] + sorted(
    os.path.join(ROOT, "docs", f) for f in os.listdir(os.path.join(ROOT, "docs")) if f.endswith(".md"))
bad = 0
n = 0
tmp = tempfile.mkdtemp()
for f in files:
    text = open(f, encoding="utf-8").read()
    for m in re.finditer(r"```soarer\n(.*?)```", text, re.S):
        code = m.group(1)
        if code.startswith("-- fragment"):
            continue
        n += 1
        line = text[:m.start()].count("\n") + 2
        path = os.path.join(tmp, f"block{n}.soar")
        with open(path, "w") as fh:
            fh.write(code)
        check_only = re.search(r"^use (window|gl)\b", code, re.M) is not None
        cmd = [SOARER, "check" if check_only else "run", path]
        r = subprocess.run(cmd, capture_output=True, text=True, input="Sam\n41\n", timeout=60)
        if r.returncode != 0:
            bad += 1
            print(f"FAIL {os.path.relpath(f, ROOT)}:{line}\n{r.stderr}{r.stdout}")
print(f"{n - bad}/{n} doc examples ok")
sys.exit(1 if bad else 0)
