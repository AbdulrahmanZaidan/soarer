"""The `soarer` command-line tool."""
from __future__ import annotations

import argparse
import io
import os
import subprocess
import sys
import tempfile
import time

from .diagnostics import CompileError, Reporter

VERSION = "0.3.0"


def _out_name(path):
    return os.path.splitext(os.path.basename(path))[0]


def _entry(file):
    """The file to compile: the argument, or the project's entry point."""
    if file:
        return file
    from .project import find_root, load_manifest
    root = find_root(".")
    if root is None:
        raise CompileError("no file given and no soarer.toml found here or in a parent directory\n"
                           "  help: run `soarer build file.soar`, or create a project with `soarer new name`")
    return os.path.join(root, load_manifest(root)["package"]["entry"])


def _default_output(file):
    from .project import find_root, load_manifest
    root = find_root(os.path.dirname(os.path.abspath(file)))
    if root and os.path.abspath(file) == os.path.abspath(os.path.join(root, load_manifest(root)["package"]["entry"])):
        os.makedirs(os.path.join(root, "build"), exist_ok=True)
        return os.path.join(root, "build", load_manifest(root)["package"]["name"])
    return _out_name(file)


def cmd_build(a):
    from .driver import build
    f = _entry(a.file)
    if a.freestanding:
        from .driver import build_freestanding
        out = a.output or _out_name(f) + ".o"
        t = time.time()
        build_freestanding(f, out, target=a.target, emit_ir=a.emit_ir)
        if not a.quiet:
            print(f"built {out} (freestanding object, {time.time() - t:.2f}s)", file=sys.stderr)
        return 0
    out = a.output or _default_output(f)
    if a.target:
        os.environ["SOARER_TARGET"] = a.target
    t = time.time()
    build(f, out, debug=not a.release, emit_ir=a.emit_ir, keep=a.keep_ir,
          dwarf=a.g, extra=("-g",) if a.g else ())
    if not a.quiet:
        print(f"built {out} ({'release' if a.release else 'debug'}, {time.time() - t:.2f}s)", file=sys.stderr)
    return 0


def _run_exe(f, args, release, emit_ir=None, env=None):
    from .driver import build
    d = os.path.join(tempfile.gettempdir(), f"soarer-run-{os.getuid() if hasattr(os, 'getuid') else 0}")
    os.makedirs(d, exist_ok=True)
    out = os.path.join(d, _out_name(f) + f"-{os.getpid()}")
    build(f, out, debug=not release, emit_ir=emit_ir)
    try:
        return subprocess.run([out] + list(args), env=env).returncode
    finally:
        try:
            os.remove(out)
        except OSError:
            pass


def cmd_run(a):
    return _run_exe(_entry(a.file), a.args, a.release, a.emit_ir)


def cmd_check(a):
    from .driver import frontend
    r = Reporter()
    frontend(_entry(a.file), r)
    w = sum(1 for d in r.diags if d.level == "warning")
    print("ok: no errors" + (f", {w} warning(s)" if w else ""), file=sys.stderr)
    return 0


def cmd_test(a):
    from .testrunner import main as run_tests
    paths = a.paths
    if not paths:
        from .project import find_root
        root = find_root(".")
        paths = [os.path.join(root, "tests")] if root else ["tests"]
    return run_tests(paths, jobs=a.jobs, release=a.release, verbose=a.verbose, filter=a.filter)


def _soar_files(paths):
    out = []
    for p in paths or ["."]:
        if os.path.isdir(p):
            for base, dirs, files in os.walk(p):
                dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("build", "node_modules")]
                out += [os.path.join(base, f) for f in sorted(files) if f.endswith(".soar")]
        else:
            out.append(p)
    return out


def cmd_format(a):
    from .fmt import format_source
    bad = 0
    changed = 0
    for f in _soar_files(a.paths):
        with open(f, encoding="utf-8") as fh:
            src = fh.read()
        new = format_source(src, f)
        if new is None:
            print(f"skipped {f}: it has syntax errors (run `soarer check {f}`)", file=sys.stderr)
            bad += 1
            continue
        if new != src:
            changed += 1
            if a.check:
                print(f"would reformat {f}")
            else:
                with open(f, "w", encoding="utf-8") as fh:
                    fh.write(new)
                print(f"formatted {f}")
    if a.check and changed:
        return 1
    return 1 if bad else 0


