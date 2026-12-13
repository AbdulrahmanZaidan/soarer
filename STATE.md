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

## Next actions (in priority order)

1. Test on Linux (paths in `driver.LIB_FLAGS`, `dladdr`, OpenGL library name) and run the
   CI workflow on GitHub; package the VS Code extension.
2. Generators inside objects and lambdas; optionally lower simple generators to a state
   machine (today each step is a thread hand-off, about 2 µs).
3. Networking (TCP sockets) and time/date in the standard library.
4. DWARF variable info (`DILocalVariable`, type descriptions) so lldb can print Soarer values.
5. Freestanding: run the thumbv7em object on a real board or QEMU; fixed-capacity
   collections that work without a heap.
6. Start the self-hosted compiler: port the lexer to Soarer first (the `json` module shows the
   string-processing style that works well today).

## Known limitations

See [CHECKLIST.md](CHECKLIST.md) entries marked Not started / In progress, and
"Not yet supported" in [docs/reference.md](docs/reference.md).
