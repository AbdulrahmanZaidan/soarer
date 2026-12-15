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
| `soarer build -g` | include debug information (lines, variables, types) for lldb/gdb; compiled at `-O0` |
| `soarer build --freestanding [--target triple]` | an object file with no runtime or libc (see [memory.md](memory.md#freestanding-mode)) |
| `soarer build --target triple` | a program for another CPU (see [Platforms](#platforms-and-cross-compiling)) |

Without a file argument, `run`, `build` and `check` use the current project's entry point
(see below) and `build` writes to `build/<name>`.

**Debug builds** (default) are compiled at `-O1` with integer-overflow checks, no inlining
of Soarer tasks, and symbol export so panics print complete stack traces.
**Release builds** (`--release`) use `-O2` and drop overflow checks; bounds checks stay.
Unused code is stripped at link time, so a hello-world executable is about 52 KB.

What the compiler does for speed, beyond LLVM's own passes:

- **List alias information.** List lengths and data pointers are marked as never sharing
  memory with list elements, so LLVM keeps them in registers while a loop writes elements.
  This made the sieve benchmark about 2x faster and nbody about 1.8x faster.
- **List literals built in place.** `[a, b, c]` allocates once and writes the items
  directly, with no per-item runtime call. The length is visible to LLVM, so loops over
  a small literal list can be unrolled as in C.
- **Bools stored as bytes.** List elements of type `bool` are read and written as bytes
  (as clang does for C's `bool`), so LLVM vectorises loops over them.
- **Top-level variables in registers.** In release builds, a top-level variable that no
  task, lambda or test uses is a local of the program's main function, so LLVM can keep
  it in a register. Debug builds keep it a global, so the debugger can show it.
- **Fused multiply-add.** `a * b + c` and `x += a * b`, written as one expression on
  floats or float SIMD vectors, compile to one fused multiply-add (a single rounding) on
  64-bit ARM, where that instruction always exists. This is clang's default for C.
  Elsewhere it is a multiply and an add. Debug and release builds give the same result,
  and fusion never crosses statements. Together with the in-place list literals this
  brought nbody from about 1.17x C to the same speed as C.
- **Inline `swap`.** `swap` on a list is plain loads and stores, not a runtime call.
- **`sort` on a list of numbers** calls a runtime routine, a simplified pattern-defeating
  quicksort. It partitions in blocks without branches, so random data causes no branch
  mispredictions, and it groups runs of equal values in one pass. It falls back to
  heapsort for O(n log n) worst cases, and works in place with no allocation. It sorts 2M
  integers in about 38 ms; libc++'s `std::sort` takes about 34 ms.
- **`sort` on other types** is an introsort that compares with `<` directly, so the
  comparison is inlined. Its inner loops skip bounds checks: indices are proven in range,
  and the list cannot change size while sorting. It has the same heapsort fallback.
  `sort_by` uses this algorithm with your comparison, on a private copy of the list (the
  list itself is empty while it sorts, as in Python): your comparison cannot reach the
  copy, so its elements are passed to it without reference counting. Changing the list
  from the comparison panics.
- **Hashing** for map and set keys is word-at-a-time, in the style of wyhash, and about
  25% faster on map-heavy code than the byte-at-a-time hash it replaced. Map iteration
  order is not specified.
- **String building.** Chains such as `a + b + str(n)` and `"$a$b"` are written into one
  builder and allocated once. The builder keeps short strings (up to 104 bytes) on the
  stack, and integers are formatted without `printf`.
- **Single-lookup map updates.** `m[k] = (m.get(k) ?? d) + x` hashes the key once, when
  the map, key and `x` are plain variables or literals.
- **`resize` fills fast.** It uses `memset` for byte patterns and doubling copies for
  other values, and allocates exactly when a list grows a lot at once.

The compiler is written in Python (the bootstrap compiler) and produces LLVM IR, which
clang compiles to machine code together with the C runtime. The runtime is compiled once
and cached in `~/.cache/soarer`.

## Platforms and cross-compiling

| Platform | Status |
|---|---|
| macOS, Apple silicon | developed and tested here: every test, tool test, stress test and demo |
| macOS, x86_64 | test suite, stress tests and examples built with `--target x86_64-apple-macos13` and run through Rosetta 2, outputs identical to arm64 |
| Linux, arm64 | every push on GitHub's `ubuntu-24.04-arm` runner: bootstrap, every test, tool test (including OpenGL demos on Mesa's software renderer under Xvfb), stress tests at 10x scale |
| Linux, x86_64 | every push on GitHub's `ubuntu-24.04` runner: the same as arm64; the full benchmark set has been measured there ([results](../benchmarks/RESULTS-x86_64.md)) |
| Windows, x86_64 | every push on GitHub's `windows-latest` runner: bootstrap from the seed with clang and the Microsoft C libraries (stages 1 and 2 identical), the test suite in debug and release builds, stress tests, and the release archive packed and installed with `install.ps1`. Not tested there yet: windowed programs (SDL2, OpenGL), the toolchain tests (formatter, language server, packages), the debugger. |
| Windows, arm64 | every push on GitHub's `windows-11-arm` runner (clang 22): the same as x86_64, without the SDL2 demos (SDL2's Visual C++ archive has no arm64 libraries) |

Release archives are built for macOS (one universal binary for both CPUs) and for Linux
on x86_64 and arm64; see [Releases](#releases) below.

`--target <triple>` (or the `SOARER_TARGET` environment variable, which also applies to
`soarer test` and `soarer run`) builds for another CPU. The runtime is rebuilt and cached
per target.

- **Same OS, other CPU**: works with the system's own SDK. On Apple silicon,
  `soarer build --target x86_64-apple-macos13 app.soar` makes an Intel binary.
- **Linux cross builds** need that architecture's C library (on Debian or Ubuntu,
  `libc6-dev-amd64-cross` for x86_64 or `libc6-dev-arm64-cross` for arm64) and LLD
  (`apt-get install lld`), which Soarer uses automatically for cross builds on Linux.
- Foreign libraries (SDL2, OpenGL) must exist for the target CPU too. When one does not,
  the build says which library and why instead of reporting a compiler bug.

Platform notes: the runtime uses only POSIX threads, `dladdr` and `backtrace`. On Linux,
panic stack traces read the unwind tables that Soarer emits for hosted code. Freestanding
objects omit them to stay small.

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

### Fuzzing and stress tests

`tests/fuzz/run_fuzz.sh` runs every fuzzer for about a minute; add `--long` for ten times
more, or `--seed N` for different inputs. The tool tests run a short pass. The fuzzers:

| Fuzzer | What it checks |
|---|---|
| `fuzz_frontend.py` | Mutated programs (tokens and lines changed) must compile or give ordinary errors: no compiler crash, no hang, and clang accepts the generated IR |
| `fuzz_arith.py` | Random integer and float expressions, debug and release builds, against a Python model of Soarer's arithmetic |
| `fuzz_strings.py` | String methods on random ASCII and UTF-8 text, against a Python model |
| `fuzz_json.py` | Random and mutated JSON documents against Python's `json` module: valid input round-trips, invalid input is rejected |
| `stress.py` | ECS churn against a Python model; object trees with weak back references; threads, channels, atomics and locks; pool and arena allocators; nested generators. Exact results in debug and release, no leaks at exit |

Bugs these found, all fixed with regression tests:
- compiler crashes on some invalid programs
- a field default that built its own type endlessly
- explicit `as Weak<T>` casts
- invalid JSON output and over-permissive JSON parsing
- byte-wise `reverse` and padding of UTF-8 text
- stale ECS handles reading other entities' components
- a string leaked when a runtime call failed

## Formatting and linting

- `soarer format [paths]` re-indents with 4 spaces per block, normalises blank lines and
  trailing whitespace, and keeps multi-line strings untouched. It uses the real parser, so
  it never changes meaning, and files with syntax errors are left alone.
  `--check` only reports files that would change (for CI).
- `soarer lint [paths]` reports compiler warnings (unused variables and results, unreachable
  code, unsafe storage of counted values), lines over 110 characters, and unformatted files.
- Both are part of the self-hosted compiler (`selfhost/fmt.soar`), so they need no Python,
  and give the same results as the Python toolchain's.

## Debugging and profiling

- `soarer debug file.soar` builds with full debug information and starts `lldb` (or `gdb`).
  Such builds are compiled without optimisation (`-O0`), so every variable can be inspected.
  - Breakpoints work by source line (`b game.soar:42`) or by task (`rbreak Player.move`).
    Tasks keep their Soarer names with a numeric suffix, such as `Player.move#12`.
    Backtraces show Soarer file names and lines.
  - Variables: `frame variable` (or `v`) lists parameters, locals and `me`. `target
    variable` lists top-level variables.
  - Types are described too. Numbers and `bool` are shown as they are. Objects are pointers
    to a struct of their fields (`v *h`, `v h->hp`), shapes are inline structs, `choices`
    without data are enums, and optionals are `{has_value, value}`.
  - `soarer debug` loads `tools/lldb/soarer_lldb.py`, which shows `str` values as text,
    lists as `len=3 [1, 2, 3]` with their elements as children, and optionals as their
    value or `empty`.
  - Verified here: the variable and type descriptions (with `dwarfdump` and lldb's static
    `image lookup`) and the `str` formatter (on string literals in a binary). Not verified
    here: a live session, because macOS asks for permission to debug the first time lldb
    is used. The list and optional formatters need a running program, so they are untested.
  - `soarer build -g` produces the same debug information without starting a debugger.
- `soarer profile file.soar [--seconds N]` runs a release build and reports wall time, CPU
  time and peak memory of the program itself. On macOS it also records call-stack samples
  with `sample`.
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
documents the standard library. It is part of the self-hosted compiler
(`selfhost/docgen.soar`): the standard library's pages take about 0.01 s.

## Editor support

- **Language server**: `bin/soarer-lsp` speaks the Language Server Protocol over stdio and
  provides diagnostics as you type, hover with types and signatures, go to definition,
  completion (keywords, names in scope, standard library names with the module to `use`,
  members after `.`), document symbols and formatting. It works with any LSP-capable editor.
  It is `soarer lsp`, part of the self-hosted compiler (`selfhost/lsp.soar`): it starts in a
  few milliseconds and needs no Python. Each open document gets a worker, a forked copy of
  the server that analyzes that version once, publishes its diagnostics and then answers
  hover, definition, member completion and symbol requests from memory. A change replaces
  the worker. The server itself keeps only the documents' text, so its memory does not
  grow however long it runs (the checker's data has reference cycles, which reference
  counting would not free), and a crash or a hang in one analysis (killed after 20 s)
  does not stop it. At most 8 documents keep workers; others are analyzed again when
  needed. Positions count UTF-16 code units, as the protocol's default says.
- **VS Code**: `editors/vscode` contains an extension with syntax highlighting, snippets,
  indentation rules, the LSP client and a "Soarer: Run Current File" command. See its README
  to package and install it.

## Continuous integration

`.github/workflows/ci.yml` runs on every push. On macOS: both test-suite modes, the test
suite built for x86_64 and run through Rosetta, the toolchain tests (formatter, language
server, packages, headless demos, documentation examples), a formatting check, and one
benchmark pass. On Linux x86_64 and arm64 runners: a bootstrap from the seed with no
Python, both test-suite modes, the toolchain tests with the OpenGL demos on Mesa under
Xvfb, stress tests at 10x scale, and a benchmark pass.

`.github/workflows/bench.yml`, run by hand, measures the full benchmark set on an x86-64
runner and uploads the results table.

## Releases

`tools/package_release.sh OUTDIR` packs the toolchain for the machine it runs on into
`soarer-VERSION-OS-ARCH.tar.gz` (with a `.sha256` file): `bin/soarer`, `stdlib/`,
`runtime/`, `examples/`, `docs/` and the debugger helper. On macOS the compiler is a
universal binary: the arm64 compiler builds the x86_64 one and `lipo` joins them. The
script then unpacks the archive in a temporary folder and tries it as a user would, with
no `SOARER_HOME`: a program runs, a new project builds and runs, formatting works (on
Apple silicon, the x86_64 half is tried through Rosetta too).

`.github/workflows/release.yml` does this on macOS and on Linux x86_64 and arm64 when a
tag such as `v0.2.0` is pushed (after the test suite passes on each), checks that the tag
matches the compiler's version, and creates a draft GitHub release with the archives and
the matching section of `CHANGELOG.md` as notes. `install.sh` downloads the archive for
the user's system from the latest release, checks its SHA-256 and installs it in
`~/.soarer`. `.github/workflows/pages.yml` publishes the documentation website
(https://abdulrahmanzaidan.github.io/soarer/) whenever the docs change on `master`.