def cmd_lint(a):
    from .driver import frontend
    from .fmt import format_source
    issues = 0
    for f in _soar_files(a.paths or [_entry(None)] if not a.paths else a.paths):
        stream = io.StringIO()
        r = Reporter(stream=stream)
        try:
            frontend(f, r)
        except CompileError:
            pass
        diag = stream.getvalue()
        if diag:
            print(diag, end="")
        issues += len(r.diags)
        with open(f, encoding="utf-8") as fh:
            src = fh.read()
        for i, line in enumerate(src.split("\n"), 1):
            if len(line) > 110:
                print(f"{f}:{i}: style: line is {len(line)} characters long (limit 110)")
                issues += 1
        new = format_source(src, f)
        if new is not None and new != src:
            print(f"{f}: style: not formatted (run `soarer format {f}`)")
            issues += 1
    print(f"{issues} issue(s)", file=sys.stderr)
    return 1 if issues else 0


def cmd_new(a):
    from .project import new_project
    p = new_project(a.name)
    print(f"created project `{os.path.basename(os.path.abspath(p))}` in {p}/\n"
          f"  cd {p} && soarer run")
    return 0


def _project_root():
    from .project import find_root
    root = find_root(".")
    if root is None:
        raise CompileError("not inside a Soarer project (no soarer.toml found)\n  help: create one with `soarer new name`")
    return root


def cmd_add(a):
    from .project import load_manifest, resolve_deps, write_manifest
    root = _project_root()
    data = load_manifest(root)
    spec = {"path": os.path.relpath(os.path.abspath(a.path), root)} if a.path else (a.version or "*")
    data["dependencies"][a.name] = spec
    write_manifest(root, data)
    resolve_deps(root)
    print(f"added {a.name} ({spec})")
    return 0


def cmd_remove(a):
    from .project import load_manifest, resolve_deps, write_manifest
    root = _project_root()
    data = load_manifest(root)
    if a.name not in data["dependencies"]:
        raise CompileError(f"`{a.name}` is not a dependency")
    del data["dependencies"][a.name]
    write_manifest(root, data)
    resolve_deps(root)
    print(f"removed {a.name}")
    return 0


def cmd_update(a):
    from .project import resolve_deps
    root = _project_root()
    deps = resolve_deps(root, update=True)
    print(f"locked {len(deps)} dependenc{'y' if len(deps) == 1 else 'ies'} in soarer.lock")
    return 0


def cmd_publish(a):
    from .project import publish
    root = _project_root()
    dest = publish(root)
    print(f"published to {dest}")
    return 0


def cmd_bench(a):
    script = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                          "benchmarks", "run.py")
    if a.file:
        # time one program: warm-up + N runs, median
        from .driver import build
        out = os.path.join(tempfile.gettempdir(), "soarer-bench-" + _out_name(a.file))
        build(a.file, out, debug=False)
        subprocess.run([out], stdout=subprocess.DEVNULL)
        ts = []
        for _ in range(a.runs):
            t = time.perf_counter()
            subprocess.run([out], stdout=subprocess.DEVNULL)
            ts.append(time.perf_counter() - t)
        ts.sort()
        print(f"{a.file}: median {ts[len(ts) // 2] * 1000:.1f} ms, min {ts[0] * 1000:.1f} ms over {a.runs} runs")
        return 0
    return subprocess.run([sys.executable, script, "--runs", str(a.runs)]).returncode


def cmd_debug(a):
    import shutil
    from .driver import build
    f = _entry(a.file)
    out = _default_output(f) + "-debug"
    build(f, out, debug=True, extra=("-g",), dwarf=True)
    dbg = shutil.which("lldb") or shutil.which("gdb")
    if not dbg:
        print(f"built {out}; no debugger (lldb/gdb) found on PATH", file=sys.stderr)
        return 1
    print(f"starting {os.path.basename(dbg)} on {out} (Soarer tasks appear under their own names, "
          f"e.g. `b game.soar:12` or `rbreak Player.move`)", file=sys.stderr)
    if "lldb" in dbg:
        fmt = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                           "tools", "lldb", "soarer_lldb.py")
        pre = ["-o", f'command script import "{fmt}"'] if os.path.exists(fmt) else []
        return subprocess.run([dbg] + pre + ["--", out] + a.args).returncode
    return subprocess.run([dbg, "--args", out] + a.args).returncode


