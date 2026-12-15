import json, subprocess, sys, os
root = sys.argv[1]
cmd = [os.path.join(root, "bin", "soarer-lsp")]
if os.name == "nt":  # bin/soarer-lsp is a shell script; on Windows run the compiler itself
    cmd = [os.path.join(root, "build", "soarer.exe"), "lsp"]
p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
def send(m):
    d = json.dumps(m).encode(); p.stdin.write(b"Content-Length: %d\r\n\r\n" % len(d) + d); p.stdin.flush()
def recv():
    h = {}
    while True:
        l = p.stdout.readline().decode().strip()
        if not l: break
        k, v = l.split(":", 1); h[k.lower()] = v.strip()
    return json.loads(p.stdout.read(int(h["content-length"])))
uri = "file:///tmp/lsp_doc.soar"
text = 'task double(x: int) -> int\n    give x * 2\nend\nscore = double(21)\nshow scoer\nnums = [1, 2]\nnums.\n'
send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}); print("init:", list(recv()["result"]["capabilities"]))
send({"jsonrpc": "2.0", "method": "textDocument/didOpen", "params": {"textDocument": {"uri": uri, "text": text.replace("nums.\n", "")}}})
d = recv(); print("diags:", [(x["range"]["start"], x["message"]) for x in d["params"]["diagnostics"]])
text2 = text.replace("scoer", "score").replace("nums.\n", "")
send({"jsonrpc": "2.0", "method": "textDocument/didChange", "params": {"textDocument": {"uri": uri}, "contentChanges": [{"text": text2}]}})
d = recv(); print("diags after fix:", d["params"]["diagnostics"])
send({"jsonrpc": "2.0", "id": 2, "method": "textDocument/hover", "params": {"textDocument": {"uri": uri}, "position": {"line": 3, "character": 10}}})
print("hover:", recv()["result"]["contents"]["value"])
send({"jsonrpc": "2.0", "id": 3, "method": "textDocument/definition", "params": {"textDocument": {"uri": uri}, "position": {"line": 4, "character": 7}}})
print("definition:", recv()["result"]["range"])
send({"jsonrpc": "2.0", "id": 4, "method": "textDocument/completion", "params": {"textDocument": {"uri": uri}, "position": {"line": 5, "character": 0}}})
self_items = recv()["result"]; print("completion count:", len(self_items))
send({"jsonrpc": "2.0", "method": "textDocument/didChange", "params": {"textDocument": {"uri": uri}, "contentChanges": [{"text": text2 + "nums.\n"}]}}); recv()
send({"jsonrpc": "2.0", "id": 5, "method": "textDocument/completion", "params": {"textDocument": {"uri": uri}, "position": {"line": 6, "character": 5}}})
print("member completion:", [i["label"] for i in recv()["result"]][:8])
send({"jsonrpc": "2.0", "id": 6, "method": "shutdown"}); recv(); send({"jsonrpc": "2.0", "method": "exit"})
