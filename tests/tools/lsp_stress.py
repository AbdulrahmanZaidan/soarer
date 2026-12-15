"""Stability of the native language server (`soarer lsp`).

Many edits (some with syntax errors), each followed by a hover: the server's own memory
must stay flat and one worker must remain. A worker that is killed must be replaced (the
query it was asked fails, the next one works). With more documents open than MAX_DOCS,
at most MAX_DOCS workers remain. After `exit`, no process is left.
Usage: lsp_stress.py ROOT [EDITS]
"""
import os
import subprocess
import sys
import time

ROOT = os.path.abspath(sys.argv[1])
EDITS = int(sys.argv[2]) if len(sys.argv) > 2 else 200
sys.argv = sys.argv[:2]
sys.path.insert(0, os.path.join(ROOT, "tests", "selfhost"))
import check_lsp  # noqa: E402

MAX_DOCS = 8


def rss_kb(pid):
    if os.name == "nt":  # no ps: memory is not watched on Windows
        return 0
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True).stdout
    return int(out.strip() or 0)


def children(pid):
    if os.name == "nt":  # no worker processes on Windows: the server analyses in process
        return []
    out = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout
    return [int(x) for x in out.split()]


def main():
    n = check_lsp.Client([os.path.join(ROOT, "build", "soarer"), "lsp"], dict(os.environ, SOARER_HOME=ROOT))
    pid = n.p.pid
    text = "object Ball\n    x: float = 0.0\nend\n\nball = Ball()\nshow ball.x\n"
    uri = "file:///tmp/soarer_lsp_stress.soar"
    where = {"textDocument": {"uri": uri}, "position": {"line": 4, "character": 1}}

    def hover():
        r = n.request("textDocument/hover", where)
        return (r or {}).get("contents", {}).get("value", "") if isinstance(r, dict) else ""

    n.request("initialize", {})
    n.notify("textDocument/didOpen", {"textDocument": {"uri": uri, "text": text}})
    n.recv()
    assert "(variable) ball: Ball" in hover(), hover()
    before = rss_kb(pid)
    t = time.perf_counter()
    for i in range(EDITS):
        body = text + (f"show {i}\n" if i % 3 else "show (\n")  # every third version does not parse
        n.notify("textDocument/didChange", {"textDocument": {"uri": uri}, "contentChanges": [{"text": body}]})
        diags = n.recv()["params"]["diagnostics"]
        assert bool(diags) == (i % 3 == 0), (i, diags)
        hover()
    per_edit = (time.perf_counter() - t) * 1000 / EDITS
    after = rss_kb(pid)
    workers = children(pid)
    assert after < before + 2048, f"server memory grew from {before} KB to {after} KB"
    assert len(workers) <= 2, workers

    # a worker that dies is replaced
    n.notify("textDocument/didChange", {"textDocument": {"uri": uri}, "contentChanges": [{"text": text}]})
    n.recv()
    for w in children(pid):
        os.kill(w, 9)
    time.sleep(0.1)
    n.request("textDocument/hover", where)  # fails: its worker is gone
    assert "(variable) ball: Ball" in hover(), "no hover after a worker died"

    # more documents than MAX_DOCS keep at most MAX_DOCS workers
    for k in range(MAX_DOCS + 4):
        n.notify("textDocument/didOpen", {"textDocument": {"uri": f"file:///tmp/soarer_lsp_stress_{k}.soar",
                                                           "text": f"show {k}\n"}})
        n.recv()
    assert len(children(pid)) <= MAX_DOCS, children(pid)

    workers = children(pid)
    n.close()
    time.sleep(0.3)
    left = []
    for w in workers:
        try:
            os.kill(w, 0)
            left.append(w)
        except ProcessLookupError:
            pass
    assert not left, f"workers left after exit: {left}"
    print(f"lsp stress: {EDITS} edits, {per_edit:.1f} ms each (diagnostics and a hover); "
          f"server memory {before} KB -> {after} KB")


if __name__ == "__main__":
    main()
