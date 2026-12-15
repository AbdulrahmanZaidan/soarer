"""Build the Soarer documentation website from docs/*.md (no third-party packages).

Output: website/dist/ (index.html, one page per doc, search index, CSS, JS).
Usage:  python3 website/build.py && open website/dist/index.html
"""
import html
import json
import os
import re
import shutil

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(HERE, "dist")

PAGES = [  # (source, slug, title)
    ("README.md", "index", "Soarer"),
    ("docs/getting-started.md", "getting-started", "Getting started"),
    ("docs/reference.md", "reference", "Language reference"),
    ("docs/keywords.md", "keywords", "Keywords"),
    ("docs/memory.md", "memory", "Memory and safety"),
    ("docs/concurrency.md", "concurrency", "Concurrency"),
    ("docs/gamedev.md", "gamedev", "Game development"),
    ("docs/stdlib.md", "stdlib", "Standard library"),
    ("docs/tooling.md", "tooling", "Toolchain and packages"),
    ("docs/grammar.md", "grammar", "Grammar"),
    ("docs/design.md", "design", "Design decisions"),
    ("STATUS.md", "status", "Where Soarer stands"),
    ("docs/checklist.md", "checklist", "Implementation checklist"),
    ("docs/performance.md", "performance", "Performance log"),
    ("benchmarks/RESULTS.md", "benchmarks", "Benchmarks"),
    ("benchmarks/RESULTS-x86_64.md", "benchmarks-x86-64", "Benchmarks on x86-64"),
]
LINKS = {os.path.normpath(src): slug for src, slug, _ in PAGES}

KEYWORDS = set("""address alias alloc and as ask attempt by choices default defer each empty end fail
false fixed foreign free from give in into is loop match me not object or otherwise parallel recover
ref shape show sizeof skip spawn stop task times to trait true unsafe until use value wait when while
yield""".split())
TYPES = set("int float bool str char i8 i16 i32 i64 u8 u16 u32 u64 f32 f64 rawptr cstr".split())


def highlight(code):
    out = []
    pat = re.compile(r'(--[^\n]*)|("(?:\\.|[^"\\])*")|(\b\d[\d_]*(?:\.\d+)?\b)|(\b[A-Za-z_]\w*\b)|(.)', re.S)
    for m in pat.finditer(code):
        c, s, n, w, o = m.groups()
        if c:
            out.append(f'<span class="c">{html.escape(c)}</span>')
        elif s:
            out.append(f'<span class="s">{html.escape(s)}</span>')
        elif n:
            out.append(f'<span class="n">{n}</span>')
        elif w:
            cls = "k" if w in KEYWORDS else "t" if w in TYPES or w[0].isupper() else None
            out.append(f'<span class="{cls}">{w}</span>' if cls else w)
        else:
            out.append(html.escape(o))
    return "".join(out)


def inline(text, src_dir):
    parts = re.split(r"(`[^`]+`)", text)
    res = []
    for p in parts:
        if p.startswith("`") and p.endswith("`") and len(p) > 1:
            res.append(f"<code>{html.escape(p[1:-1])}</code>")
            continue
        p = html.escape(p, quote=False)
        p = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", p)
        p = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?!\w)", r"<em>\1</em>", p)

        def link(m):
            label, target = m.group(1), m.group(2)
            if not re.match(r"[a-z]+:", target):
                path, _, frag = target.partition("#")
                norm = os.path.normpath(os.path.join(src_dir, path)) if path else None
                if norm in LINKS:
                    target = LINKS[norm] + ".html" + ("#" + frag if frag else "")
                elif path:
                    return f"<code>{label}</code>"
            return f'<a href="{target}">{label}</a>'
        p = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", link, p)
        res.append(p)
    return "".join(res)


def slugify(t):
    return re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")