def cmd_profile(a):
    import resource
    import shutil
    from .driver import build
    f = _entry(a.file)
    out = os.path.join(tempfile.gettempdir(), "soarer-prof-" + _out_name(f))
    build(f, out, debug=False, extra=("-fno-omit-frame-pointer",))
    sampler = shutil.which("sample") if sys.platform == "darwin" else None
    t = time.perf_counter()
    proc = subprocess.Popen([out] + a.args)
    report = None
    if sampler:
        report = out + ".sample.txt"
        subprocess.run([sampler, str(proc.pid), str(a.seconds), "-file", report],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    code = proc.wait()
    wall = time.perf_counter() - t
    ru = resource.getrusage(resource.RUSAGE_CHILDREN)
    rss = ru.ru_maxrss / (1024 * 1024 if sys.platform == "darwin" else 1024)
    print(f"\nprofile: wall {wall:.3f}s, user {ru.ru_utime:.3f}s, sys {ru.ru_stime:.3f}s, peak memory {rss:.1f} MB",
          file=sys.stderr)
    if report and os.path.exists(report):
        print(f"call-stack samples written to {report}", file=sys.stderr)
    return code


def cmd_docs(a):
    from .docgen import generate
    out = generate(_soar_files(a.paths or ["stdlib"]), a.output)
    print(f"wrote documentation to {out}")
    return 0


def cmd_repl(a):
    from .repl import repl
    return repl()


def main(argv=None):
    p = argparse.ArgumentParser(prog="soarer", description="The Soarer programming language toolchain")
    p.add_argument("--version", action="version", version=f"soarer {VERSION} - Simple by design. Fast by nature.")
    sub = p.add_subparsers(dest="cmd", metavar="command")

    def add(name, fn, help):
        sp = sub.add_parser(name, help=help, description=help)
        sp.set_defaults(fn=fn)
        return sp

    b = add("build", cmd_build, "compile a program (or the current project) to a native executable")
    b.add_argument("file", nargs="?")
    b.add_argument("-o", "--output")
    b.add_argument("--release", action="store_true", help="optimise; keeps bounds checks, drops overflow checks")
    b.add_argument("--emit-ir", metavar="FILE", help="also write the LLVM IR to FILE")
    b.add_argument("--keep-ir", action="store_true")
    b.add_argument("-g", action="store_true", help="include source-level debug information (DWARF)")
    b.add_argument("--freestanding", action="store_true",
                   help="build an object file that needs no C library or Soarer runtime (for kernels, firmware)")
    b.add_argument("--target", help="target triple, e.g. aarch64-none-elf with --freestanding, or x86_64-apple-macos13 "
                        "for a hosted build for another CPU (also settable with SOARER_TARGET)")
    b.add_argument("-q", "--quiet", action="store_true")

    r = add("run", cmd_run, "compile and run a program (or the current project)")
    r.add_argument("file", nargs="?")
    r.add_argument("args", nargs=argparse.REMAINDER)
    r.add_argument("--release", action="store_true")
    r.add_argument("--emit-ir", metavar="FILE")

    c = add("check", cmd_check, "type-check without generating code")
    c.add_argument("file", nargs="?")

    t = add("test", cmd_test, "run test programs (default: the project's tests/ folder)")
    t.add_argument("paths", nargs="*")
    t.add_argument("-j", "--jobs", type=int)
    t.add_argument("-k", "--filter", help="only run tests whose path contains this text")
    t.add_argument("-v", "--verbose", action="store_true")
    t.add_argument("--release", action="store_true")

    be = add("bench", cmd_bench, "run the benchmark suite, or time one program")
    be.add_argument("file", nargs="?")
    be.add_argument("--runs", type=int, default=5)

    f = add("format", cmd_format, "re-indent and tidy source files in place")
    f.add_argument("paths", nargs="*")
    f.add_argument("--check", action="store_true", help="only report files that would change")

    l = add("lint", cmd_lint, "report warnings and style issues")
    l.add_argument("paths", nargs="*")

    d = add("debug", cmd_debug, "build with debug info and start lldb/gdb")
    d.add_argument("file", nargs="?")
    d.add_argument("args", nargs=argparse.REMAINDER)

    pr = add("profile", cmd_profile, "run an optimised build and report time, memory and call-stack samples")
    pr.add_argument("file", nargs="?")
    pr.add_argument("args", nargs=argparse.REMAINDER)
    pr.add_argument("--seconds", type=int, default=10, help="sampling duration (macOS `sample`)")

    n = add("new", cmd_new, "create a new project")
    n.add_argument("name")

    ad = add("add", cmd_add, "add a dependency to soarer.toml")
    ad.add_argument("name")
    ad.add_argument("version", nargs="?")
    ad.add_argument("--path", help="use a local directory instead of the registry")

    rm = add("remove", cmd_remove, "remove a dependency")
    rm.add_argument("name")

    add("update", cmd_update, "re-resolve dependencies and rewrite soarer.lock")
    add("publish", cmd_publish, "publish this package to the package registry")

    dc = add("docs", cmd_docs, "generate HTML API documentation from doc comments")
    dc.add_argument("paths", nargs="*")
    dc.add_argument("-o", "--output", default="docs-api")

    add("repl", cmd_repl, "interactive prompt")

    a = p.parse_args(argv)
    if not a.cmd:
        p.print_help()
        return 0
    try:
        return a.fn(a) or 0
    except CompileError as ex:
        msg = str(ex)
        if msg:
            print(msg, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
