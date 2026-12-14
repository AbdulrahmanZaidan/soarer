"""Soarer language server (Language Server Protocol over stdio).

Features: diagnostics on open/change/save, hover (types and declarations),
go to definition, completion (keywords, names in the file, standard library,
members after `.`), document formatting and document symbols.
Run with `soarer-lsp` or `python3 -m soarer.lsp`.
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import traceback
import urllib.parse
from urllib.request import url2pathname

from . import syntax as A
from .diagnostics import CompileError, Reporter, SourceFile
from .lexer import KEYWORDS
from .typesys import NominalT, resolve, zonk


def uri_to_path(uri):
    p = urllib.parse.urlparse(uri)
    return url2pathname(urllib.parse.unquote(p.path))


def path_to_uri(path):
    return "file://" + urllib.parse.quote(os.path.abspath(path))


class Analysis:
    """Result of checking one document."""

    def __init__(self, path, text):
        from .driver import Program, project_packages, std_index, host_os
        from .checker import Checker
        self.path, self.text = path, text
        self.src = SourceFile(path, text)
        self.diags = []
        self.checker = None
        self.module = None
        r = Reporter(stream=io.StringIO())
        r.max_errors = 200
        try:
            prog = Program(r)
            try:
                prog.packages = project_packages(path)
            except CompileError:
                pass
            order = prog.load(path, text)
            self.module = prog.modules.get("main")
            if not r.error_count:
                ch = Checker(r, target_os=host_os())
                ch.std_index = std_index()
                self.checker = ch
                ch.check_program(order)
        except CompileError:
            pass
        except Exception:
            traceback.print_exc(file=sys.stderr)
        self.diags = r.diags

    def roots(self):
        """AST roots that carry type annotations for this file: the document's own statements,
        then the checked copies of its tasks' bodies (which win over the unchecked originals
        in the same place)."""
        out = []
        if self.module is not None:
            out.extend(self.module.ast.body)
        if self.checker is not None:
            for fi in self.checker.all_fns:
                if fi.body is None:
                    continue
                mod = fi.module
                if getattr(mod, "path", None) and os.path.abspath(mod.path) == os.path.abspath(self.path):
                    out.extend(fi.body)
                elif fi.decl is not None and fi.decl.name_span is not None and \
                        os.path.abspath(fi.decl.name_span.file.path) == os.path.abspath(self.path):
                    out.extend(fi.body)
        return out


def walk(node, fn):
    if isinstance(node, list):
        for x in node:
            walk(x, fn)
        return
    if not hasattr(node, "__dataclass_fields__"):
        return
    fn(node)
    for name in node.__dataclass_fields__:
        if name in ("span", "owner", "module"):  # owner: a method's type, which lists the method
            continue
        v = getattr(node, name, None)
        if isinstance(v, (list, tuple)):
            for x in v:
                if isinstance(x, tuple):
                    for y in x:
                        walk(y, fn)
                else:
                    walk(x, fn)
        elif hasattr(v, "__dataclass_fields__"):
            walk(v, fn)


def names_in(text):
    """The names in a text as the lexer reads them: a letter or `_`, then letters, digits, `_`."""
    out, i, n = [], 0, len(text)
    while i < n:
        if text[i].isalpha() or text[i] == "_":
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            out.append(text[i:j])
            i = j
        else:
            i += 1
    return out


class Server:
    def __init__(self, inp, out):
        self.inp, self.out = inp, out
        self.docs: dict[str, str] = {}
        self.analysis: dict[str, Analysis] = {}
        self.good: dict[str, Analysis] = {}
        self.running = True

    # ---------------------------------------------------------------- transport
    def read(self):
        headers = {}
        while True:
            line = self.inp.readline()
            if not line:
                return None
            line = line.decode("ascii").strip()
            if not line:
                break
            k, v = line.split(":", 1)
            headers[k.lower()] = v.strip()
        n = int(headers.get("content-length", 0))
        return json.loads(self.inp.read(n).decode("utf-8"))

    def send(self, msg):
        data = json.dumps(msg).encode("utf-8")
        self.out.write(f"Content-Length: {len(data)}\r\n\r\n".encode("ascii") + data)
        self.out.flush()

    def reply(self, id_, result=None, error=None):
        m = {"jsonrpc": "2.0", "id": id_}
        if error:
            m["error"] = error
        else:
            m["result"] = result
        self.send(m)

    def notify(self, method, params):
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    # ---------------------------------------------------------------- helpers
    def analyze(self, uri):
        text = self.docs.get(uri)
        if text is None:
            return None
        a = Analysis(uri_to_path(uri), text)
        self.analysis[uri] = a
        if a.checker is not None:
            self.good[uri] = a  # last version that type-checked: used for completion while typing
        diags = []
        for d in a.diags:
            if d.span is None or os.path.abspath(d.span.file.path) != os.path.abspath(a.path):
                if d.level == "error" and d.span is not None:
                    diags.append(self.lsp_diag(d, a, at_top=True))
                continue
            diags.append(self.lsp_diag(d, a))
        self.notify("textDocument/publishDiagnostics", {"uri": uri, "diagnostics": diags})
        return a

    def rng(self, span, src):
        """A protocol range: lines from 0, characters in UTF-16 code units."""
        def pos(off):
            line, col = src.line_col(off)
            start = src.line_starts[line - 1]
            return {"line": line - 1, "character": len(src.text[start:start + col - 1].encode("utf-16-le")) // 2}
        return {"start": pos(span.start), "end": pos(max(span.start, span.end))}

    def lsp_diag(self, d, a, at_top=False):
        msg = d.message + (f"\nhelp: {d.help}" if d.help else "")
        if at_top:
            msg = f"in {os.path.basename(d.span.file.path)}:{d.span.line}: {msg}"
            r = {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 1}}
        else:
            r = self.rng(d.span, d.span.file)
        return {"range": r, "severity": 1 if d.level == "error" else 2, "source": "soarer", "message": msg}

    def offset(self, a, pos):
        if pos["line"] >= len(a.src.line_starts):
            return 0
        start = a.src.line_starts[pos["line"]]
        k, units = start, 0
        while k < len(a.src.text) and a.src.text[k] != "\n" and units < pos["character"]:
            units += 2 if ord(a.src.text[k]) > 0xFFFF else 1
            k += 1
        return k

    def node_at(self, a, off):
        best = [None]
        parents = {}

        def visit(n):
            for name in getattr(n, "__dataclass_fields__", {}):
                v = getattr(n, name, None)
                if hasattr(v, "__dataclass_fields__"):
                    parents[id(v)] = n
            sp = getattr(n, "span", None)
            if sp is None or os.path.abspath(sp.file.path) != os.path.abspath(a.path):
                return
            if sp.start <= off <= sp.end:
                b = best[0]
                if b is None or (sp.end - sp.start) <= (b.span.end - b.span.start):
                    best[0] = n
        walk(a.roots(), visit)
        n = best[0]
        # a callee name carries no type of its own: use the call
        if isinstance(n, A.Name) and getattr(n, "ref", None) is None and getattr(n, "ty", None) is None:
            par = parents.get(id(n))
            if isinstance(par, A.Call):
                return par
        return n

    def describe(self, n):
        ty = getattr(n, "ty", None)
        t = zonk(ty) if ty is not None else None
        if isinstance(n, A.Name):
            r = getattr(n, "ref", None)
            if r and r[0] == "fn":
                fi = r[1]
                ps = ", ".join(f"{p.name}: {p.ty}" for p in fi.params)
                return f"task {fi.name}({ps}) -> {fi.ret}"
            if r and r[0] == "var":
                v = r[1]
                kind = "fixed" if v.is_fixed else ("parameter" if v.kind == "param" else "variable")
                return f"({kind}) {n.name}: {zonk(v.ty)}"
        if isinstance(n, A.Call) and getattr(n, "fn", None) is not None:
            fi = n.fn
            ps = ", ".join(f"{p.name}: {p.ty}" for p in fi.params)
            return f"task {fi.name}({ps}) -> {fi.ret}"
        if t is not None:
            return f"{type(n).__name__.lower()}: {t}"
        return None

    def decl_span(self, n):
        if isinstance(n, A.Name):
            r = getattr(n, "ref", None)
            if r and r[0] == "var":
                return r[1].root().span
            if r and r[0] == "fn" and r[1].decl is not None:
                return r[1].decl.name_span
        if isinstance(n, A.Call) and getattr(n, "fn", None) is not None and n.fn.decl is not None:
            return n.fn.decl.name_span
        if isinstance(n, A.Member):
            ot = getattr(n, "owner_type", None)
            if isinstance(ot, NominalT):
                for f in ot.info.decl.fields:
                    if f.name == n.name:
                        return f.span
        return None

    # ---------------------------------------------------------------- handlers
    def handle(self, m):
        method = m.get("method")
        id_ = m.get("id")
        p = m.get("params") or {}
        if method == "initialize":
            self.reply(id_, {"capabilities": {
                "textDocumentSync": {"openClose": True, "change": 1, "save": True},
                "hoverProvider": True, "definitionProvider": True,
                "completionProvider": {"triggerCharacters": ["."]},
                "documentFormattingProvider": True, "documentSymbolProvider": True},
                "serverInfo": {"name": "soarer-lsp", "version": "0.1.0"}})
        elif method == "shutdown":
            self.reply(id_, None)
        elif method == "exit":
            self.running = False
        elif method == "textDocument/didOpen":
            d = p["textDocument"]
            self.docs[d["uri"]] = d["text"]
            self.analyze(d["uri"])
        elif method == "textDocument/didChange":
            self.docs[p["textDocument"]["uri"]] = p["contentChanges"][-1]["text"]
            self.analyze(p["textDocument"]["uri"])
        elif method == "textDocument/didSave":
            self.analyze(p["textDocument"]["uri"])
        elif method == "textDocument/didClose":
            self.docs.pop(p["textDocument"]["uri"], None)
            self.analysis.pop(p["textDocument"]["uri"], None)
        elif method == "textDocument/hover":
            a = self.analysis.get(p["textDocument"]["uri"]) or self.analyze(p["textDocument"]["uri"])
            res = None
            if a:
                n = self.node_at(a, self.offset(a, p["position"]))
                text = self.describe(n) if n is not None else None
                if text:
                    res = {"contents": {"kind": "markdown", "value": f"```soarer\n{text}\n```"},
                           "range": self.rng(n.span, a.src)}
            self.reply(id_, res)
        elif method == "textDocument/definition":
            a = self.analysis.get(p["textDocument"]["uri"]) or self.analyze(p["textDocument"]["uri"])
            res = None
            if a:
                n = self.node_at(a, self.offset(a, p["position"]))
                sp = self.decl_span(n) if n is not None else None
                if sp is not None:
                    res = {"uri": path_to_uri(sp.file.path), "range": self.rng(sp, sp.file)}
            self.reply(id_, res)
        elif method == "textDocument/completion":
            self.reply(id_, self.complete(p))
        elif method == "textDocument/formatting":
            from .fmt import format_source
            uri = p["textDocument"]["uri"]
            text = self.docs.get(uri, "")
            new = format_source(text)
            if new is None or new == text:
                self.reply(id_, [])
            else:
                lines = text.count("\n") + 1
                self.reply(id_, [{"range": {"start": {"line": 0, "character": 0},
                                            "end": {"line": lines, "character": 0}}, "newText": new}])
        elif method == "textDocument/documentSymbol":
            a = self.analysis.get(p["textDocument"]["uri"]) or self.analyze(p["textDocument"]["uri"])
            syms = []
            if a and a.module:
                for s in a.module.ast.body:
                    kind = {A.FuncDecl: 12, A.TypeDecl: 5, A.EnumDecl: 10}.get(type(s))
                    if kind and getattr(s, "name", None):
                        r = self.rng(s.span, a.src)
                        syms.append({"name": s.name, "kind": kind, "range": r, "selectionRange": r})
            self.reply(id_, syms)
        elif id_ is not None:
            self.reply(id_, None)

    def complete(self, p):
        uri = p["textDocument"]["uri"]
        text = self.docs.get(uri, "")
        pos = p["position"]
        line = text.split("\n")[pos["line"]] if pos["line"] < text.count("\n") + 1 else ""
        before = line[:pos["character"]]
        items = []
        mm = re.search(r"([A-Za-z_]\w*)\.(\w*)$", before)
        a = self.good.get(uri)
        if mm and a and a.checker:
            # members of the variable's type
            name = mm.group(1)
            ty = None

            def visit(n):
                nonlocal ty
                if isinstance(n, A.Name) and n.name == name and getattr(n, "ty", None) is not None:
                    ty = zonk(n.ty)
            walk(a.roots(), visit)
            r = resolve(ty) if ty is not None else None
            if isinstance(r, NominalT):
                for f in r.fields or []:
                    if not f[0].startswith("_"):
                        items.append({"label": f[0], "kind": 5, "detail": str(f[1])})
                for mname in a.checker.all_method_names(r):
                    if not mname.startswith("_") and not mname.startswith("op"):
                        items.append({"label": mname, "kind": 2})
            else:
                from .checker import BUILTIN_METHOD_NAMES
                for mname in BUILTIN_METHOD_NAMES.get(type(r).__name__, []):
                    items.append({"label": mname, "kind": 2})
            return items
        seen = set()
        for k in sorted(KEYWORDS):
            items.append({"label": k, "kind": 14})
            seen.add(k)
        for w in names_in(text):
            if w not in seen:
                seen.add(w)
                items.append({"label": w, "kind": 6})
        from .driver import std_index
        for name, mod in std_index().items():
            if name not in seen:
                items.append({"label": name, "kind": 3, "detail": f"from `use {mod}`"})
        return items

    def serve(self):
        while self.running:
            m = self.read()
            if m is None:
                break
            try:
                self.handle(m)
            except Exception as ex:
                traceback.print_exc(file=sys.stderr)
                if m.get("id") is not None:
                    self.reply(m["id"], error={"code": -32603, "message": str(ex)})


def main():
    sys.setrecursionlimit(20000)  # deep syntax trees (the walks are recursive)
    import threading
    threading.stack_size(256 * 1024 * 1024)
    t = threading.Thread(target=lambda: Server(sys.stdin.buffer, sys.stdout.buffer).serve())
    t.start()
    t.join()


if __name__ == "__main__":
    main()
