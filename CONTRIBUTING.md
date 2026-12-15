# Contributing to Soarer

Thank you for trying Soarer. Bug reports, small programs that break the compiler, and
fixes are all welcome.

## Reporting a problem

Open an issue with the smallest program that shows it, what you expected, what happened
(the full message), `soarer --version`, and your system (macOS or Linux, CPU). A compiler
crash or wrong output is always a bug, even for a strange program.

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

CI runs the same on macOS and Linux (x86_64 and arm64).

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

By contributing you agree that your contribution is licensed under the MIT license (see
[LICENSE](LICENSE)).
