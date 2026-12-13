# Project state (for resuming work)

Last updated: 2026-12-13.

## How to verify everything still works

```bash
bin/mica test
```

```bash
bin/mica test --release
```

```bash
tests/tools/run_tools_tests.sh
```

```bash
python3 tests/tools/check_docs.py
```

Expected: 29 passed in both modes; "all tool tests passed"; all doc examples ok.

## Environment notes

- Compiler runs on Python 3.11+ (developed with 3.13); needs clang and, for windows, SDL2 in
  `/opt/homebrew`.
- Headless window runs: `SDL_VIDEODRIVER=dummy SDL_RENDER_DRIVER=software MICA_FRAMES=N
  MICA_SCREENSHOT=out.bmp`. The SDL "offscreen" driver does not work (needs GL).
- The first launch of any new binary on macOS costs 0.2 to 0.5 s (security scan): benchmark
  with a warm-up run, as `benchmarks/run.py` does.
- Runtime objects are cached in `~/.cache/mica`; delete it after changing `runtime/`
  (the cache key includes the source hash, so this is only needed if in doubt).

## Layout

- `compiler/mica/`: lexer, parser, syntax (AST), typesys, symbols, checker, layout,
  codegen (LLVM IR), driver, cli, testrunner, fmt, lsp, repl, docgen, project (packages).
- `runtime/`: `mica_rt.c/.h` (RC, strings, collections, panics, threads), `mica_sys.c`.
- `stdlib/`: prelude, math, window, gl, ecs, memory.

## Next actions (in priority order)

1. Generators: lower `yield` to a thread plus a bounded channel (or a state machine),
   with the consumer able to stop early; remove the "not supported" error.
2. `wait [futures]` returning a list of results.
3. DWARF line tables (`!DILocation`) so `mica debug` can step by source line.
4. Standard library: file system (`read_file`, `write_file`, directory listing), JSON.
5. Test on Linux (paths in `driver.LIB_FLAGS`, `dladdr`, OpenGL library name).
6. Freestanding mode: `--freestanding` flag, runtime subset without threads/I/O.
7. Start the self-hosted compiler: port the lexer to Mica first.
8. Package the VS Code extension and run the CI workflow on GitHub.

## Known limitations

See [CHECKLIST.md](CHECKLIST.md) entries marked Not started / In progress, and
"Not yet supported" in [docs/reference.md](docs/reference.md).
