// Soarer for VS Code: syntax highlighting (grammar), snippets, and language features from
// soarer-lsp: diagnostics as you type, hover, go to definition, completion, document
// symbols and formatting.
//
// The extension has no dependencies: it carries its own small Language Server Protocol
// client (JSON-RPC over the server's stdin/stdout). The editor sends the whole document
// on each change; changes are debounced so the server analyses once per typing pause.
"use strict";
const vscode = require("vscode");
const cp = require("child_process");

const CHANGE_DELAY_MS = 200;

class LspClient {
  constructor(command, args, log) {
    this.command = command;
    this.args = args;
    this.log = log;
    this.nextId = 1;
    this.pending = new Map();
    this.handlers = new Map();
    this.buffer = Buffer.alloc(0);
    this.proc = null;
    this.exited = false;
  }

  start() {
    this.proc = cp.spawn(this.command, this.args, { stdio: ["pipe", "pipe", "pipe"] });
    this.proc.on("error", (err) => {
      // a process that never started emits no "exit": mark it gone here
      this.exited = true;
      this.log(`soarer-lsp could not be started (${err.message}). Set "soarer.serverPath".`);
      this.failAll(err);
    });
    this.proc.on("exit", (code) => {
      this.exited = true;
      this.log(`soarer-lsp exited (code ${code})`);
      this.failAll(new Error("language server exited"));
    });
    this.proc.stderr.on("data", (d) => this.log(d.toString().trimEnd()));
    this.proc.stdout.on("data", (d) => this.receive(d));
  }

  failAll(err) {
    for (const p of this.pending.values()) p.reject(err);
    this.pending.clear();
  }

  receive(chunk) {
    this.buffer = Buffer.concat([this.buffer, chunk]);
    for (;;) {
      const headerEnd = this.buffer.indexOf("\r\n\r\n");
      if (headerEnd < 0) return;
      const header = this.buffer.slice(0, headerEnd).toString("ascii");
      const m = /Content-Length: *(\d+)/i.exec(header);
      if (!m) {
        this.buffer = this.buffer.slice(headerEnd + 4);
        continue;
      }
      const len = parseInt(m[1], 10);
      const start = headerEnd + 4;
      if (this.buffer.length < start + len) return;
      const body = this.buffer.slice(start, start + len).toString("utf8");
      this.buffer = this.buffer.slice(start + len);
      let msg;
      try {
        msg = JSON.parse(body);
      } catch (e) {
        this.log(`bad message from soarer-lsp: ${e.message}`);
        continue;
      }
      this.dispatch(msg);
    }
  }

  dispatch(msg) {
    if (msg.id !== undefined && msg.method === undefined) {
      const p = this.pending.get(msg.id);
      if (!p) return;
      this.pending.delete(msg.id);
      if (msg.error) p.reject(new Error(msg.error.message));
      else p.resolve(msg.result);
    } else if (msg.method) {
      const h = this.handlers.get(msg.method);
      if (h) h(msg.params);
      if (msg.id !== undefined) this.send({ jsonrpc: "2.0", id: msg.id, result: null });
    }
  }

  send(obj) {
    if (!this.proc || this.exited) return;
    const body = Buffer.from(JSON.stringify(obj), "utf8");
    this.proc.stdin.write(`Content-Length: ${body.length}\r\n\r\n`);
    this.proc.stdin.write(body);
  }

  request(method, params) {
    if (!this.proc || this.exited) return Promise.reject(new Error("language server is not running"));
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.send({ jsonrpc: "2.0", id, method, params });
    });
  }

  notify(method, params) {
    this.send({ jsonrpc: "2.0", method, params });
  }

  onNotification(method, handler) {
    this.handlers.set(method, handler);
  }

  async stop() {
    if (!this.proc || this.exited) return;
    const proc = this.proc;
    const gone = new Promise((resolve) => proc.once("exit", resolve));
    try {
      await Promise.race([this.request("shutdown", null), delay(1000)]);
      this.notify("exit", null);
    } catch (e) {
      // the server is gone already
    }
    const timer = setTimeout(() => proc.kill(), 1500);
    await gone;
    clearTimeout(timer);
  }
}

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// ------------------------------------------------------------------ conversions
const toPos = (p) => new vscode.Position(p.line, p.character);
const toRange = (r) => new vscode.Range(toPos(r.start), toPos(r.end));
const fromPos = (p) => ({ line: p.line, character: p.character });
const docId = (doc) => ({ uri: doc.uri.toString() });

