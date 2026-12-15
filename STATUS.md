# Where Soarer stands (0.3.0, 2026-12-15)

Soarer is an experimental language. It works, it is tested, and it is fast, but it is
young: nobody outside this project has used it yet, the language can still change, and
there is no promise of compatibility between versions. This page says what is solid, how
that is checked, and what is still missing before it could be a language people rely on.

## What works, and how it is checked

| Area | State | How it is checked |
|---|---|---|
| Compiler | Native, written in Soarer (23,500 lines), compiles itself through LLVM; the original Python compiler (16,300 lines) is kept as a reference | The compiler rebuilds itself from a seed in three stages and stages 1 and 2 must be byte-identical; both compilers must generate identical IR for 176 files (17,600 functions) |
| Language | Static types with inference, objects, inheritance, traits, optionals, pattern-style `when`, closures, `attempt`/`recover`, threads and `parallel each`, `unsafe` pointers and C interop | 75 test programs (39 that run, 26 that must fail with a given diagnostic, 8 that must panic), each in debug, release, through the Python compiler and built for x86_64 |
| Memory | Deterministic reference counting, `Weak<T>` for cycles, no garbage-collector pauses | A leak check (`SOARER_LEAKCHECK`) over every run test; stress tests at 10x scale on Linux |
| Standard library | 15 modules, 5,400 lines: prelude, math, fs, json, net, time, process, window (SDL2), gl, ecs, memory, mesh, spatial, scene, physics | Run tests, documentation examples compiled and run, headless demos with screenshots |
| Game foundations | Transforms, culling, picking, meshes and OBJ loading, a broad-phase grid, a scene graph, rigid-body physics (spheres, boxes, capsules and convex hulls that turn; static triangle meshes; swept fast bodies; joints, sleeping), a character controller, a fixed time step | Physics tests check resting, stacking, conservation laws, tipping, rolling, joints, ropes, springs, a ragdoll, fast bodies against thin walls, hulls and meshes, and the character on stairs, slopes, platforms and meshes; demos run headless in CI |
| Tools | `build`, `run`, `check`, `test`, `format`, `lint`, `docs`, `repl`, `lsp`, `debug`, `profile`, `bench`, and a package manager (`new`, `add`, `remove`, `update`, `publish`); a VS Code extension | The native tools must give the same results as the Python ones (formatting 459 files, linting, docs pages, REPL sessions, language-server requests) |
| Platforms | macOS (Apple silicon; x86_64 through Rosetta), Linux x86_64 and arm64, Windows x86_64 and arm64 | CI on every push on all six; the Linux and Windows jobs bootstrap from the seed with no Python. On Windows the test suite (debug and release), stress tests, and the toolchain tests (formatter, language server, VS Code extension, packages, PDB debug info, freestanding objects, leak checks, fuzzers) pass; headless SDL2 demos run on Windows x86_64 (SDL2 has no arm64 build for Visual C++ to test with) |
| Performance | On an Apple M4: within a few percent of C on numeric code; faster than the C versions of `sort`, `strings_maps` and `trees`; behind C by 1.1x to 1.5x on `entities`, `records` and `ecs_world`. Not faster than C in general: both go through LLVM | 9 benchmarks against C, C++, Rust, Go and Python, outputs compared, on an Apple M4 ([results](benchmarks/RESULTS.md)) and on an x86-64 runner ([results](benchmarks/RESULTS-x86_64.md)); every optimization kept or dropped is in [docs/performance.md](docs/performance.md) |
| Distribution | Release archives (macOS universal, Linux x86_64 and arm64, Windows x86_64 and arm64), installers with checksum checks (`install.sh`, `install.ps1`), a draft-release workflow, a website workflow | The packing script unpacks each archive and tries it as a user would; CI installs the Windows archive with `install.ps1` and runs a program |
| Documentation | 11 guides, 18,800 words, and a generated website | Every code example in the docs is compiled and run by the tool tests |

## What it is ready for

Learning to program, small tools and scripts, simulations, game prototypes and
experiments with the engine pieces above, and people who want to read or work on a
self-hosting compiler. It is not ready for production systems, or for anything that needs
a stable language or a library ecosystem.

## What is missing

Work that still needs doing in the code:

- **Windows, the rest.** Not yet tested on Windows: OpenGL programs (CI has no GPU or
  software OpenGL there), and debugging in a debugger (the PDB is checked for names and
  source lines, but no session is run). The self-hosting comparisons with the Python
  reference compiler run on macOS and Linux only.
- **Cycles** are not collected (see [docs/performance.md](docs/performance.md) for why);
  programs break them with `Weak`, and debug builds name the types of leaked objects.
- **Performance of allocation-heavy code**: `ecs_world` is 1.5x C on the M4 (loads
  repeated after bounds checks), and on x86-64 `records` is 1.67x and `ecs_world` 1.27x C
  (measured 2026-12-15); `records` has not been profiled on an x86-64 machine.
- **Debugging** works through lldb or gdb with a formatter for Soarer values, but has had
  little use.
- **Fuzzing** covers the JSON parser and stress programs; the compiler itself has not been
  fuzzed.

Steps that need your accounts or decisions (they are ready, and wait on you):

- **Publish a release.** The tags `v0.2.0` and `v0.3.0` are pushed: each builds and tests
  the archives on every system and creates a draft release; pressing Publish on GitHub
  makes it public, and the installer works from then on.
- **Turn on the website.** In the repository's Settings > Pages, choose "GitHub Actions";
  the website workflow then publishes the docs whenever a release is published.
- **VS Code Marketplace.** The extension packs and installs locally; publishing it needs a
  Marketplace publisher account.
- **A hosted package registry.** Packages come from a registry folder (which can be a
  shared network folder) or a local path; a public registry needs a server and someone to
  run it.
- **Users.** A language becomes dependable through people using it and reporting what
  breaks. Issues, a discussion forum and a 1.0 compatibility promise come after that.
