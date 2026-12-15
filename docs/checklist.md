# Implementation checklist

Status meanings:
**Not started** · **In progress** · **Implemented** (works, no automated test) ·
**Tested** (covered by automated tests) · **Documented** (tested and documented) ·
**Verified** (documented, and checked end to end on real hardware or by an external tool,
e.g. leak checker, GPU read-back, benchmark comparison against C).

Last updated: 2026-12-15.

## Compiler

| Item | Status | Notes |
|---|---|---|
| Lexer (numbers, strings, interpolation, raw/multi-line strings, comments) | Documented | |
| Parser (all statements and expressions, error recovery) | Documented | `docs/grammar.md` |
| Type checker: inference, generics, constraints, unions, optionals, narrowing | Documented | |
| Objects, inheritance, dynamic dispatch, traits with defaults | Documented | |
| Shapes, operator overloading, `text()` | Documented | |
| Tasks on `choices` types | Documented | `tests/run/choices_tasks.soar` |
| Structural `==` for lists, maps, sets, tuples, shapes, choices | Documented | |
| SIMD vector types (`f32x4`, `i32x4`, `u8x16`, ... up to 128 bits) | Verified | LLVM vectors (NEON `fmul.4s`/`fmla.4s` confirmed in output); lane-wise ops, reductions, loads/stores, lane access; `tests/run/simd.soar`, 4 `tests/fail/simd_*`; stress test vs a Python model (500k random ops, exact); DWARF vector types in lldb. x86_64: SIMD test and stress test pass built for x86_64 (SSE `mulps`/`addps` in output), run through Rosetta, not on Intel/AMD hardware |
| Reference cycles: `Weak<T>`, cycle warning, leak report by type | Documented | `tests/run/weak_refs.soar`; tool tests check 0 leaks and the cycle report |
| Crash handler (stack overflow, bad memory access) | Documented | `tests/panic/stack_overflow.soar` |
| Choices with payloads, exhaustive match | Documented | |
| Error handling: `fail`, `attempt`/`recover`, `defer`, inferred fallibility | Documented | |
| Panics with source location and stack trace | Documented | `tests/panic` |
| Diagnostics with fix suggestions (did-you-mean, missing `use`, unclosed block) | Documented | `tests/fail` |
| Data-race checking for `parallel` | Documented | |
| Escape checking for safe pointers | Documented | |
| LLVM IR code generation (debug and release) | Verified | outputs match C versions of the benchmarks |
| Mandatory keyword set (all 39) | Documented | `docs/keywords.md`, each keyword has a compiled example |
| `ask ... into name: type` | Documented | `tests/run/ask.soar` |
| Array slicing `xs[a..b]` | Documented | |
| Generators (`yield`) | Documented | LLVM stackless coroutines, ~2.6 ns per value; in objects, shapes, choices and lambdas; errors catchable at the loop; `tests/run/generators*.soar`; leak count 0 |
| `wait` on a list of futures | Documented | `tests/run/wait_all.soar` |
| Source-level debug info (DWARF line tables) | Tested | `soarer build -g`; line table verified with `dwarfdump`/`atos`; no variable info yet |
| Freestanding / no-runtime mode | Verified | object with no undefined symbols, linked into a C host; cross-compiled for aarch64, x86-64, thumbv7em (not run on real boards) |
| Self-hosting compiler | Verified | the whole compiler is written in Soarer (`selfhost/`) and builds itself from a seed with clang alone (`bootstrap/build.sh`; stages 1 and 2 identical, stage 2 reproduces the seed), on macOS ARM64 and x86-64 (Rosetta), and in CI on Linux; the native compiler gives the same diagnostics, LLVM IR and project files as the Python compiler on every repository program and on mutated programs (`tests/selfhost/check_native.py`, `tests/fuzz/fuzz_native_driver.py`); `format`, `lint`, `docs`, `repl`, `bench`, `debug` and `profile` are native too (same results as Python, `tests/selfhost/check_format.py`), and so is the language server (`soarer lsp`, `tests/selfhost/check_lsp.py`) |

## Runtime

| Item | Status | Notes |
|---|---|---|
| Atomic reference counting, deterministic `drop()` | Verified | macOS `leaks --atExit`: 0 leaks on the run tests; `SOARER_LEAKCHECK=1` counts live objects |
| Strings, lists, maps, sets, channels, futures | Documented | |
| Thread pool for parallel loops, spawn/wait | Documented | |
| Mutex and Atomic | Documented | |
| Cycle collection | Not started | by design; documented |

## Standard library

| Item | Status | Notes |
|---|---|---|
| Prelude (collections helpers, sorting, search, I/O, env, random) | Documented | `tests/run/prelude.soar` |
| `math` (vectors, quaternions, matrices, colors, collisions) | Documented | `tests/run/mathlib.soar` |
| `window` (SDL2 window, input, 2D drawing, text, screenshots) | Verified | headless screenshots inspected; runs in toolchain tests |
| `gl` (OpenGL context and functions) | Verified | GPU read-back check on Apple M4 |
| `ecs` (generational entities, sparse-set stores) | Documented | `tests/run/ecs_memory.soar` |
| `memory` (Arena, Pool) | Documented | `tests/run/ecs_memory.soar` |
| File system (`fs`) | Documented | `tests/run/filesystem.soar` |
| JSON (`json`, written in Soarer) | Documented | `tests/run/json_module.soar` |
| Networking (`net`: TCP, UDP, DNS, HTTP/1.1 client) | Documented | `tests/run/net_local.soar` (loopback only); no TLS |
| Time and dates (`time`) | Documented | `tests/run/time_module.soar` |

## Toolchain

