# Project state (for resuming work)

Last updated: 2026-12-13.

## How to verify everything still works

```bash
bin/soarer test
```

```bash
bin/soarer test --release
```

```bash
tests/tools/run_tools_tests.sh
```

```bash
python3 tests/tools/check_docs.py
```

Expected: 50 passed in both modes; "all tool tests passed"; all doc examples ok.

## Environment notes

- `SOARER_LEAKCHECK=1 soarer run file.soar` reports reference-counted objects still alive at
  exit (objects held by top-level variables are counted too; wrap code in a task to get
  an exact leak count). The macOS `leaks` tool can hang on some systems; use `SOARER_LEAKCHECK` instead.

- Compiler runs on Python 3.11+ (developed with 3.13); needs clang and, for windows, SDL2 in
  `/opt/homebrew`.
- Headless window runs: `SDL_VIDEODRIVER=dummy SDL_RENDER_DRIVER=software SOARER_FRAMES=N
  SOARER_SCREENSHOT=out.bmp`. The SDL "offscreen" driver does not work (needs GL).
- The first launch of any new binary on macOS costs 0.2 to 0.5 s (security scan): benchmark
  with a warm-up run, as `benchmarks/run.py` does.
- Runtime objects are cached in `~/.cache/soarer`; delete it after changing `runtime/`
  (the cache key includes the source hash, so this is only needed if in doubt).

## Layout

- `compiler/soarer/`: lexer, parser, syntax (AST), typesys, symbols, checker, layout,
  codegen (LLVM IR), driver, cli, testrunner, fmt, lsp, repl, docgen, project (packages).
- `runtime/`: `soar_rt.c/.h` (RC, strings, collections, panics, threads), `soar_sys.c`.
- `stdlib/`: prelude, math, fs, json, net, time, window, gl, ecs, memory.
- `tests/`: `run/` (programs with expected output), `fail/` (expected errors), `tools/`
  (CLI, LSP, debugger, demos, docs), `fuzz/` (fuzzers and stress tests).
- `editors/vscode/`, `tools/lldb/`, `website/`, `benchmarks/` (Soarer, C, C++, Rust, Go, Python).

## Next actions (in priority order)

Done since the last list: Linux (arm64 VM, every test and tool test), x86_64 through
Rosetta on macOS and Linux (`--target`, `SOARER_TARGET`), Rust and Go benchmark versions,
Linux CI jobs (written, not yet run on GitHub).

1. Keep the GitHub CI green (github.com/AbdulrahmanZaidan/soarer): Linux x86_64 and arm64
   run there; check the macOS job on `macos-latest`.
2. nbody now matches C (1.01x) and is about 1.25x Rust (Rust uses a fixed-size array).
   sieve is about 1.11x C: the inner marking loop keeps a bounds check C does not have.
   Self-hosting is done: `bootstrap/build.sh` builds `build/soarer` from the seed with clang
   (stages 1 and 2 identical), and `bin/soarer` uses it for build, run, check, test and the
   project commands. After changing `selfhost/`, run `tools/update_seed.sh` so the seed stays
   current. Every command is native, the language server included (`soarer lsp`). Still
   Python: the cross-language benchmark suite (benchmarks/run.py, which `soarer bench`
   without a file runs) and the test harnesses.
3. Try the VS Code extension inside VS Code itself (tested only against a stand-in API).
4. Wider SIMD: 256-bit types where AVX2 is available, lane masks/select, conversions
   between vector types (`f32x4` to `i32x4`).
5. A live lldb session test (needs debugger permission on macOS); list/optional formatters.
6. Freestanding: run the thumbv7em object on a real board or QEMU; fixed-capacity
   collections that work without a heap.
7. Windows support.
8. Performance: fewer reference-count operations (escape analysis, borrowing of
   arguments), realistic memory-heavy benchmarks.

## Linux test VM

`limactl start soarer-linux` (Ubuntu 26.04 arm64, Rosetta enabled, no host folders mounted).
Copy the project in with tar (`COPYFILE_DISABLE=1` so macOS adds no `._*` files), then run
`bin/soarer test` and `xvfb-run -a -s "-screen 0 1280x800x24" tests/tools/run_tools_tests.sh`.
x86_64 Linux: `SOARER_TARGET=x86_64-linux-gnu` with `LD_LIBRARY_PATH=/usr/x86_64-linux-gnu/lib`.

## Known limitations

See [CHECKLIST.md](CHECKLIST.md) entries marked Not started / In progress, and
"Not yet supported" in [docs/reference.md](docs/reference.md).
