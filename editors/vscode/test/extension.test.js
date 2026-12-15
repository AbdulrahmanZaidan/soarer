// End-to-end test of the extension without VS Code: a stand-in for the `vscode` module
// records what the extension registers; the test then drives the real extension code
// against the real soarer-lsp server (bin/soarer-lsp) and checks diagnostics, hover,
// go to definition, completion, formatting, document symbols, restart and shutdown.
//
//   node editors/vscode/test/extension.test.js
"use strict";
const path = require("path");
const fs = require("fs");
const os = require("os");
const Module = require("module");
const assert = require("assert");

const ROOT = path.resolve(__dirname, "..", "..", "..");
// bin/soarer-lsp is a shell script; on Windows the extension runs soarer.exe with `lsp`
const SERVER = process.platform === "win32" ? path.join(ROOT, "build", "soarer.exe") : path.join(ROOT, "bin", "soarer-lsp");

// ------------------------------------------------------------------ fake vscode API
const emitters = {};
function event(name) {
  emitters[name] = [];
  return (fn) => {
    emitters[name].push(fn);
    return { dispose() {} };
  };
}
function fire(name, arg) {
  for (const fn of emitters[name] || []) fn(arg);
}

class Position { constructor(line, character) { this.line = line; this.character = character; } }
class Range { constructor(start, end) { this.start = start; this.end = end; } }
// As in VS Code: file:///C:/x/y has the path C:\x\y on Windows, and Uri.file takes
// either kind of slash there.
const WIN = process.platform === "win32";
class Uri {
  constructor(s) {
    this.s = s;
    this.scheme = s.split(":")[0];
    let p = decodeURIComponent(s.replace(/^file:\/\//, ""));
    if (/^\/[A-Za-z]:/.test(p)) p = p.slice(1);
    this.fsPath = WIN ? p.replace(/\//g, "\\") : p;
  }
  toString() { return this.s; }
  static parse(s) { return new Uri(s); }
  static file(p) {
    if (WIN) p = p.replace(/\\/g, "/");
    if (/^[A-Za-z]:/.test(p)) p = "/" + p;
    return new Uri("file://" + p.split("/").map((part) => (/^[A-Za-z]:$/.test(part) ? part : encodeURIComponent(part))).join("/"));
  }
}
class Diagnostic { constructor(range, message, severity) { this.range = range; this.message = message; this.severity = severity; } }
class Hover { constructor(contents, range) { this.contents = contents; this.range = range; } }
class MarkdownString { constructor(value) { this.value = value; } }
class Location { constructor(uri, range) { this.uri = uri; this.range = range; } }
class CompletionItem { constructor(label, kind) { this.label = label; this.kind = kind; } }
class DocumentSymbol {
  constructor(name, detail, kind, range, selectionRange) { Object.assign(this, { name, detail, kind, range, selectionRange }); }
}
const TextEdit = { replace: (range, newText) => ({ range, newText }) };

const diagnosticsByUri = new Map();
const providers = {};
const commands = {};
const logs = [];
const config = { serverPath: SERVER };
const openDocs = [];

const vscode = {
  Position, Range, Uri, Diagnostic, Hover, MarkdownString, Location, CompletionItem, DocumentSymbol, TextEdit,
  DiagnosticSeverity: { Error: 0, Warning: 1, Information: 2, Hint: 3 },
  CompletionItemKind: { Text: 0 },
  SymbolKind: { Variable: 12 },
  workspace: {
    getConfiguration: () => ({ get: (k) => config[k] }),
    textDocuments: openDocs,
    workspaceFolders: undefined,
    onDidOpenTextDocument: event("open"),
    onDidChangeTextDocument: event("change"),
    onDidSaveTextDocument: event("save"),
    onDidCloseTextDocument: event("close"),
    onDidChangeConfiguration: event("config"),
  },
  languages: {
    createDiagnosticCollection: () => ({
      set: (uri, diags) => diagnosticsByUri.set(uri.toString(), diags),
      delete: (uri) => diagnosticsByUri.delete(uri.toString()),
      clear: () => diagnosticsByUri.clear(),
      dispose() {},
    }),
    registerHoverProvider: (sel, p) => ((providers.hover = p), { dispose() {} }),
    registerDefinitionProvider: (sel, p) => ((providers.definition = p), { dispose() {} }),
    registerCompletionItemProvider: (sel, p) => ((providers.completion = p), { dispose() {} }),
    registerDocumentFormattingEditProvider: (sel, p) => ((providers.formatting = p), { dispose() {} }),
    registerDocumentSymbolProvider: (sel, p) => ((providers.symbols = p), { dispose() {} }),
  },
  window: {
    createOutputChannel: () => ({ appendLine: (t) => logs.push(t), dispose() {} }),
    createTerminal: () => ({ show() {}, sendText: (t) => logs.push("terminal: " + t) }),
    activeTextEditor: undefined,
  },
  commands: { registerCommand: (name, fn) => ((commands[name] = fn), { dispose() {} }) },
};

const origResolve = Module._resolveFilename;
Module._resolveFilename = function (request, ...rest) {
  if (request === "vscode") return "vscode";
  return origResolve.call(this, request, ...rest);
};
require.cache.vscode = { id: "vscode", filename: "vscode", loaded: true, exports: vscode };

// ------------------------------------------------------------------ documents
class Doc {
  constructor(file, text) {
    this.uri = Uri.file(file);
    this.fileName = file;
    this.languageId = "soarer";
    this.version = 1;
    this.text = text;
  }
  getText() { return this.text; }
  edit(text) { this.text = text; this.version++; fire("change", { document: this }); }
  save() { return Promise.resolve(true); }
}

function waitFor(cond, what, ms = 15000) {
  const t0 = Date.now();
  return new Promise((resolve, reject) => {
    const tick = () => {
      const v = cond();
      if (v) return resolve(v);
      if (Date.now() - t0 > ms) return reject(new Error("timed out waiting for " + what + "\n" + logs.join("\n")));
      setTimeout(tick, 25);
    };
    tick();
  });
}

let passed = 0;
function ok(name) {
  passed++;
  console.log("ok   " + name);
}

function checkGrammar() {
  const g = JSON.parse(fs.readFileSync(path.join(ROOT, "editors", "vscode", "syntaxes", "soarer.tmLanguage.json"), "utf8"));
  const regexes = [];
  (function walk(x) {
    if (Array.isArray(x)) return x.forEach(walk);
    if (x && typeof x === "object") {
      for (const [k, v] of Object.entries(x)) {
        if ((k === "match" || k === "begin" || k === "end") && typeof v === "string") regexes.push(v);
        else walk(v);
      }
    }
  })(g);
  for (const r of regexes) new RegExp(r);  // throws on a malformed pattern
  const keywordRes = g.repository.keyword.patterns.map((p) => new RegExp("^(?:" + p.match + ")$"));
  const mandatory = ("show ask into when otherwise loop times from to while until each in task give stop skip use " +
    "fixed object shape choices empty wait address value alloc free ref sizeof unsafe match default attempt " +
    "recover defer parallel end").split(" ");
  const missing = mandatory.filter((k) => !keywordRes.some((re) => re.test(k)));
  assert.deepStrictEqual(missing, [], "keywords not highlighted: " + missing.join(" "));
  ok(`grammar: ${regexes.length} patterns compile; all ${mandatory.length} mandatory keywords are highlighted`);
}

async function main() {
  checkGrammar();
  const ext = require(path.join(ROOT, "editors", "vscode", "extension.js"));
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "soarer vscode test "));  // a space, on purpose
  const file = path.join(dir, "game.soar");
  const src = [
    "object Player",
    "    name: str",
    "    hp: int = 100",
    "end",
    "",
    "task heal(p: Player, amount: int) -> int",
    "    p.hp += amount",
    "    give p.hp",
    "end",
    "",
    "hero = Player(\"Ada\")",
    "show heal(hero, 5)",
    "",
  ].join("\n");
  fs.writeFileSync(file, src);
  const doc = new Doc(file, src);
  openDocs.push(doc);

  const context = { subscriptions: [] };
  const inst = ext.activate(context);
  assert.ok(await inst.ready, "server initialised");
  ok("server starts and initialises");

  // a clean file publishes no errors
  await waitFor(() => diagnosticsByUri.has(doc.uri.toString()), "diagnostics for the open file");
  assert.strictEqual(diagnosticsByUri.get(doc.uri.toString()).filter((d) => d.severity === 0).length, 0);
  ok("open document is analysed (no errors)");

  // typing an error: diagnostics arrive after the debounce
  doc.edit(src.replace("show heal(hero, 5)", "show heal(hero, \"five\")"));
  const diags = await waitFor(() => {
    const d = diagnosticsByUri.get(doc.uri.toString()) || [];
    return d.some((x) => x.severity === 0) ? d : null;
  }, "an error diagnostic");
  const err = diags.find((d) => d.severity === 0);
  assert.strictEqual(err.range.start.line, 11, "error on line 12: " + JSON.stringify(err));
  assert.match(err.message, /int|str/);
  ok("edit with a type error gives a diagnostic on the right line: " + err.message.split("\n")[0]);

  doc.edit(src);
  await waitFor(() => {
    const d = diagnosticsByUri.get(doc.uri.toString()) || [];
    return d.every((x) => x.severity !== 0);
  }, "errors to clear");
  ok("fixing the edit clears the error");

  // hover over `hero` on line 12 (0-based 11), column of "hero" in "show heal(hero, 5)"
  const hov = await providers.hover.provideHover(doc, new Position(11, 11));
  assert.ok(hov && /Player/.test(hov.contents.value), "hover: " + JSON.stringify(hov));
  ok("hover shows the type: " + hov.contents.value.replace(/\s+/g, " "));

  // go to definition of `heal` on line 12 -> line 6 (0-based 5)
  const defs = await providers.definition.provideDefinition(doc, new Position(11, 6));
  assert.ok(defs && defs.length === 1 && defs[0].range.start.line === 5, "definition: " + JSON.stringify(defs));
  assert.strictEqual(defs[0].uri.fsPath, file);
  ok("go to definition jumps to `task heal` (path with spaces)");

  // completion of members after `hero.`
  doc.edit(src + "hero.");
  const items = await providers.completion.provideCompletionItems(doc, new Position(13, 5));
  const labels = items.map((i) => i.label);
  assert.ok(labels.includes("hp") && labels.includes("name"), "completion: " + labels.join(","));
  ok("completion after `hero.` lists fields: " + labels.filter((l) => l === "hp" || l === "name").join(", "));

  // formatting
  const messy = "task f( a:int )->int\n  give a+1\nend\nshow f(1)\n";
  doc.edit(messy);
  const edits = await providers.formatting.provideDocumentFormattingEdits(doc);
  assert.ok(edits.length === 1 && edits[0].newText.includes("\n    give a+1\n"), "format: " + JSON.stringify(edits));
  ok("format document re-indents the block");

  // symbols
  doc.edit(src);
  const syms = await providers.symbols.provideDocumentSymbols(doc);
  const names = syms.map((s) => s.name);
  assert.ok(names.includes("Player") && names.includes("heal"), "symbols: " + names.join(","));
  ok("document symbols: " + names.join(", "));

  // run command quotes the path
  vscode.window.activeTextEditor = { document: doc };
  await commands["soarer.run"]();
  assert.ok(logs.some((l) => l === `terminal: soarer run '${file}'`), "run command: " + logs.filter((l) => l.startsWith("terminal")));
  ok("run command sends a quoted path to the terminal");

  // restart, then features still work
  await commands["soarer.restartServer"]();
  const hov2 = await providers.hover.provideHover(doc, new Position(11, 11));
  assert.ok(hov2 && /Player/.test(hov2.contents.value));
  ok("restart server: hover works again");

  // a missing server is reported, not thrown
  config.serverPath = path.join(dir, "no-such-server");
  fire("config", { affectsConfiguration: (k) => k === "soarer.serverPath" });
  await waitFor(() => logs.some((l) => /could not be started|did not start/.test(l)), "missing-server message");
  const none = await providers.hover.provideHover(doc, new Position(11, 11));
  assert.strictEqual(none, null);
  ok("a wrong server path is reported in the output channel");

  const broken = inst.client;
  config.serverPath = SERVER;
  fire("config", { affectsConfiguration: (k) => k === "soarer.serverPath" });
  await waitFor(() => inst.client && inst.client !== broken, "a new client");
  assert.ok(await inst.ready);
  const hov3 = await providers.hover.provideHover(doc, new Position(11, 11));
  assert.ok(hov3 && /Player/.test(hov3.contents.value));
  ok("setting the right path again restarts the server");

  fire("close", doc);
  assert.ok(!diagnosticsByUri.has(doc.uri.toString()));
  ok("closing the document clears its diagnostics");

  const proc = inst.client.proc;
  await ext.deactivate();
  assert.ok(proc.exitCode !== null || proc.signalCode !== null, "server process ended");
  ok("deactivate shuts the server down");

  fs.rmSync(dir, { recursive: true, force: true });
  console.log(`vscode extension: ${passed} checks passed`);
}

main().catch((e) => {
  console.error("FAIL", e && e.stack ? e.stack : e);
  process.exit(1);
});
