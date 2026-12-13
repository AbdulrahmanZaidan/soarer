# Soarer for VS Code

Syntax highlighting, snippets, and language-server features (diagnostics as you type,
hover types, go to definition, completion, document symbols, format document) for the
Soarer programming language.

## Install (from this repository)

```bash
cd editors/vscode
npm install
npx @vscode/vsce package      # produces soarer-lang-0.1.0.vsix
code --install-extension soarer-lang-0.1.0.vsix
```

Put `bin/` of the Soarer repository on your `PATH`, or set **Soarer: Server Path** to the
absolute path of `bin/soarer-lsp`. The server needs Python 3.11+.