def md_to_html(md, src_dir):
    lines = md.split("\n")
    out, toc, i = [], [], 0
    para = []

    def flush():
        if para:
            out.append("<p>" + inline(" ".join(para), src_dir) + "</p>")
            para.clear()
    while i < len(lines):
        line = lines[i]
        if line.startswith("```"):
            flush()
            lang = line[3:].strip()
            j = i + 1
            buf = []
            while j < len(lines) and not lines[j].startswith("```"):
                buf.append(lines[j])
                j += 1
            code = "\n".join(buf)
            body = highlight(code) if lang == "soarer" else html.escape(code)
            out.append(f'<pre class="lang-{lang or "text"}"><button class="copy">copy</button><code>{body}</code></pre>')
            i = j + 1
            continue
        m = re.match(r"(#{1,4}) (.*)", line)
        if m:
            flush()
            lvl, text = len(m.group(1)), m.group(2)
            sid = slugify(text)
            if lvl in (2, 3):
                toc.append((lvl, text, sid))
            out.append(f'<h{lvl} id="{sid}">{inline(text, src_dir)}</h{lvl}>')
            i += 1
            continue
        if line.startswith("|") and i + 1 < len(lines) and re.match(r"\|[\s:|-]+\|?$", lines[i + 1]):
            flush()
            head = [c.strip() for c in line.strip().strip("|").split("|")]
            aligns = ["right" if c.strip().endswith(":") else "left" for c in lines[i + 1].strip().strip("|").split("|")]
            rows = []
            j = i + 2
            while j < len(lines) and lines[j].startswith("|"):
                cells = re.split(r"(?<!\\)\|", lines[j].strip().strip("|"))
                rows.append([c.strip().replace("\\|", "|") for c in cells])
                j += 1
            t = ["<table><thead><tr>"] + [f"<th>{inline(h, src_dir)}</th>" for h in head] + ["</tr></thead><tbody>"]
            for r in rows:
                t.append("<tr>" + "".join(f'<td style="text-align:{aligns[k] if k < len(aligns) else "left"}">'
                                          f"{inline(c, src_dir)}</td>" for k, c in enumerate(r)) + "</tr>")
            t.append("</tbody></table>")
            out.append("".join(t))
            i = j
            continue
        if re.match(r"\s*([-*]|\d+\.) ", line):
            flush()
            ordered = bool(re.match(r"\s*\d+\.", line))
            items = []
            while i < len(lines) and (re.match(r"\s*([-*]|\d+\.) ", lines[i]) or
                                      (lines[i].startswith("  ") and lines[i].strip() and items)):
                if re.match(r"\s*([-*]|\d+\.) ", lines[i]):
                    items.append(re.sub(r"^\s*([-*]|\d+\.) ", "", lines[i]))
                else:
                    items[-1] += " " + lines[i].strip()
                i += 1
            tag = "ol" if ordered else "ul"
            out.append(f"<{tag}>" + "".join(f"<li>{inline(it, src_dir)}</li>" for it in items) + f"</{tag}>")
            continue
        if line.startswith(">"):
            flush()
            buf = []
            while i < len(lines) and lines[i].startswith(">"):
                buf.append(lines[i].lstrip("> "))
                i += 1
            out.append("<blockquote>" + inline(" ".join(buf), src_dir) + "</blockquote>")
            continue
        if not line.strip():
            flush()
        else:
            para.append(line.strip())
        i += 1
    flush()
    return "\n".join(out), toc


def plain(md):
    md = re.sub(r"```.*?```", " ", md, flags=re.S)
    return re.sub(r"[`*#|>\[\]()]", " ", md)


def build():
    if os.path.exists(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT)
    shutil.copy(os.path.join(HERE, "style.css"), OUT)
    shutil.copy(os.path.join(HERE, "site.js"), OUT)
    shutil.copy(os.path.join(HERE, "favicon.png"), OUT)
    for name in ("logo.png", "logo-dark.png", "mark.png"):
        shutil.copy(os.path.join(ROOT, "assets", name), OUT)
    nav = "".join(f'<a href="{slug}.html" data-slug="{slug}">{html.escape(title)}</a>' for _, slug, title in PAGES)
    index = []
    for src, slug, title in PAGES:
        path = os.path.join(ROOT, src)
        if not os.path.exists(path):
            continue
        md = open(path, encoding="utf-8").read()
        hero = ""
        if slug == "index":
            # the README opens with an HTML logo block for GitHub; the site draws its own
            md = re.sub(r"\A(?:\s*<[^\n]*\n)+", "", md).lstrip("\n")
            hero = ('<div class="hero"><img class="logo-light" src="logo.png" alt="Soarer">'
                    '<img class="logo-dark" src="logo-dark.png" alt="Soarer">'
                    '<p class="tagline">Simple by design. Fast by nature.</p></div>')
        body, toc = md_to_html(md, os.path.dirname(src))
        body = hero + body
        toc_html = "".join(f'<a class="l{l}" href="#{sid}">{html.escape(t)}</a>' for l, t, sid in toc)
        for lvl, t, sid in toc:
            index.append({"page": slug, "title": title, "section": t, "id": sid})
        index.append({"page": slug, "title": title, "section": "", "id": "", "text": plain(md)[:4000]})
        page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)} - Soarer</title><link rel="icon" type="image/png" href="favicon.png"><link rel="stylesheet" href="style.css">
<script>document.documentElement.dataset.theme = localStorage.getItem("theme") || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")</script>
</head><body data-page="{slug}">
<header><a class="brand" href="index.html"><img src="mark.png" alt="">Soarer</a><input id="search" type="search" placeholder="Search docs  ( / )" autocomplete="off">
<span class="slogan">Simple by design. Fast by nature.</span><div id="results"></div><button id="theme" title="Toggle dark mode">◐</button></header>
<div class="layout"><nav class="side">{nav}</nav><main>{body}</main><aside class="toc">{toc_html}</aside></div>
<script src="search-index.js"></script><script src="site.js"></script></body></html>"""
        with open(os.path.join(OUT, slug + ".html"), "w", encoding="utf-8") as fh:
            fh.write(page)
    with open(os.path.join(OUT, "search-index.js"), "w", encoding="utf-8") as fh:
        fh.write("window.SEARCH_INDEX = " + json.dumps(index) + ";\n")
    return OUT


if __name__ == "__main__":
    print("built", build())
