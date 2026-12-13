"""`soarer repl`: an interactive prompt.

Soarer is compiled, so the REPL keeps the session's accepted input as a program,
recompiles it after each entry and shows only the new output.  Entering a bare
expression shows its value.  Commands: :help :reset :history :quit
(Programs are re-run from the start each time, so `ask` and random values are
re-evaluated; keep side effects small.)
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile

from . import syntax as A
from .diagnostics import CompileError, Reporter, SourceFile
from .parser import parse_source


def _parse_state(text):
    """'ok', 'incomplete' or 'error' for a chunk of input."""
    r = Reporter(stream=io.StringIO())
    try:
        mod = parse_source(SourceFile("<repl>", text), r, "main")
    except Exception:
        return "error", None
    if r.error_count:
        msgs = " ".join(d.message for d in r.diags)
        if "end of file" in msgs:
            return "incomplete", None
        return "error", None
    return "ok", mod


def _compile_run(program, exe):
    from .driver import build
    stream = io.StringIO()
    r = Reporter(stream=stream)
    r.color = sys.stderr.isatty()
    path = os.path.join(os.path.dirname(exe), "repl.soar")
    with open(path, "w") as fh:
        fh.write(program)
    try:
        build(path, exe, debug=True, reporter=r)
    except CompileError:
        return None, stream.getvalue().replace(path, "<repl>")
    res = subprocess.run([exe], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return res, ""


def repl():
    print("Soarer REPL - enter statements or expressions; :help for commands, :quit to leave")
    tmp = tempfile.mkdtemp(prefix="soarer-repl-")
    exe = os.path.join(tmp, "repl")
    history: list[str] = []
    seen = 0
    while True:
        try:
            line = input("soarer> ")
        except EOFError:
            print()
            return 0
        if not line.strip():
            continue
        cmd = line.strip()
        if cmd in (":q", ":quit", ":exit"):
            return 0
        if cmd == ":help":
            print(__doc__)
            continue
        if cmd == ":reset":
            history, seen = [], 0
            print("session cleared")
            continue
        if cmd == ":history":
            print("\n".join(history) or "(empty)")
            continue
        chunk = line
        state, mod = _parse_state(chunk)
        while state == "incomplete":
            try:
                more = input("...   ")
            except EOFError:
                break
            chunk += "\n" + more
            state, mod = _parse_state(chunk)
        if state == "error":
            _, diag = _compile_run(chunk + "\n", exe)
            print(diag, end="", file=sys.stderr)
            continue
        candidates = [chunk]
        if mod is not None and len(mod.body) == 1 and isinstance(mod.body[0], A.ExprStmt):
            candidates.insert(0, f"show {chunk.strip()}")
        diag = ""
        for cand in candidates:
            program = "\n".join(history + [cand]) + "\n"
            res, diag = _compile_run(program, exe)
            if res is None:
                continue
            out = res.stdout
            sys.stdout.write(out[seen:])
            sys.stdout.flush()
            if res.stderr:
                sys.stderr.write(res.stderr)
            if res.returncode == 0:
                history.append(cand)
                seen = len(out)
            diag = ""
            break
        if diag:
            print(diag, end="", file=sys.stderr)
