# Contributing to Soarer

Thank you for trying Soarer. Bug reports, small programs that break the compiler, and
fixes are all welcome.

## Reporting a problem

Open an issue with the smallest program that shows it, what you expected, what happened
(the full message), `soarer --version`, and your system (macOS, Linux or Windows, and the
CPU). A compiler crash or wrong output is always a bug, even for a strange program.

## Working on Soarer

```bash
git clone https://github.com/AbdulrahmanZaidan/soarer && cd soarer
bootstrap/build.sh           # builds build/soarer from the seed with clang
export PATH="$PWD/bin:$PATH"
```

The compiler is written in Soarer (`selfhost/`). The original compiler in Python
(`compiler/soarer`, Python 3.11+) is the reference: both must generate the same LLVM IR,
so a change to one usually needs the same change in the other.

Before sending a change, run:

```bash
bin/soarer test
bin/soarer test --release
SOARER_USE_PYTHON=1 bin/soarer test
python3 tests/selfhost/check_codegen.py
python3 tests/fuzz/stress.py
tests/tools/run_tools_tests.sh
build/soarer format --check stdlib tests/run examples/games selfhost
```

CI runs the same on macOS, Linux and Windows (x86_64 and arm64). On Windows, use Git Bash
with LLVM's clang; the self-hosting comparisons with the Python compiler run on macOS and
Linux only.

- **A new feature or fix** comes with a test: a program in `tests/run` with its expected
  output (`.out`), or in `tests/fail` for a diagnostic, or `tests/panic` for a runtime error.
- **A change to the compiler's source** changes the seed: run `bootstrap/build.sh`, then
  `tools/update_seed.sh`, then `bootstrap/build.sh` again, which must say the seed is
  current, and commit the new `bootstrap/*.ll.gz`.
- **An optimization** needs a measurement: run `python3 benchmarks/run.py` before and
  after, and record the result in `docs/performance.md`, including optimizations that did
  not help. Benchmark numbers are never estimated.
- **Documentation** examples are compiled and run by the tool tests, so they must work.
- Keep the language simple: a feature that needs a long explanation is probably not one
  for Soarer.

## Useful to know

- `SOARER_LEAKCHECK=1 soarer run file.soar` reports reference-counted objects still alive
  at exit (objects held by top-level variables count too; put the code in a task for an
  exact count).
- Windowed programs run without a screen with `SDL_VIDEODRIVER=dummy
  SDL_RENDER_DRIVER=software SOARER_FRAMES=N SOARER_SCREENSHOT=out.bmp`.
- The compiled runtime is cached in `~/.cache/soarer`; the cache key includes the runtime's
  source, so deleting it is only needed if in doubt.
- The first run of a new binary on macOS costs 0.2 to 0.5 s (a security scan): benchmark
  with a warm-up run, as `benchmarks/run.py` does.

## Layout

| Folder | What is in it |
|---|---|
| `selfhost/` | the compiler, written in Soarer |
| `compiler/soarer/` | the reference compiler in Python |
| `runtime/` | the C runtime: reference counting, strings, collections, threads, panics |
| `stdlib/` | the standard library |
| `bootstrap/` | the seed (the compiler's LLVM IR) and the script that builds from it |
| `tests/` | `run/` programs with expected output, `fail/` expected errors, `panic/` runtime errors, `runtime/` C tests, `tools/`, `fuzz/`, `selfhost/` |
| `docs/` | the guides and reference, published as the website |
| `examples/` | small programs and game demos |
| `benchmarks/` | the same programs in Soarer, C, C++, Rust, Go and Python, and the results |
| `editors/vscode/` | the VS Code extension |
| `tools/` | release packing, the seed update, the debugger formatter |
| `website/` | the website builder |

By contributing you agree that your contribution is licensed under the MIT license (see
[LICENSE](LICENSE)).
