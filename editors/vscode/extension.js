// Soarer VS Code extension: starts soarer-lsp and adds a "run file" command.
const vscode = require("vscode");
const { LanguageClient } = require("vscode-languageclient/node");

let client;

function startClient(context) {
  const cmd = vscode.workspace.getConfiguration("soarer").get("serverPath") || "soarer-lsp";
  client = new LanguageClient(
    "soarer", "Soarer Language Server",
    { command: cmd, args: [] },
    { documentSelector: [{ scheme: "file", language: "soarer" }] }
  );
  client.start();
  context.subscriptions.push(client);
}

function activate(context) {
  startClient(context);
  context.subscriptions.push(vscode.commands.registerCommand("soarer.run", () => {
    const ed = vscode.window.activeTextEditor;
    if (!ed) return;
    ed.document.save().then(() => {
      const term = vscode.window.createTerminal("Soarer");
      term.show();
      term.sendText(`soarer run "${ed.document.fileName}"`);
    });
  }));
  context.subscriptions.push(vscode.commands.registerCommand("soarer.restartServer", async () => {
    if (client) await client.stop();
    startClient(context);
  }));
}

function deactivate() {
  return client ? client.stop() : undefined;
}

module.exports = { activate, deactivate };
