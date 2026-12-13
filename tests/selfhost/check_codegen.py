"""Checks that the code generator written in Soarer (selfhost/codegen.soar) generates exactly
the LLVM IR the Python code generator (compiler/soarer/codegen.py) generates.

The Soarer code generator is ported in stages: a task that uses something not ported yet is
left out of its module (and listed). So the modules are compared task by task. Every
function the Soarer side generated must equal the Python one, and every type, global and
declaration it wrote must be one the Python module has. Before the comparison, three kinds
of names are replaced by what they stand for, because a left-out task changes their numbers:
block labels (numbered by one counter for the whole module), string constants (@.sN and
@.cN) and metadata nodes (!N).

It builds selfhost/cgdump.soar, runs it over every program that compiles among the .soar
files of the repository and the cases in tests/selfhost/codegen_cases/, and prints how
many of the Python module's functions the Soarer side generated.

    python3 tests/selfhost/check_codegen.py [--release] [--strict] [--dwarf|--freestanding|--nodebug] [files...]

With --strict, a function the Soarer side left out counts as a difference too. --release
builds the Soarer side optimized; --dwarf, --freestanding and --nodebug choose the kind of
module both sides generate (debug info, a freestanding object, or a release build; the
default is a debug build).
"""
import glob
import itertools
import os
import platform
import re
import subprocess
import sys
import tempfile
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "compiler"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from check_parser import default_files, split_cases  # noqa: E402
from soarer import symbols, typesys  # noqa: E402
from soarer.checker import Checker  # noqa: E402
from soarer.codegen import CodeGen, CodegenError  # noqa: E402
from soarer.diagnostics import CompileError, Reporter  # noqa: E402
from soarer.driver import STDLIB, Program, host_os, std_index  # noqa: E402

ARCH = platform.machine().split("-")[0]


def reset_ids():
    """Each file starts the numbering of variables, task instances and types afresh (the
    Soarer side loads each file into a fresh program)."""
    symbols._var_ids = itertools.count(1)
    symbols._inst_ids = itertools.count(1)
    typesys.TypeInfo._ids = itertools.count(1)
    typesys.TypeVar._ids = itertools.count(1)


def python_ir(path, target_os, mode="debug"):
    """The module the Python code generator makes, or a line saying why there is none."""
    reset_ids()
    r = Reporter(stream=open(os.devnull, "w"))
    prog = Program(r)
    try:
        order = prog.load(path)
    except CompileError:
        return "stopped"
    if r.error_count:
        return "stopped"
    ch = Checker(r, target_os=target_os)
    ch.std_index = std_index()
    try:
        ch.check_program(order)
    except CompileError:
        pass
    if r.error_count:
        return "errors"
    if mode == "freestanding":
        opts = {"debug": False, "source": os.path.basename(path), "freestanding": True, "triple": None}
    else:
        opts = {"debug": mode != "release", "source": os.path.basename(path), "dwarf": mode == "dwarf", "arch": ARCH}
    cg = CodeGen(ch, opts)
    try:
        ir = cg.generate()
    except (CodegenError, RuntimeError) as e:  # layout.py raises RuntimeError for internal errors
        return f"failed\t{e}"
    except CompileError:
        return "errors"
    return "errors" if r.error_count else ir


STR_DEF = re.compile(r'^(@\.[sc]\d+) = private unnamed_addr constant .*?c"((?:[^"\\]|\\.)*)\\00"')
MD_DEF = re.compile(r"^!(\d+) = (.*)$")
MD_REF = re.compile(r"!(\d+)")
STR_REF = re.compile(r"@\.[sc]\d+\b")
FN_NAME = re.compile(r'@("(?:[^"\\]|\\.)*"|[\w.$-]+)\(')
LABEL_DEF = re.compile(r"^([A-Za-z_.][\w.]*):$")


def split_module(text):
    """(functions: name -> normalised lines, other lines: set of normalised lines)."""
    lines = text.split("\n")
    strs = {}
    mds = {}
    for ln in lines:
        m = STR_DEF.match(ln)
        if m:
            strs[m.group(1)] = ("S" if m.group(1)[2] == "s" else "C") + '"' + m.group(2) + '"'
        m = MD_DEF.match(ln)
        if m:
            mds[m.group(1)] = m.group(2)
    md_text = {}

    def md(n, depth=0):
        if n not in md_text:
            body = mds.get(n, "?")
            md_text[n] = "!<" + (MD_REF.sub(lambda x: md(x.group(1), depth + 1), body) if depth < 20 else body) + ">"
        return md_text[n]

    def norm(ln):
        ln = STR_REF.sub(lambda m: strs.get(m.group(0), m.group(0)), ln)
        return MD_REF.sub(lambda m: md(m.group(1)), ln) if "!" in ln else ln

    funcs = {}
    other = set()
    k = 0
    while k < len(lines):
        ln = lines[k]
        if ln.startswith("define "):
            body = []
            while k < len(lines):
                body.append(lines[k])
                if lines[k] == "}":
                    break
                k += 1
            m = FN_NAME.search(body[0])
            labels = {}
            for b in body[1:]:
                d = LABEL_DEF.match(b)
                if d and d.group(1) != "entry":
                    base = d.group(1).rstrip("0123456789")
                    labels[d.group(1)] = f"{base}~{len(labels)}"
            out = []
            for b in body:
                if labels:
                    b = re.sub(r"%([A-Za-z_.][\w.]*)\b", lambda x: "%" + labels.get(x.group(1), x.group(1)), b)
                    d = LABEL_DEF.match(b)
                    if d and d.group(1) in labels:
                        b = labels[d.group(1)] + ":"
                out.append(norm(b))
            funcs[m.group(1) if m else body[0]] = out
        elif ln and not STR_DEF.match(ln) and not MD_DEF.match(ln) and not ln.startswith(";") \
                and not ln.startswith("attributes "):
            other.add(norm(ln))
        k += 1
    return funcs, other