const SEVERITY = {
  1: vscode.DiagnosticSeverity.Error,
  2: vscode.DiagnosticSeverity.Warning,
  3: vscode.DiagnosticSeverity.Information,
  4: vscode.DiagnosticSeverity.Hint,
};

// LSP CompletionItemKind and SymbolKind are 1-based; VS Code's enums are 0-based
const completionKind = (k) => (k ? k - 1 : vscode.CompletionItemKind.Text);
const symbolKind = (k) => (k ? k - 1 : vscode.SymbolKind.Variable);

// ------------------------------------------------------------------ the extension
class SoarerExtension {
  constructor(context) {
    this.context = context;
    this.output = vscode.window.createOutputChannel("Soarer");
    this.diagnostics = vscode.languages.createDiagnosticCollection("soarer");
    this.client = null;
    this.ready = null;
    this.timers = new Map();
    this.versions = new Map();
  }

  log(text) {
    this.output.appendLine(text);
  }

  isSoarer(doc) {
    return doc.languageId === "soarer" && doc.uri.scheme === "file";
  }

  startServer() {
    const cfg = vscode.workspace.getConfiguration("soarer");
    // The server is `soarer lsp`. Unix installs also have a `soarer-lsp` script; on Windows
    // (where a .cmd script cannot be started without a shell) run soarer.exe itself.
    let cmd = cfg.get("serverPath") || (process.platform === "win32" ? "soarer" : "soarer-lsp");
    let args = [];
    if (/(^|[\\/])soarer(\.exe)?$/i.test(cmd)) args = ["lsp"];
    const client = new LspClient(cmd, args, (t) => this.log(t));
    this.client = client;
    client.onNotification("textDocument/publishDiagnostics", (p) => {
      const uri = vscode.Uri.parse(p.uri);
      this.diagnostics.set(uri, (p.diagnostics || []).map((d) => {
        const diag = new vscode.Diagnostic(toRange(d.range), d.message, SEVERITY[d.severity] ?? SEVERITY[1]);
        diag.source = "soarer";
        if (d.code !== undefined) diag.code = d.code;
        return diag;
      }));
    });
    client.start();
    this.ready = client
      .request("initialize", {
        processId: process.pid,
        rootUri: vscode.workspace.workspaceFolders?.[0]?.uri.toString() ?? null,
        capabilities: {},
        clientInfo: { name: "soarer-vscode" },
      })
      .then(() => {
        client.notify("initialized", {});
        for (const doc of vscode.workspace.textDocuments) this.didOpen(doc);
        return true;
      })
      .catch((e) => {
        this.log(`soarer-lsp did not start: ${e.message}`);
        return false;
      });
    return this.ready;
  }

  async stopServer() {
    for (const t of this.timers.values()) clearTimeout(t);
    this.timers.clear();
    this.versions.clear();
    if (this.client) await this.client.stop();
    this.client = null;
    this.diagnostics.clear();
  }

  didOpen(doc) {
    if (!this.isSoarer(doc) || !this.client) return;
    const uri = doc.uri.toString();
    if (this.versions.has(uri)) return;
    this.versions.set(uri, doc.version);
    this.client.notify("textDocument/didOpen", {
      textDocument: { uri, languageId: "soarer", version: doc.version, text: doc.getText() },
    });
  }

  didChange(doc) {
    if (!this.isSoarer(doc) || !this.client) return;
    const uri = doc.uri.toString();
    if (!this.versions.has(uri)) return this.didOpen(doc);
    clearTimeout(this.timers.get(uri));
    this.timers.set(uri, setTimeout(() => this.flush(doc), CHANGE_DELAY_MS));
  }

  // send a pending change now (before a request, so the server sees the current text)
  flush(doc) {
    const uri = doc.uri.toString();
    if (!this.timers.has(uri) || !this.client) return;
    clearTimeout(this.timers.get(uri));
    this.timers.delete(uri);
    this.versions.set(uri, doc.version);
    this.client.notify("textDocument/didChange", {
      textDocument: { uri, version: doc.version },
      contentChanges: [{ text: doc.getText() }],
    });
  }

  didSave(doc) {
    if (!this.isSoarer(doc) || !this.client) return;
    this.flush(doc);
    this.client.notify("textDocument/didSave", { textDocument: docId(doc) });
  }

  didClose(doc) {
    if (!this.isSoarer(doc) || !this.client) return;
    const uri = doc.uri.toString();
    clearTimeout(this.timers.get(uri));
    this.timers.delete(uri);
    this.versions.delete(uri);
    this.client.notify("textDocument/didClose", { textDocument: { uri } });
    this.diagnostics.delete(doc.uri);
  }

