// Mica VS Code extension: starts mica-lsp and adds a "run file" command.
const vscode = require("vscode");
const { LanguageClient } = require("vscode-languageclient/node");

let client;

function startClient(context) {
  const cmd = vscode.workspace.getConfiguration("mica").get("serverPath") || "mica-lsp";
  client = new LanguageClient(
    "mica", "Mica Language Server",
    { command: cmd, args: [] },
    { documentSelector: [{ scheme: "file", language: "mica" }] }
  );
  client.start();
  context.subscriptions.push(client);
}

function activate(context) {
  startClient(context);
  context.subscriptions.push(vscode.commands.registerCommand("mica.run", () => {
    const ed = vscode.window.activeTextEditor;
    if (!ed) return;
    ed.document.save().then(() => {
      const term = vscode.window.createTerminal("Mica");
      term.show();
      term.sendText(`mica run "${ed.document.fileName}"`);
    });
  }));
  context.subscriptions.push(vscode.commands.registerCommand("mica.restartServer", async () => {
    if (client) await client.stop();
    startClient(context);
  }));
}

function deactivate() {
  return client ? client.stop() : undefined;
}

module.exports = { activate, deactivate };
