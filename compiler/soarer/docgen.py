"""`soarer docs`: HTML API documentation from `--` doc comments.

A doc comment is the block of `--` lines directly above a declaration.
"""
from __future__ import annotations

import html
import io
import os
import re

from . import syntax as A
from .diagnostics import Reporter, SourceFile
from .parser import parse_source

CSS = """
:root{--bg:#fff;--fg:#1d2330;--mut:#5b6478;--acc:#7a3cff;--code:#f3f1fb;--line:#e4e2ee}
@media (prefers-color-scheme:dark){:root{--bg:#14151c;--fg:#e6e6ef;--mut:#9aa0b4;--acc:#b28cff;--code:#1f2030;--line:#2a2b3a}}
body{font:16px/1.55 system-ui,sans-serif;background:var(--bg);color:var(--fg);margin:0;display:flex}
nav{width:240px;padding:20px;border-right:1px solid var(--line);height:100vh;overflow:auto;position:sticky;top:0}
main{padding:24px 40px;max-width:900px}
a{color:var(--acc);text-decoration:none} code,pre{font-family:ui-monospace,Menlo,monospace;background:var(--code)}
pre{padding:10px 14px;border-radius:8px;overflow:auto} .item{border-top:1px solid var(--line);padding:10px 0}
.kind{color:var(--mut);font-size:13px;text-transform:uppercase;letter-spacing:.05em}
input{width:100%;padding:6px 8px;border-radius:6px;border:1px solid var(--line);background:var(--bg);color:var(--fg)}
"""


def _doc_above(lines, line_no):
    out = []
    i = line_no - 2
    while i >= 0 and lines[i].strip().startswith("@"):
        i -= 1
    while i >= 0 and lines[i].strip().startswith("--"):
        out.append(lines[i].strip()[2:].strip())
        i -= 1
    return "\n".join(reversed(out))


def _items(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    lines = text.split("\n")
    r = Reporter(stream=io.StringIO())
    mod = parse_source(SourceFile(path, text), r, "doc")
    items = []
    for s in mod.body:
        if isinstance(s, A.ForeignBlock):
            decls = s.funcs
        else:
            decls = [s]
        for d in decls:
            name = getattr(d, "name", None)
            if not name or (isinstance(name, str) and name.startswith("_")):
                continue
            ln = d.span.line
            kind = {A.FuncDecl: "task", A.EnumDecl: "choices", A.AliasDecl: "alias"}.get(type(d))
            if isinstance(d, A.TypeDecl):
                kind = d.kind
            if kind is None:
                continue
            sig = lines[ln - 1].strip()
            sig = re.sub(r"^@cname\([^)]*\)\s*", "", sig)
            members = []
            if isinstance(d, A.TypeDecl):
                for f in d.fields:
                    if not f.name.startswith("_"):
                        members.append(("field", lines[f.span.line - 1].strip(), _doc_above(lines, f.span.line)))
                for m in d.methods:
                    if not m.name.startswith("_"):
                        members.append(("task", lines[m.span.line - 1].strip(), _doc_above(lines, m.span.line)))
            items.append((kind, name, sig, _doc_above(lines, ln), members))
    head = []
    for l in lines:
        if l.startswith("--"):
            head.append(l[2:].strip())
        else:
            break
    return "\n".join(head), items


def generate(files, outdir):
    os.makedirs(outdir, exist_ok=True)
    mods = []
    for f in files:
        name = os.path.splitext(os.path.basename(f))[0]
        mods.append((name, *_items(f)))
    nav = "<nav><h3>Modules</h3><input id=q placeholder='Search...' oninput='filter()'>" + \
        "".join(f"<p><a href='{m}.html'>{m}</a></p>" for m, _, _ in mods) + "</nav>"
    js = ("<script>function filter(){var q=document.getElementById('q').value.toLowerCase();"
          "document.querySelectorAll('.item').forEach(function(e){e.style.display="
          "e.textContent.toLowerCase().indexOf(q)>=0?'':'none'})}</script>")
    for m, head, items in mods:
        body = [f"<h1>{m}</h1><p>{html.escape(head)}</p>"]
        for kind, name, sig, doc, members in items:
            body.append(f"<div class=item id='{name}'><div class=kind>{kind}</div><pre>{html.escape(sig)}</pre>"
                        f"<p>{html.escape(doc)}</p>")
            for mk, msig, mdoc in members:
                body.append(f"<div style='margin-left:20px'><pre>{html.escape(msig)}</pre><p>{html.escape(mdoc)}</p></div>")
            body.append("</div>")
        page = (f"<!DOCTYPE html><html><head><meta charset=utf-8><title>{m} - Soarer API</title><style>{CSS}</style>"
                f"</head><body>{nav}<main>{''.join(body)}</main>{js}</body></html>")
        with open(os.path.join(outdir, m + ".html"), "w") as fh:
            fh.write(page)
    index = (f"<!DOCTYPE html><html><head><meta charset=utf-8><title>Soarer API</title><style>{CSS}</style></head>"
             f"<body>{nav}<main><h1>Soarer standard library</h1>" +
             "".join(f"<p><a href='{m}.html'>{m}</a> - {html.escape(h.splitlines()[0] if h else '')}</p>"
                     for m, h, _ in mods) + f"</main>{js}</body></html>")
    with open(os.path.join(outdir, "index.html"), "w") as fh:
        fh.write(index)
    return outdir
