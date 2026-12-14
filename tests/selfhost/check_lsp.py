"""Compares the native language server (`soarer lsp`) with the Python one (compiler/soarer/lsp.py).

For each program it opens the file in both servers and compares the diagnostics, document
symbols, formatting, completion, and hover and go-to-definition at the start of every
word. Usage: check_lsp.py ROOT [--limit N] [--show N] [--points N] [--all]
"""
import json
import os
import re
import subprocess
import sys
import time

ROOT = os.path.abspath(sys.argv[1])
LIMIT = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else 0
SHOW = int(sys.argv[sys.argv.index("--show") + 1]) if "--show" in sys.argv else 5
POINTS = int(sys.argv[sys.argv.index("--points") + 1]) if "--points" in sys.argv else 30
# the Python server takes seconds on the compiler's large files: they are left out unless --all
ALL = "--all" in sys.argv


class Client:
    def __init__(self, args, env):
        self.p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
        self.next_id = 0

    def send(self, m):
        d = json.dumps(m).encode()
        self.p.stdin.write(b"Content-Length: %d\r\n\r\n" % len(d) + d)
        self.p.stdin.flush()

    def recv(self):
        h = {}
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise EOFError("the server stopped")
            line = line.decode().strip()
            if not line:
                break
            k, v = line.split(":", 1)
            h[k.lower()] = v.strip()
        return json.loads(self.p.stdout.read(int(h["content-length"])))

    def request(self, method, params):
        self.next_id += 1
        self.send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        m = self.recv()
        assert m.get("id") == self.next_id, m
        return m.get("result", {"error": m.get("error")})

    def notify(self, method, params):
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def close(self):
        self.request("shutdown", None)
        self.notify("exit", None)
        self.p.wait(timeout=10)


def files():
    out = []
    for d in ("tests/run", "tests/fail", "examples") + (("selfhost",) if ALL else ()):
        base = os.path.join(ROOT, d)
        if not os.path.isdir(base):
            continue
        for dp, _, fs in os.walk(base):
            for f in sorted(fs):
                if f.endswith(".soar") and (ALL or os.path.getsize(os.path.join(dp, f)) < 20000):
                    out.append(os.path.join(dp, f))
    out.sort()
    return out[:LIMIT] if LIMIT else out


def word_positions(text):
    """(line, character) at the start of each word and after each `.`, as UTF-16 units."""
    pos = []
    for i, line in enumerate(text.split("\n")):
        for m in re.finditer(r"[A-Za-z_]\w*", line):
            col = len(line[:m.start()].encode("utf-16-le")) // 2
            pos.append((i, col))
        for m in re.finditer(r"\.", line):
            col = len(line[:m.end()].encode("utf-16-le")) // 2
            pos.append((i, col))
    return pos


def main():
    env = dict(os.environ, SOARER_HOME=ROOT)
    py_env = dict(env, PYTHONPATH=os.path.join(ROOT, "compiler"))
    native = Client([os.path.join(ROOT, "build", "soarer"), "lsp"], env)
    python = Client([sys.executable, "-m", "soarer.lsp"], py_env)
    for c in (native, python):
        c.request("initialize", {})
    diffs = {}
    counts = {}
    times = {"native": 0.0, "python": 0.0}

    def compare(kind, path, where, a, b):
        counts[kind] = counts.get(kind, 0) + 1
        if a != b:
            diffs.setdefault(kind, []).append((path, where, a, b))

    def both(method, params):
        t = time.perf_counter()
        a = native.request(method, params)
        times["native"] += time.perf_counter() - t
        t = time.perf_counter()
        b = python.request(method, params)
        times["python"] += time.perf_counter() - t
        return a, b

    fs = files()
    for path in fs:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        uri = "file://" + path
        got = []
        for c, name in ((native, "native"), (python, "python")):
            t = time.perf_counter()
            c.notify("textDocument/didOpen", {"textDocument": {"uri": uri, "text": text}})
            got.append(c.recv()["params"]["diagnostics"])
            times[name] += time.perf_counter() - t
        rel = os.path.relpath(path, ROOT)
        compare("diagnostics", rel, "", got[0], got[1])
        doc = {"textDocument": {"uri": uri}}
        compare("symbols", rel, "", *both("textDocument/documentSymbol", doc))
        compare("formatting", rel, "", *both("textDocument/formatting", doc))
        positions = word_positions(text)
        step = max(1, len(positions) // POINTS)
        for (line, ch) in positions[::step]:
            p = dict(doc, position={"line": line, "character": ch})
            compare("hover", rel, f"{line + 1}:{ch}", *both("textDocument/hover", p))
            compare("definition", rel, f"{line + 1}:{ch}", *both("textDocument/definition", p))
            compare("completion", rel, f"{line + 1}:{ch}", *both("textDocument/completion", p))
        for c in (native, python):
            c.notify("textDocument/didClose", doc)
        bad_now = sum(len(v) for v in diffs.values())
        print(f"{rel}: {bad_now} differences so far", flush=True)
    native.close()
    python.close()
    bad = 0
    for kind in ("diagnostics", "symbols", "formatting", "hover", "definition", "completion"):
        n = counts.get(kind, 0)
        d = diffs.get(kind, [])
        bad += len(d)
        print(f"{kind}: {n - len(d)}/{n} alike")
        for (path, where, a, b) in d[:SHOW]:
            print(f"  {path}:{where}\n    native: {json.dumps(a)[:300]}\n    python: {json.dumps(b)[:300]}")
    print(f"{len(fs)} files; time in requests: native {times['native']:.1f} s, python {times['python']:.1f} s")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
