# Toolchain and packages

Everything goes through one command, `mica` (in `bin/`). Run `mica <command> --help` for
all options.

## Building and running

| Command | What it does |
|---|---|
| `mica run file.mica [args...]` | compile (debug) and run |
| `mica build file.mica [-o out] [--release]` | produce a native executable |
| `mica check file.mica` | type-check only (fast feedback) |
| `mica build --emit-ir out.ll` | also write the LLVM IR |
| `mica build -g` | include DWARF line information for debuggers |
| `mica build --freestanding [--target triple]` | an object file with no runtime or libc (see [memory.md](memory.md#freestanding-mode)) |

Without a file argument, `run`, `build` and `check` use the current project's entry point
(see below) and `build` writes to `build/<name>`.

**Debug builds** (default) are compiled at `-O1` with integer-overflow checks, no inlining
of Mica tasks, and symbol export so panics print complete stack traces.
**Release builds** (`--release`) use `-O2` and drop overflow checks; bounds checks stay.

The compiler is written in Python (the bootstrap compiler) and produces LLVM IR, which
clang compiles to machine code together with the C runtime. The runtime is compiled once
and cached in `~/.cache/mica`.

## Testing

`mica test [paths...] [-j N] [-k filter] [--release]` compiles and runs every `.mica` file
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

- `mica format [paths]` re-indents with 4 spaces per block, normalises blank lines and
  trailing whitespace, and keeps multi-line strings untouched. It uses the real parser, so
  it never changes meaning, and files with syntax errors are left alone.
  `--check` only reports files that would change (for CI).
- `mica lint [paths]` reports compiler warnings (unused variables and results, unreachable
  code, unsafe storage of counted values), lines over 110 characters, and unformatted files.

## Debugging and profiling

- `mica debug file.mica` builds with DWARF line information and starts `lldb` (or `gdb`).
  Breakpoints work by source line (`b game.mica:42`) or by task (`rbreak Player.move`;
  tasks keep their Mica names with a numeric suffix such as `Player.move#12`), and
  backtraces show Mica file names and lines. Variable inspection is not supported yet
  (no type descriptions are emitted). On macOS, lldb asks for permission to debug the
  first time it is used. `mica build -g` produces the same debug information without
  starting a debugger.
- `mica profile file.mica [--seconds N]` runs a release build and reports wall time, CPU
  time and peak memory. On macOS it also records call-stack samples with `sample`.
- `mica bench` runs the benchmark suite (`benchmarks/run.py`); `mica bench file.mica`
  times one program (warm-up plus median of `--runs`).

## The REPL

`mica repl` starts an interactive prompt. Statements accumulate into a session program;
a bare expression shows its value. Because Mica is compiled, each entry recompiles the
session and runs it again, printing only new output. Commands: `:help`, `:reset`,
`:history`, `:quit`.

## Projects

```bash
mica new mygame
```

creates

```text
mygame/
  mica.toml          manifest
  src/main.mica      entry point (mica run)
  src/lib.mica       library code other packages get with `use mygame`
  tests/greet_test.mica
```

```toml
[package]
name = "mygame"
version = "0.1.0"
entry = "src/main.mica"
lib = "src/lib.mica"

[dependencies]
physics = "0.2"                     # from the registry: ^0.2 (compatible versions)
tools = { path = "../tools" }       # a local directory
```

## Packages

| Command | What it does |
|---|---|
| `mica add name [version]` | add a registry dependency (default: newest) |
| `mica add name --path dir` | add a local dependency |
| `mica remove name` | remove a dependency |
| `mica update` | re-resolve all dependencies to the newest allowed versions |
| `mica publish` | publish this package to the registry |

Version requirements: `"1.2.3"` or `"^1.2"` (same major version, at least this one),
`"~1.2"` (same minor), `"=1.2.3"` (exact), `">=1.0"`, `"*"`.

Dependencies are resolved transitively. `mica.lock` records the exact version, source and a
SHA-256 checksum of every dependency; builds use the locked versions, and a dependency whose
files changed without a version bump is rejected until you run `mica update`.

The registry is a directory: by default `~/.mica/registry`, or the path in `MICA_REGISTRY`
(which can be a shared network folder for a team). There is no hosted public registry yet.

## Documentation generator

`mica docs [paths] [-o dir]` writes HTML pages for the public declarations of each module,
using the `--` comments directly above them, with search and a dark theme. Without paths it
documents the standard library.

## Editor support

- **Language server**: `bin/mica-lsp` speaks the Language Server Protocol over stdio and
  provides diagnostics as you type, hover with types and signatures, go to definition,
  completion (keywords, names in scope, standard library names with the module to `use`,
  members after `.`), document symbols and formatting. It works with any LSP-capable editor.
- **VS Code**: `editors/vscode` contains an extension with syntax highlighting, snippets,
  indentation rules, the LSP client and a "Mica: Run Current File" command. See its README
  to package and install it.

## Continuous integration

`.github/workflows/ci.yml` runs on macOS: both test-suite modes, the toolchain tests
(formatter, language server, packages, headless demos, documentation examples), a
formatting check, and one benchmark pass.