def compare(mine, want, strict):
    """(problem or None, functions matched, functions in the Python module)."""
    if not want.startswith("; Soarer"):
        got = mine.split("\n")[0] if mine else ""
        if got == want or (want.startswith("failed") and got.startswith("failed")):
            return None, 0, 0
        return f"python: {want[:300]}\n  soarer: {got[:300]}", 0, 0
    head = mine.split("\n")[0]
    if head.startswith("failed") or head in ("stopped", "errors"):
        return f"soarer: {head[:600]}", 0, 0
    body, _, tail = mine.partition("\nunported\t")
    body = body.rstrip("\n")
    unported = ("unported\t" + tail).split("\n") if tail else []
    if not unported and body == want.rstrip("\n"):
        n = sum(1 for ln in want.split("\n") if ln.startswith("define "))  # (no metadata expansion)
        return None, n, n  # the whole module is identical
    if strict and not unported:
        mlines, wlines = body.split("\n"), want.rstrip("\n").split("\n")
        for j, (x, y) in enumerate(itertools.zip_longest(mlines, wlines, fillvalue="<none>")):
            if x != y:
                return f"module line {j}:\n  soarer: {x[:400]}\n  python: {y[:400]}", 0, 0
    mf, mo = split_module(body)
    wf, wo = split_module(want)
    for name, lines in mf.items():
        if name == "soar.globals.drop" and unported:
            continue  # it releases the globals the generated tasks used
        w = wf.get(name)
        if w is None:
            return f"function {name} is not in the Python module", 0, len(wf)
        if lines != w:
            for j, (x, y) in enumerate(itertools.zip_longest(lines, w, fillvalue="<none>")):
                if x != y:
                    return f"function {name}, line {j}:\n  soarer: {x[:400]}\n  python: {y[:400]}", 0, len(wf)
    for ln in sorted(mo - wo):
        return f"line not in the Python module: {ln[:400]}", 0, len(wf)
    if strict and len(mf) != len(wf):
        missing = sorted(set(wf) - set(mf))[:5]
        why = "; ".join(u[len("unported\t"):] for u in unported[:3])
        return f"left out {len(wf) - len(mf)} function(s), e.g. {', '.join(missing)} ({why})", len(mf), len(wf)
    return None, len(mf), len(wf)


def run(files, release=False, strict=False, show=5, reasons=False, mode="debug"):
    target_os = host_os()
    with tempfile.TemporaryDirectory() as tmp:
        exe = os.path.join(tmp, "cgdump")
        subprocess.run([os.path.join(ROOT, "bin", "soarer"), "build", "-q", *(["--release"] if release else []),
                        os.path.join(ROOT, "selfhost", "cgdump.soar"), "-o", exe], check=True)
        bad = matched = total = compiled = 0
        why = {}
        for k in range(0, len(files), 8):  # several files per process (the output of a chunk stays in memory)
            chunk = files[k:k + 8]
            r = subprocess.run([exe, STDLIB, target_os, os.getcwd(), ARCH, mode, *chunk], capture_output=True, text=True)
            if r.returncode != 0:
                print(f"cgdump failed on one of {chunk[0]} ...:\n{r.stderr[-3000:]}")
                return len(files), 0, 0, 0
            got = ("\n" + r.stdout.rstrip("\n")).split("\nfile\t")[1:]
            for i, path in enumerate(chunk):
                mine = got[i].partition("\n")[2] if i < len(got) else ""
                for u in mine.split("\n"):
                    if u.startswith("unported\t"):
                        reason = u.split("\t")[-1]
                        why[reason] = why.get(reason, 0) + 1
                try:
                    want = python_ir(path, target_os, mode)
                except Exception:  # a crash of the Python code generator is a finding too
                    want = "python crashed: " + " | ".join(traceback.format_exc().splitlines()[-3:])
                problem, m, t = compare(mine, want, strict)
                matched += m
                total += t
                compiled += t > 0
                if problem:
                    bad += 1
                    if bad <= show:
                        print(f"DIFF {os.path.relpath(path, ROOT)}: {problem}")
        if reasons:
            for reason, n in sorted(why.items(), key=lambda x: -x[1])[:25]:
                print(f"{n:6}  {reason}")
        return bad, matched, total, compiled


def main():
    args = [os.path.abspath(a) for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        args = default_files() + sorted(glob.glob(os.path.join(ROOT, "tests", "selfhost", "codegen_cases", "*.cases")))
    with tempfile.TemporaryDirectory() as tmp:
        tmp = os.path.realpath(tmp)
        files = []
        for a in args:
            files += split_cases(a, tmp) if a.endswith(".cases") else [a]
        mode = next((m[2:] for m in sys.argv if m in ("--dwarf", "--freestanding", "--nodebug")), "debug")
        mode = {"nodebug": "release"}.get(mode, mode)
        bad, matched, total, compiled = run(files, release="--release" in sys.argv, strict="--strict" in sys.argv,
                                            reasons="--reasons" in sys.argv, mode=mode)
    print(f"codegen: {len(files) - bad}/{len(files)} files agree; "
          f"{matched}/{total} functions of {compiled} compiled programs generated by the Soarer side")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
