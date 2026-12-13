# Toolchain and packages

Everything goes through one command, `soarer` (in `bin/`). Run `soarer <command> --help` for
all options.

## Building and running

| Command | What it does |
|---|---|
| `soarer run file.soar [args...]` | compile (debug) and run |
| `soarer build file.soar [-o out] [--release]` | produce a native executable |
| `soarer check file.soar` | type-check only (fast feedback) |
| `soarer build --emit-ir out.ll` | also write the LLVM IR |
| `soarer build -g` | include DWARF line information for debuggers |
| `soarer build --freestanding [--target triple]` | an object file with no runtime or libc (see [memory.md](memory.md#freestanding-mode)) |

Without a file argument, `run`, `build` and `check` use the current project's entry point
(see below) and `build` writes to `build/<name>`.

**Debug builds** (default) are compiled at `-O1` with integer-overflow checks, no inlining
of Soarer tasks, and symbol export so panics print complete stack traces.
**Release builds** (`--release`) use `-O2` and drop overflow checks; bounds checks stay.

The compiler is written in Python (the bootstrap compiler) and produces LLVM IR, which
clang compiles to machine code together with the C runtime. The runtime is compiled once
and cached in `~/.cache/soarer`.

## Testing

`soarer test [paths...] [-j N] [-k filter] [--release]` compiles and runs every `.soar` file
under the given paths (default: the project's `tests/`) in parallel. A test passes if it
exits with status 0, unless it says otherwise:

| In the test | Meaning |
|---|---|
| `name.out` next to the file | standard output must match exactly |
| `name.in` next to the file | fed to standard input |
| `-- expect-error: TEXT` | compilation must fail with a message containing TEXT |
| `-- expect-panic: TEXT` | the program must panic, mentioning TEXT |
| `-- debug-only` | skipped in `--release` runs |

Use `assert(condition, "message")` inside tests.

## Formatting and linting

- `soarer format [paths]` re-indents with 4 spaces per block, normalises blank lines and
  trailing whitespace, and keeps multi-line strings untouched. It uses the real parser, so
  it never changes meaning, and files with syntax errors are left alone.
  `--check` only reports files that would change (for CI).
- `soarer lint [paths]` reports compiler warnings (unused variables and results, unreachable
  code, unsafe storage of counted values), lines over 110 characters, and unformatted files.

## Debugging and profiling

- `soarer debug file.soar` builds with DWARF line information and starts `lldb` (or `gdb`).
  Breakpoints work by source line (`b game.soar:42`) or by task (`rbreak Player.move`;
  tasks keep their Soarer names with a numeric suffix such as `Player.move#12`), and
  backtraces show Soarer file names and lines. Variable inspection is not supported yet
  (no type descriptions are emitted). On macOS, lldb asks for permission to debug the
  first time it is used. `soarer build -g` produces the same debug information without
  starting a debugger.
- `soarer profile file.soar [--seconds N]` runs a release build and reports wall time, CPU
  time and peak memory. On macOS it also records call-stack samples with `sample`.
- `soarer bench` runs the benchmark suite (`benchmarks/run.py`); `soarer bench file.soar`
  times one program (warm-up plus median of `--runs`).

## The REPL

`soarer repl` starts an interactive prompt. Statements accumulate into a session program;
a bare expression shows its value. Because Soarer is compiled, each entry recompiles the
session and runs it again, printing only new output. Commands: `:help`, `:reset`,
`:history`, `:quit`.

## Projects

```bash
soarer new mygame
```

creates

```text
mygame/
  soarer.toml          manifest
  src/main.soar      entry point (soarer run)
  src/lib.soar       library code other packages get with `use mygame`
  tests/greet_test.soar
```

```toml
[package]
name = "mygame"
version = "0.1.0"
entry = "src/main.soar"
lib = "src/lib.soar"

[dependencies]
physics = "0.2"                     # from the registry: ^0.2 (compatible versions)
tools = { path = "../tools" }       # a local directory
```

## Packages

| Command | What it does |
|---|---|
| `soarer add name [version]` | add a registry dependency (default: newest) |
| `soarer add name --path dir` | add a local dependency |
| `soarer remove name` | remove a dependency |
| `soarer update` | re-resolve all dependencies to the newest allowed versions |
| `soarer publish` | publish this package to the registry |

Version requirements: `"1.2.3"` or `"^1.2"` (same major version, at least this one),
`"~1.2"` (same minor), `"=1.2.3"` (exact), `">=1.0"`, `"*"`.

Dependencies are resolved transitively. `soarer.lock` records the exact version, source and a
SHA-256 checksum of every dependency; builds use the locked versions, and a dependency whose
files changed without a version bump is rejected until you run `soarer update`.

The registry is a directory: by default `~/.soarer/registry`, or the path in `SOARER_REGISTRY`
(which can be a shared network folder for a team). There is no hosted public registry yet.

## Documentation generator

`soarer docs [paths] [-o dir]` writes HTML pages for the public declarations of each module,
using the `--` comments directly above them, with search and a dark theme. Without paths it
documents the standard library.

## Editor support

- **Language server**: `bin/soarer-lsp` speaks the Language Server Protocol over stdio and
  provides diagnostics as you type, hover with types and signatures, go to definition,
  completion (keywords, names in scope, standard library names with the module to `use`,
  members after `.`), document symbols and formatting. It works with any LSP-capable editor.
- **VS Code**: `editors/vscode` contains an extension with syntax highlighting, snippets,
  indentation rules, the LSP client and a "Soarer: Run Current File" command. See its README
  to package and install it.

## Continuous integration

`.github/workflows/ci.yml` runs on macOS: both test-suite modes, the toolchain tests
(formatter, language server, packages, headless demos, documentation examples), a
formatting check, and one benchmark pass.