  async request(doc, method, extra) {
    if (!this.client || !(await this.ready)) return null;
    this.flush(doc);
    try {
      return await this.client.request(method, Object.assign({ textDocument: docId(doc) }, extra));
    } catch (e) {
      this.log(`${method} failed: ${e.message}`);
      return null;
    }
  }

  registerProviders() {
    const sel = { scheme: "file", language: "soarer" };
    const subs = this.context.subscriptions;
    subs.push(vscode.languages.registerHoverProvider(sel, {
      provideHover: async (doc, pos) => {
        const r = await this.request(doc, "textDocument/hover", { position: fromPos(pos) });
        if (!r || !r.contents) return null;
        const value = typeof r.contents === "string" ? r.contents : r.contents.value;
        return new vscode.Hover(new vscode.MarkdownString(value), r.range ? toRange(r.range) : undefined);
      },
    }));
    subs.push(vscode.languages.registerDefinitionProvider(sel, {
      provideDefinition: async (doc, pos) => {
        const r = await this.request(doc, "textDocument/definition", { position: fromPos(pos) });
        if (!r) return null;
        const locs = Array.isArray(r) ? r : [r];
        return locs.map((l) => new vscode.Location(vscode.Uri.parse(l.uri), toRange(l.range)));
      },
    }));
    subs.push(vscode.languages.registerCompletionItemProvider(sel, {
      provideCompletionItems: async (doc, pos) => {
        const r = await this.request(doc, "textDocument/completion", { position: fromPos(pos) });
        const items = Array.isArray(r) ? r : (r && r.items) || [];
        return items.map((it) => {
          const c = new vscode.CompletionItem(it.label, completionKind(it.kind));
          if (it.detail) c.detail = it.detail;
          if (it.insertText) c.insertText = it.insertText;
          return c;
        });
      },
    }, "."));
    subs.push(vscode.languages.registerDocumentFormattingEditProvider(sel, {
      provideDocumentFormattingEdits: async (doc) => {
        const r = await this.request(doc, "textDocument/formatting", { options: { tabSize: 4, insertSpaces: true } });
        return (r || []).map((e) => vscode.TextEdit.replace(toRange(e.range), e.newText));
      },
    }));
    subs.push(vscode.languages.registerDocumentSymbolProvider(sel, {
      provideDocumentSymbols: async (doc) => {
        const r = await this.request(doc, "textDocument/documentSymbol", {});
        return (r || []).map((s) => new vscode.DocumentSymbol(
          s.name, s.detail || "", symbolKind(s.kind), toRange(s.range), toRange(s.selectionRange || s.range)));
      },
    }));
  }

  registerEvents() {
    const subs = this.context.subscriptions;
    subs.push(vscode.workspace.onDidOpenTextDocument((d) => this.didOpen(d)));
    subs.push(vscode.workspace.onDidChangeTextDocument((e) => this.didChange(e.document)));
    subs.push(vscode.workspace.onDidSaveTextDocument((d) => this.didSave(d)));
    subs.push(vscode.workspace.onDidCloseTextDocument((d) => this.didClose(d)));
    subs.push(vscode.workspace.onDidChangeConfiguration(async (e) => {
      if (e.affectsConfiguration("soarer.serverPath")) {
        await this.stopServer();
        this.startServer();
      }
    }));
  }

  registerCommands() {
    const subs = this.context.subscriptions;
    subs.push(vscode.commands.registerCommand("soarer.run", async () => {
      const ed = vscode.window.activeTextEditor;
      if (!ed || !this.isSoarer(ed.document)) return;
      await ed.document.save();
      const term = vscode.window.createTerminal("Soarer");
      term.show();
      // single quotes keep spaces and $ in the path literal in POSIX shells
      const path = ed.document.fileName.replace(/'/g, "'\\''");
      term.sendText(`soarer run '${path}'`);
    }));
    subs.push(vscode.commands.registerCommand("soarer.restartServer", async () => {
      await this.stopServer();
      await this.startServer();
    }));
  }
}

let ext = null;

function activate(context) {
  ext = new SoarerExtension(context);
  context.subscriptions.push(ext.output, ext.diagnostics);
  ext.registerProviders();
  ext.registerEvents();
  ext.registerCommands();
  ext.startServer();
  return ext;
}

function deactivate() {
  const e = ext;
  ext = null;
  return e ? e.stopServer() : undefined;
}

module.exports = { activate, deactivate, LspClient };
