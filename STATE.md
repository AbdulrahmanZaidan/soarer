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
- `editors/vscode/`, `tools/lldb/`, `website/`, `benchmarks/` (Soarer, C, C++, Python).

## Next actions (in priority order)

Done since the last list: VS Code extension packaged (`tools/package_vscode.py`), generators
as LLVM coroutines (also in objects and lambdas), `net` and `time` modules, DWARF variables
and types with lldb formatters, fuzzers and stress tests, SIMD vector types.

1. Test on Linux and x86-64 (paths in `driver.LIB_FLAGS`, `dladdr`, the OpenGL library
   name, SSE2 lowering of vector types) and run the CI workflow on GitHub. Needs a Linux
   machine or container, which needs the user's approval to download.
2. Rust and Go benchmark versions (toolchains not installed; installing needs approval).
3. Try the VS Code extension inside VS Code itself (tested only against a stand-in API).
4. Wider SIMD: 256-bit types where AVX2 is available, lane masks/select, conversions
   between vector types (`f32x4` to `i32x4`).
5. A live lldb session test (needs debugger permission on macOS); list/optional formatters.
6. Freestanding: run the thumbv7em object on a real board or QEMU; fixed-capacity
   collections that work without a heap.
7. Start the self-hosted compiler: port the lexer to Soarer first.

## Known limitations

See [CHECKLIST.md](CHECKLIST.md) entries marked Not started / In progress, and
"Not yet supported" in [docs/reference.md](docs/reference.md).
