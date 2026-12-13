# Mica for VS Code

Syntax highlighting, snippets, and language-server features (diagnostics as you type,
hover types, go to definition, completion, document symbols, format document) for the
Mica programming language.

## Install (from this repository)

```bash
cd editors/vscode
npm install
npx @vscode/vsce package      # produces mica-lang-0.1.0.vsix
code --install-extension mica-lang-0.1.0.vsix
```

Put `bin/` of the Mica repository on your `PATH`, or set **Mica: Server Path** to the
absolute path of `bin/mica-lsp`. The server needs Python 3.11+.
