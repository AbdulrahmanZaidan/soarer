"""Checks that the parts of the type checker written in Soarer (selfhost/checker.soar) find
exactly what the Python checker (compiler/soarer/checker.py) finds.

It compares the whole check of each program: every declaration with the types it names,
every task instance with the type of each expression in its body and what the checker
decided about it (the kind of call, member, index, cast or conversion), every type's fields
and checked default values, and every diagnostic, in order.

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
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "compiler"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from check_parser import default_files, esc, split_cases  # noqa: E402
from soarer.checker import Checker  # noqa: E402
from soarer.diagnostics import CompileError, Reporter  # noqa: E402
from soarer.driver import STDLIB, Program, host_os, std_index  # noqa: E402
from soarer.symbols import AliasInfo, ModuleRef, OverloadSet  # noqa: E402
from soarer import syntax as A  # noqa: E402
from soarer.typesys import TypeInfo, TypeVar, zonk  # noqa: E402

I64_MIN, I64_MAX = -2 ** 63, 2 ** 63 - 1


class Places:
    """Turns spans (character offsets) into `path:begin-end` with byte offsets."""

    def __init__(self):
        self.offs = {}

    def __call__(self, span):
        if span is None:
            return "-"
        f = span.file
        got = self.offs.get(id(f))
        if got is not None and got[0] is f:
            offs = got[1]
        else:
            offs = [0]
            for ch in f.text:
                offs.append(offs[-1] + len(ch.encode("utf-8")))
            self.offs[id(f)] = (f, offs)  # keeping f alive: Python reuses the ids of freed objects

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


EXPR_KINDS = {c.__name__ for c in vars(A).values() if isinstance(c, type) and issubclass(c, A.Expr)} - {"Expr"}


def mode_of(n):
    """What the checker decided about an expression (its call kind, member kind ...)."""
    k = type(n).__name__
    if k == "Convert":
        return n.kind
    if k in ("Name", "Me"):
        ref = getattr(n, "ref", None)
        return ref[0] if ref else ""
    if k == "Call":
        m = getattr(n, "ckind", None) or ""
        b = getattr(n, "bname", None)
        return f"{m}/{b}" if b else m
    if k == "ListLit":
        return "array" if getattr(n, "is_array", False) else ""
    if k == "MapLit":
        return "set" if getattr(n, "is_set", False) else ""
    attr = {"Member": "mkind", "Index": "ikind", "Cast": "ckind", "Binary": "cmp", "WaitExpr": "wkind"}.get(k)
    return (getattr(n, attr, None) or "") if attr else ""


def walk(n, out, places):
    """Every checked expression inside a node, in the order of the dataclass fields."""
    if isinstance(n, (list, tuple)):
        for x in n:
            walk(x, out, places)
        return
    if not isinstance(n, A.Node):
        return
    if type(n).__name__ in EXPR_KINDS and hasattr(n, "ty"):
        where = places(n.span).rsplit(":", 1)[1]
        out.append(f"  {type(n).__name__} {where} {zonk(n.ty)} {mode_of(n)}")
    for name in n.__dataclass_fields__:
        if name not in ("span", "owner", "module"):
            walk(getattr(n, name, None), out, places)


def dump_fns(ch, out, places):
    for fi in ch.all_fns:
        ps = ", ".join(f"{p.name}: {zonk(p.ty)}" for p in fi.params)
        ret = "_" if fi.kind in ("main", "init") else str(zonk(fi.ret))
        out.append(f"fn {fi.name} {fi.kind}({ps}) -> {ret}" + (" fails" if fi.may_fail else ""))
        walk(fi.body or [], out, places)


def dump_types(ch, out, places):
    for nt in ch.nominals:
        if not nt.resolved or not nt.fields:
            continue
        out.append(f"type {nt}")
        for f in nt.fields:
            out.append(f" field {f[0]}: {zonk(f[1])}")
            walk(f[2], out, places)


def python_dump(path, target_os, places):
    # not quiet: the checker behaves differently when it is (score_candidate), and the
    # Soarer side is not quiet either; the messages go to /dev/null
    r = Reporter(stream=open(os.devnull, "w"))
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
            try:
                ch.check_program(order)
            except CompileError as e:
                if not str(e).endswith("error(s)"):  # check_program ends by raising when there are errors
                    raise
            for m in order:
                dump_module(ch, m, out)
            dump_fns(ch, out, places)
            dump_types(ch, out, places)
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
                try:
                    want = python_dump(path, target_os, places)
                except Exception:  # a crash of the Python checker is a finding too
                    want = ["python checker crashed:", *traceback.format_exc().splitlines()[-3:]]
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