| Item | Status | Notes |
|---|---|---|
| `build`, `run`, `check` | Documented | |
| `test` (parallel, .out/.in, expect-error/panic, debug-only) | Documented | |
| `format` | Documented | golden test, idempotent |
| `lint` | Documented | |
| `new` | Documented | toolchain tests |
| `add`, `remove`, `update`, `publish`, lock file with checksums | Documented | toolchain tests |
| `bench` | Documented | |
| `profile` | Documented | tried manually |
| `debug` | Implemented | DWARF lines, variables (locals, params, `me`, globals) and types; lldb formatters for str/lists/optionals. Verified statically (lldb `image lookup`, `target variable`, str formatter on literals); a live session and the list/optional formatters are untested here (macOS debugger permission) |
| `docs` | Documented | |
| `repl` | Documented | tried manually |
| Language server (diagnostics, hover, definition, completion, symbols, formatting) | Tested | Native (`soarer lsp`, `selfhost/lsp.soar`), with one forked worker per open document. `tests/tools/lsp_smoke.py`, and `tests/selfhost/check_lsp.py` compares every reply with the Python server's on the repository's programs |
| VS Code extension (grammar, snippets, LSP client) | Tested | No dependencies (built-in LSP client). `editors/vscode/test/extension.test.js` drives the real extension against the real soarer-lsp, using a stand-in `vscode` module: diagnostics, hover, definition, completion, formatting, symbols, run command, restart, bad server path, shutdown. Packaged as a 9 KB .vsix by `tools/package_vscode.py --check`. Not run inside VS Code itself (not installed here) |
| CI workflow | Verified | runs on every push: macOS, Linux x86_64, Linux arm64 |
| Release archives and installer | Implemented | `tools/package_release.sh` (tries the unpacked archive), `install.sh`, `.github/workflows/release.yml` (draft releases); no release published yet |
| Hosted package registry | Not started | the registry is a directory |

## Game-development foundations

| Item | Status | Notes |
|---|---|---|
| Native window with input | Verified | |
| Playable 2D game (Comet Garden) | Verified | autopilot reaches game over; screenshots inspected |
| 3D rendering demo | Verified | screenshot inspected |
| ECS | Verified | 20k entity swarm runs with parallel physics |
| Multithreaded simulation | Verified | swarm and entities benchmark |
| Allocator demo | Verified | |
| Large-entity benchmark | Verified | 1M entities, `benchmarks/RESULTS.md` |
| GPU interop | Verified | OpenGL with zero-copy upload and read-back |
| GPU particles demo (SIMD simulation, GPU draw) | Verified | `examples/games/gpu_particles.soar`: SIMD result equals scalar exactly; lit pixels counted from GPU read-back; in tool tests |

## Documentation and project

| Item | Status | Notes |
|---|---|---|
| README, getting started, reference, keywords, memory, concurrency, game dev, tooling, grammar, design | Verified | every `soarer` example compiled and run by `tests/tools/check_docs.py` |
| Documentation website | Tested | `website/build.py`; search, dark mode, highlighting checked in a browser |
| Benchmarks against C, C++, Rust, Go and Python | Verified | `benchmarks/RESULTS.md` (measured, median of 11, compiled programs' runs interleaved; load average recorded); x86-64 Linux: `benchmarks/RESULTS-x86_64.md` |
| Optimisations: list TBAA, inline swap, introsort, string builder fusion, single-lookup map update, fast resize | Tested | benchmark outputs match C; `tests/run/sorting.soar` (incl. McIlroy adversary forcing the heapsort fallback); full suite in debug, release and -g |
| Fuzzing: compiler front end, arithmetic, strings, JSON | Verified | `tests/fuzz/` (crashes, hangs and invalid IR; differential against Python models); bugs found were fixed with regression tests |
| Stress tests: ECS, memory/weak refs, concurrency, allocators, generators | Verified | `tests/fuzz/stress.py`, debug and release, exact results, zero leaks; also run at 20x scale |
| Leak check over the whole test suite | Verified | top-level variables released before the report; all `tests/run` programs end with 0 live objects |
| C++ benchmark versions | Verified | `benchmarks/cpp/` (std::vector, std::sort, std::unordered_map, std::string), outputs match C; in `benchmarks/RESULTS.md` |
| Rust and Go benchmark versions | Verified | `benchmarks/rust/` (std only: `Vec`, `sort_unstable`, `HashMap`) and `benchmarks/go/` (slices, `slices.Sort`, `map`); outputs match C; in `benchmarks/RESULTS.md` |
| Linux support (x86_64, arm64) | Tested | CI on every push on GitHub's Ubuntu runners (x86_64 and arm64): bootstrap from the seed with no Python, the test suite in both modes, stress tests, the toolchain tests (OpenGL demos on Mesa, the VS Code extension, debug info with gdb or lldb). Benchmarks on x86-64 in `benchmarks/RESULTS-x86_64.md` |
| x86_64 (`--target`, `SOARER_TARGET`) | Tested | macOS x86_64 and Linux x86_64 builds pass the test suite and stress tests through Rosetta; example outputs identical to arm64. Not run on Intel/AMD hardware |
| Linux CI jobs (x86_64 and arm64 runners) | Verified | `.github/workflows/ci.yml`, passing on GitHub |
| Benchmarks on x86-64 | Verified | `benchmarks/RESULTS-x86_64.md`, GitHub runner (Intel Xeon) |
| Windows support (x86_64, arm64) | Tested | runtime and driver ported; CI on both: bootstrap, test suite in both modes, stress tests, toolchain tests (language server, VS Code extension, packages, PDB debug info, freestanding, leak checks, fuzzers), packing and `install.ps1`; SDL2 demos on x86_64. OpenGL and an interactive debugger session not tested on Windows |
| Version control with meaningful commits | Verified | |
