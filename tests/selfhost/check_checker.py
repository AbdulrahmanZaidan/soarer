"""Checks that the parts of the type checker written in Soarer (selfhost/checker.soar) find
exactly what the Python checker (compiler/soarer/checker.py) finds.

The checker is being ported in stages. This compares the stages done so far: loading a
program's modules, collecting their declarations, linking objects to their bases, and
resolving every type a declaration names (fields, parameters, results, aliases, `choices`
and their values), with every diagnostic those steps report.

It builds selfhost/checkdump.soar, runs it over every .soar file in the repository plus the
cases in tests/selfhost/check_cases/, prints the same dump from the Python checker, and
compares them. Positions are byte offsets in both dumps.

    python3 tests/selfhost/check_checker.py [--release] [files...]
"""
import glob
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "compiler"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from check_parser import default_files, esc, split_cases  # noqa: E402
from soarer.checker import Checker  # noqa: E402
from soarer.diagnostics import CompileError, Reporter  # noqa: E402
from soarer.driver import STDLIB, Program, host_os, std_index  # noqa: E402
from soarer.symbols import AliasInfo, ModuleRef, OverloadSet, Scope  # noqa: E402
from soarer.typesys import TypeInfo, TypeVar  # noqa: E402

I64_MIN, I64_MAX = -2 ** 63, 2 ** 63 - 1


class Places:
    """Turns spans (character offsets) into `path:begin-end` with byte offsets."""

    def __init__(self):
        self.offs = {}

    def __call__(self, span):
        if span is None:
            return "-"
        f = span.file
        offs = self.offs.get(id(f))
        if offs is None:
            offs = [0]
            for ch in f.text:
                offs.append(offs[-1] + len(ch.encode("utf-8")))
            self.offs[id(f)] = offs

        def b(k):
            return offs[k] if k < len(offs) else offs[-1] + (k - len(offs) + 1)
        return f"{f.path}:{b(span.start)}-{b(span.end)}"


def fresh_subst(base, params):
    s = dict(base)
    for tp in params:
        s[tp.name] = TypeVar()
    return s


def type_text(ch, te, subst, mod):
    if te is None:
        return "_"
    return str(ch.resolve_type(te, subst, mod))


def signature(ch, d, base):
    s = fresh_subst(base, d.type_params)
    parts = []
    for p in d.params:
        pre = "ref " if p.is_ref else ""
        post = "..." if p.variadic else ""
        parts.append(f"{pre}{p.name}: {type_text(ch, p.type, s, d.module)}{post}")
    return "(" + ", ".join(parts) + ") -> " + type_text(ch, d.ret, s, d.module)


def dump_module(ch, m, out):
    ch.module = m
    out.append(f"module {m.name}")
    for name, sym in list(m.symbols.items()):
        if isinstance(sym, ModuleRef):
            out.append(f"  use {name} = {sym.mod.name}")
        elif isinstance(sym, OverloadSet):
            for d in sym.decls:
                out.append(f"  task {name}" + signature(ch, d, {}))
        elif isinstance(sym, AliasInfo):
            d = sym.decl
            s = fresh_subst({}, d.type_params)
            out.append(f"  alias {name} = " + type_text(ch, d.target, s, sym.module))
        elif isinstance(sym, TypeInfo):
            info = sym
            head = f"  {info.kind} {name}"
            if info.type_params:
                head += "<" + ", ".join(info.type_params) + ">"
            if getattr(info, "base_info", None) is not None:
                head += f" from {info.base_info.name}"
            out.append(head)
            decl = info.decl
            subst = {}
            if info.kind == "enum":
                nt = ch.nominal(info, [])
                ch.ensure_fields(nt)
                out.append(f"    base {info.base_int}")
                for vname, val, fields in info.variants:
                    line = f"    {vname} = " + (str(val) if I64_MIN <= val <= I64_MAX else "wide")
                    if fields is not None:
                        line += "(" + ", ".join(f"{fn}: {ft}" for fn, ft in fields) + ")"
                    out.append(line)
            else:
                subst = fresh_subst({}, decl.type_params)
                for b in decl.bases:
                    out.append("    from " + type_text(ch, b, subst, info.module))
                for f in decl.fields:
                    out.append(f"    field {f.name}: " + type_text(ch, f.type, subst, info.module))
            for md in decl.methods:
                out.append(f"    task {md.name}" + signature(ch, md, subst))


def python_dump(path, target_os, places):
    r = Reporter(stream=open(os.devnull, "w"))
    r.quiet = True
    out = [f"file\t{path}"]
    prog = Program(r)
    try:
        order = prog.load(path)
    except CompileError:
        order = None
    if r.error_count:
        out.append("stopped")
    else:
        ch = Checker(r, target_os=target_os)
        ch.std_index = std_index()
        try:
            for m in order:
                ch.modules[m.name] = m
                m.scope = Scope(None, "module")
                m.scope.module = m
            for m in order:
                ch.collect(m)
            ch.link_classes()
            prelude = ch.modules.get("prelude")
            if prelude is not None:
                info = prelude.symbols.get("Error")
                if isinstance(info, TypeInfo):
                    ch.error_type = ch.nominal(info, [])
            for m in order:
                dump_module(ch, m, out)
        except CompileError:
            out.append("aborted")
    for g in r.diags:
        line = f"{g.level}\t{places(g.span)}\t{esc(g.message)}\t{esc(g.help or '')}\t{esc(g.code or '')}"
        for msg, sp in g.notes:
            line += f"\tnote {places(sp)} {esc(msg)}"
        out.append(line)
    return out


def run(files, release=False, show=5):
    target_os = host_os()
    places = Places()
    with tempfile.TemporaryDirectory() as tmp:
        exe = os.path.join(tmp, "checkdump")
        subprocess.run([os.path.join(ROOT, "bin", "soarer"), "build", "-q", *(["--release"] if release else []),
                        os.path.join(ROOT, "selfhost", "checkdump.soar"), "-o", exe], check=True)
        bad = 0
        for k in range(0, len(files), 50):  # many files per process
            chunk = files[k:k + 50]
            r = subprocess.run([exe, STDLIB, target_os, *chunk], capture_output=True, text=True)
            if r.returncode != 0:
                print(f"checkdump failed on one of {chunk[0]} ...:\n{r.stderr[-3000:]}")
                return len(files)
            got = r.stdout.rstrip("\n").split("\nfile\t")
            for i, path in enumerate(chunk):
                mine = (got[i] if i == 0 else "file\t" + got[i]).split("\n")
                want = python_dump(path, target_os, places)
                if mine != want:
                    bad += 1
                    if bad <= show:
                        for j, (x, y) in enumerate(zip(mine + [""] * len(want), want + [""] * len(mine))):
                            if x != y:
                                where = next((c for c in range(min(len(x), len(y))) if x[c] != y[c]),
                                             min(len(x), len(y)))
                                lo = max(0, where - 150)
                                print(f"DIFF {os.path.relpath(path, ROOT)} line {j}, column {where}:\n"
                                      f"  soarer: ...{x[lo:where + 150]}\n  python: ...{y[lo:where + 150]}")
                                break
        return bad


def main():
    args = [os.path.abspath(a) for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        args = default_files() + sorted(glob.glob(os.path.join(ROOT, "tests", "selfhost", "check_cases", "*.cases")))
    with tempfile.TemporaryDirectory() as tmp:
        tmp = os.path.realpath(tmp)
        files = []
        for a in args:
            files += split_cases(a, tmp) if a.endswith(".cases") else [a]
        bad = run(files, release="--release" in sys.argv)
    print(f"checker: {len(files) - bad}/{len(files)} files identical")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
