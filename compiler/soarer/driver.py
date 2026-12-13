"""Module loading, compilation pipeline and native linking."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys

from . import syntax as A
from .checker import Checker
from .codegen import CodeGen, CodegenError
from .diagnostics import CompileError, Reporter, SourceFile
from .parser import parse_source
from .symbols import ModuleInfo, ModuleRef

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STDLIB = os.path.join(ROOT, "stdlib")
RUNTIME = os.path.join(ROOT, "runtime")
RUNTIME_SRCS = ["soar_rt.c", "soar_sys.c", "soar_net.c"]


def cache_dir():
    d = os.environ.get("SOARER_CACHE") or os.path.join(os.path.expanduser("~"), ".cache", "soarer")
    os.makedirs(d, exist_ok=True)
    return d


class Program:
    def __init__(self, reporter):
        self.r = reporter
        self.modules: dict[str, ModuleInfo] = {}
        self.deps: dict[str, list[str]] = {}
        self.order: list[ModuleInfo] = []
        self.search = [STDLIB]
        self.packages: dict[str, str] = {}  # dependency name -> library entry file

    def parse_file(self, path, name, text=None):
        if text is None:
            try:
                with open(path, encoding="utf-8") as fh:
                    text = fh.read()
            except OSError as ex:
                self.r.error(f"cannot read `{path}`: {ex.strerror}")
                return None
        src = SourceFile(path, text)
        return parse_source(src, self.r, name)

    def resolve_use(self, u: A.UseDecl, from_path):
        base = os.path.dirname(os.path.abspath(from_path))
        if u.file:
            cand = [os.path.join(base, u.file)]
            name = os.path.splitext(os.path.basename(u.file))[0]
        elif u.path and u.path[0] in self.packages and len(u.path) == 1:
            return u.path[0], self.packages[u.path[0]]
        else:
            rel = os.path.join(*u.path) + ".soar"
            cand = [os.path.join(base, rel)] + [os.path.join(d, rel) for d in self.search] + \
                [os.path.join(d, *u.path, "main.soar") for d in self.search]
            name = ".".join(u.path)
        for c in cand:
            if os.path.isfile(c):
                return name, os.path.abspath(c)
        return name, None

    def load(self, main_path, main_text=None, prelude=True):
        names = []
        if prelude:
            self._load_one("prelude", os.path.join(STDLIB, "prelude.soar"), False)
        self._load_one("main", main_path, True, main_text)
        # topological order: dependencies first
        seen, order = set(), []

        def visit(n, stack=()):
            if n in seen:
                return
            if n in stack:
                return
            for d in self.deps.get(n, []):
                visit(d, stack + (n,))
            seen.add(n)
            order.append(self.modules[n])
        if prelude:
            visit("prelude")
        visit("main")
        self.order = order
        return order

    def _load_one(self, name, path, is_main, text=None):
        if name in self.modules:
            return self.modules[name]
        ast = self.parse_file(path, name, text)
        if ast is None:
            return None
        mi = ModuleInfo(name, ast, is_main)
        mi.path = path
        self.modules[name] = mi
        self.deps[name] = []
        if name != "prelude" and "prelude" in self.modules:
            mi.imports.append(self.modules["prelude"])
            self.deps[name].append("prelude")
        for s in ast.body:
            if isinstance(s, A.UseDecl):
                dep_name, dep_path = self.resolve_use(s, path)
                if dep_path is None:
                    shown = s.file or ".".join(s.path)
                    self.r.error(f"cannot find module `{shown}`", s.span,
                                 help=f"looked next to this file and in the standard library ({STDLIB})")
                    continue
                if os.path.abspath(dep_path) == os.path.abspath(path):
                    self.r.error(f"this file imports itself: `use {'.'.join(s.path) or s.file}` found the file "
                                 f"being compiled", s.span,
                                 help="rename this file so it does not hide the module of the same name")
                    continue
                dep = self._load_one(dep_name, dep_path, False)
                if dep is None:
                    continue
                if dep not in mi.imports:
                    mi.imports.append(dep)
                self.deps[name].append(dep_name)
                alias = s.alias or (s.path[-1] if s.path else dep_name)
                mi.symbols[alias] = ModuleRef(dep)
        return mi


_STD_INDEX = None


def std_index():
    """Map of public names defined by standard-library modules -> module name."""
    global _STD_INDEX
    if _STD_INDEX is None:
        import re
        idx = {}
        pat = re.compile(r"^\s*(?:@\w+(?:\([^)]*\))?\s+)*(?:task|object|shape|choices|trait|fixed|alias)\s+([A-Za-z]\w*)",
                         re.M)
        for f in sorted(os.listdir(STDLIB)):
            if f.endswith(".soar") and f != "prelude.soar":
                with open(os.path.join(STDLIB, f), encoding="utf-8") as fh:
                    for name in pat.findall(fh.read()):
                        idx.setdefault(name, f[:-5])
        _STD_INDEX = idx
    return _STD_INDEX


def project_packages(path):
    from .project import find_root, search_paths
    root = find_root(os.path.dirname(os.path.abspath(path)))
    return search_paths(root) if root else {}


def frontend(path, reporter, text=None, debug=True, target_os=None):
    prog = Program(reporter)
    prog.packages = project_packages(path)
    order = prog.load(path, text)
    reporter.check()
    ch = Checker(reporter, target_os=target_os or host_os(), debug=debug)
    ch.std_index = std_index()
    ch.check_program(order)
    return prog, ch


def host_os():
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "linux"
    if sys.platform.startswith("win"):
        return "windows"
    return sys.platform


def compile_ir(path, reporter, text=None, debug=True, dwarf=False):
    prog, ch = frontend(path, reporter, text, debug)
    cg = CodeGen(ch, {"debug": debug, "source": os.path.basename(path), "dwarf": dwarf})
    ir = cg.generate()
    reporter.check()
    return ir, ch


def find_cc():
    for c in (os.environ.get("SOARER_CC"), "clang", "cc"):
        if c and shutil.which(c):
            return c
    raise CompileError("no C toolchain found: Soarer needs `clang` to assemble and link native code")


import threading
_rt_lock = threading.Lock()


def runtime_objects(cc, debug):
    with _rt_lock:
        return _runtime_objects(cc, debug)


def _runtime_objects(cc, debug):
    # each function in its own section, so the linker drops the parts a program never uses
    flags = ["-O2", "-fno-omit-frame-pointer", "-Wall", "-Wno-unused-function", "-ffunction-sections",
             "-fdata-sections"]
    if not debug:
        flags.append("-DNDEBUG")
    h = hashlib.sha256()
    for f in RUNTIME_SRCS + ["soar_rt.h"]:
        with open(os.path.join(RUNTIME, f), "rb") as fh:
            h.update(fh.read())
    h.update(" ".join(flags).encode())
    key = h.hexdigest()[:16]
    out = []
    for f in RUNTIME_SRCS:
        obj = os.path.join(cache_dir(), f"{os.path.splitext(f)[0]}-{key}.o")
        if not os.path.exists(obj):
            tmp = obj + f".{os.getpid()}.{threading.get_ident()}.tmp"
            cmd = [cc, "-c", os.path.join(RUNTIME, f), "-o", tmp] + flags
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode != 0:
                raise CompileError("failed to build the Soarer runtime:\n" + res.stderr)
            os.replace(tmp, obj)
        out.append(obj)
    return out


LIB_FLAGS = {
    "c": [], "m": ["-lm"], "pthread": ["-lpthread"],
    "SDL2": ["-L/opt/homebrew/lib", "-lSDL2"],
    "SDL3": ["-L/opt/homebrew/lib", "-lSDL3"],
    "OpenGL": ["-framework", "OpenGL"] if sys.platform == "darwin" else ["-lGL"],
}


def link_flags(libs):
    out = []
    for lib in sorted(libs):
        if lib in LIB_FLAGS:
            out += LIB_FLAGS[lib]
        elif lib.startswith("framework:"):
            out += ["-framework", lib.split(":", 1)[1]]
        elif lib.endswith((".a", ".o", ".dylib", ".so")):
            out.append(lib)
        else:
            out.append("-l" + lib)
    return out


# Undefined symbols allowed in a freestanding object, and what other runtime symbols mean.
FREESTANDING_OK = {"memcpy", "memmove", "memset", "memcmp", "bzero", "__bzero", "soar_on_panic"}
FREESTANDING_FEATURES = [
    ("soar_str", "text (`str`) values"), ("soar_sb_", "`show` or string interpolation"),
    ("soar_list", "lists"), ("soar_map", "maps"), ("soar_set", "sets"),
    ("soar_alloc", "objects, closures or other heap values"), ("soar_release", "heap values"),
    ("soar_retain", "heap values"), ("soar_err", "errors (`fail` / `attempt`)"),
    ("soar_set_error", "errors (`fail` / `attempt`)"), ("soar_spawn", "`spawn`"),
    ("soar_pool", "`parallel`"), ("soar_par", "`parallel`"), ("soar_chan", "channels"),
    ("soar_gen", "generators"), ("soar_future", "`wait`"), ("soar_sleep", "`wait` with seconds"),
    ("soar_read", "`ask` / reading input"), ("soar_clock", "`clock()`"), ("soar_random", "random numbers"),
    ("soar_raw_alloc", "`alloc` (manual heap allocation)"), ("soar_raw_free", "`free`"),
    ("soar_", "the Soarer runtime"),
]


def build_freestanding(path, output, reporter=None, target=None, emit_ir=None):
    """Compile to a relocatable object file that needs no C library or Soarer runtime.

    Only `@export` tasks are entry points; everything unreachable from them is removed.
    """
    reporter = reporter or Reporter()
    prog, ch = frontend(path, reporter, None, False)
    cg = CodeGen(ch, {"debug": False, "source": os.path.basename(path), "freestanding": True,
                      "triple": target})
    ir = cg.generate()
    reporter.check()
    if emit_ir:
        with open(emit_ir, "w") as fh:
            fh.write(ir)
    cc = find_cc()
    base = output + f".{os.getpid()}.{threading.get_ident()}"
    tflags = ["-target", target] if target else []
    try:
        with open(base + ".ll", "w") as fh:
            fh.write(ir)
        steps = [[cc, "-O2", "-c", "-x", "ir", base + ".ll", "-o", output, "-Wno-override-module"] + tflags]
        for cmd in steps:
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode != 0:
                raise CompileError("freestanding build failed:\n" + res.stderr.strip())
        nm = subprocess.run(["nm", "-u", output], capture_output=True, text=True).stdout.split()
        undefined = sorted({s.lstrip("_") if s.startswith("_") else s for s in nm})
        # compiler-rt / libgcc helpers (64-bit division on 32-bit targets, soft float) are
        # provided by every bare-metal toolchain
        helper = re.compile(r"^_?_(aeabi_|(u?(div|mod)|mul|ashl|ashr|lshr)[dt]i3|.*[sdt]f[0-9]?$|fix|float|extend|trunc)")
        bad = [u for u in undefined if u not in FREESTANDING_OK and not helper.match(u)]
        if bad:
            feats = []
            for u in bad:
                f = next((desc for pre, desc in FREESTANDING_FEATURES if u.startswith(pre)), f"`{u}`")
                if f not in feats:
                    feats.append(f)
            os.remove(output)
            raise CompileError(
                "error: this program cannot be compiled freestanding; it uses " + ", ".join(feats) +
                "\n  (needs: " + ", ".join(bad) + ")"
                "\n  help: freestanding code can use numbers, bool, char, shapes, fixed arrays `[N]T`, "
                "choices, pointers and `unsafe`, and `foreign` functions; mark entry points with `@export`")
    finally:
        for ext in (".ll",):
            try:
                os.remove(base + ext)
            except OSError:
                pass
    return output


def build(path, output, debug=True, emit_ir=None, reporter=None, opt=None, keep=False, text=None, extra=(),
          dwarf=False):
    reporter = reporter or Reporter()
    ir, ch = compile_ir(path, reporter, text, debug, dwarf)
    if emit_ir:
        with open(emit_ir, "w") as fh:
            fh.write(ir)
    cc = find_cc()
    objs = runtime_objects(cc, debug)
    ll = output + f".{os.getpid()}.{threading.get_ident()}.ll"
    with open(ll, "w") as fh:
        fh.write(ir)
    # a debugger build (-g) keeps every variable in memory, so it is compiled without optimisation
    level = opt or ("-O0" if debug and dwarf else "-O1" if debug else "-O2")
    cmd = [cc, level, "-x", "ir", ll, "-x", "none"] + objs + ["-o", output, "-lpthread",
                                                               "-Wno-override-module"]
    if debug:
        cmd += ["-rdynamic"]
    else:
        cmd += ["-Wl,-dead_strip"] if sys.platform == "darwin" else ["-Wl,--gc-sections"]
    cmd += link_flags(ch.foreign_libs) + list(extra)
    res = subprocess.run(cmd, capture_output=True, text=True)
    if not keep:
        try:
            os.remove(ll)
        except OSError:
            pass
    if res.returncode != 0:
        raise CompileError("native code generation failed (this is a compiler bug):\n" + res.stderr[-6000:])
    return output
