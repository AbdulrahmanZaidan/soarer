# Soarer for VS Code

Syntax highlighting, snippets, and language-server features for the Soarer programming
language: diagnostics as you type, hover types, go to definition, completion, document
symbols and format document. Commands: **Soarer: Run Current File** and **Soarer: Restart
Language Server**.

The extension has no dependencies. It carries its own small Language Server Protocol
client, which starts `soarer-lsp` from this repository.

## Install

Download `soarer-lang-VERSION.vsix` from the
[Releases](https://github.com/AbdulrahmanZaidan/soarer/releases) page, then:

```bash
code --install-extension soarer-lang-0.2.0.vsix
```

The release archives include `bin/soarer-lsp`; with their `bin` folder on your `PATH`,
the extension finds the language server by itself.

## Install (from this repository)

```bash
python3 tools/package_vscode.py --check      # writes build/soarer-lang-0.2.0.vsix
code --install-extension build/soarer-lang-0.2.0.vsix
```

Put `bin/` of the Soarer repository on your `PATH`, or set **Soarer: Server Path** to the
absolute path of `bin/soarer-lsp`. The server is the self-hosted `soarer lsp` (it needs
`build/soarer`, which `bootstrap/build.sh` makes; no Python).

## Tests

`node editors/vscode/test/extension.test.js` runs the extension against the real language
server, with a stand-in for the `vscode` module, and checks every feature. Running inside
VS Code itself has not been tested here (VS Code is not installed on the build machine).
