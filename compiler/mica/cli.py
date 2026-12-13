"""The `mica` command-line tool."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile

from .diagnostics import CompileError, Reporter

VERSION = "0.1.0"


def _out_name(path):
    return os.path.splitext(os.path.basename(path))[0]


def cmd_build(a):
    from .driver import build
    out = a.output or _out_name(a.file)
    build(a.file, out, debug=not a.release, emit_ir=a.emit_ir, keep=a.keep_ir)
    return 0


def cmd_run(a):
    from .driver import build
    d = os.path.join(tempfile.gettempdir(), f"mica-run-{os.getuid() if hasattr(os, 'getuid') else 0}")
    os.makedirs(d, exist_ok=True)
    out = os.path.join(d, _out_name(a.file) + f"-{os.getpid()}")
    build(a.file, out, debug=not a.release, emit_ir=a.emit_ir)
    try:
        res = subprocess.run([out] + a.args)
    finally:
        try:
            os.remove(out)
        except OSError:
            pass
    return res.returncode


def cmd_check(a):
    from .driver import frontend
    r = Reporter()
    frontend(a.file, r)
    w = sum(1 for d in r.diags if d.level == "warning")
    print(f"ok: no errors" + (f", {w} warning(s)" if w else ""), file=sys.stderr)
    return 0


def cmd_test(a):
    from .testrunner import main as run_tests
    return run_tests(a.paths, jobs=a.jobs, release=a.release, verbose=a.verbose, filter=a.filter)


def main(argv=None):
    p = argparse.ArgumentParser(prog="mica", description="The Mica programming language toolchain")
    p.add_argument("--version", action="version", version=f"mica {VERSION}")
    sub = p.add_subparsers(dest="cmd")

    b = sub.add_parser("build", help="compile a program to a native executable")
    b.add_argument("file")
    b.add_argument("-o", "--output")
    b.add_argument("--release", action="store_true", help="optimise and drop debug checks")
    b.add_argument("--emit-ir", metavar="FILE", help="also write the LLVM IR to FILE")
    b.add_argument("--keep-ir", action="store_true")
    b.set_defaults(fn=cmd_build)

    r = sub.add_parser("run", help="compile and run a program")
    r.add_argument("file")
    r.add_argument("args", nargs=argparse.REMAINDER)
    r.add_argument("--release", action="store_true")
    r.add_argument("--emit-ir", metavar="FILE")
    r.set_defaults(fn=cmd_run)

    c = sub.add_parser("check", help="type-check without generating code")
    c.add_argument("file")
    c.set_defaults(fn=cmd_check)

    t = sub.add_parser("test", help="run test programs (default directory: tests/)")
    t.add_argument("paths", nargs="*")
    t.add_argument("-j", "--jobs", type=int)
    t.add_argument("-k", "--filter", help="only run tests whose path contains this text")
    t.add_argument("-v", "--verbose", action="store_true")
    t.add_argument("--release", action="store_true")
    t.set_defaults(fn=cmd_test)

    a = p.parse_args(argv)
    if not a.cmd:
        p.print_help()
        return 0
    try:
        return a.fn(a)
    except CompileError as ex:
        msg = str(ex)
        if msg:
            print(msg, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
