# Where Soarer stands (0.2.0, 2026-12-15)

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
| Game foundations | Transforms, culling, picking, meshes and OBJ loading, a broad-phase grid, a scene graph, rigid-body physics (spheres, boxes and capsules that turn, joints, sleeping), a character controller, a fixed time step | Physics tests check resting, stacking, conservation laws, tipping, rolling, joints, ropes, springs, a ragdoll and the character on stairs, slopes and platforms; demos run headless in CI |
| Tools | `build`, `run`, `check`, `test`, `format`, `lint`, `docs`, `repl`, `lsp`, `debug`, `profile`, `bench`, and a package manager (`new`, `add`, `remove`, `update`, `publish`); a VS Code extension | The native tools must give the same results as the Python ones (formatting 459 files, linting, docs pages, REPL sessions, language-server requests) |
| Platforms | macOS (Apple silicon; x86_64 through Rosetta), Linux x86_64 and arm64 | CI on every push on all three; the Linux jobs bootstrap with no Python |
| Performance | Within a few percent of C on numeric code; behind C by 1.2x to 1.7x on allocation-heavy programs | 9 benchmarks against C, C++, Rust, Go and Python, outputs compared, on an Apple M4 ([results](benchmarks/RESULTS.md)) and on an Intel Xeon x86-64 runner ([results](benchmarks/RESULTS-x86_64.md)); every optimization kept or dropped is in [docs/performance.md](docs/performance.md) |
| Distribution | Release archives (macOS universal, Linux x86_64 and arm64), an installer with checksum checks, a draft-release workflow, a website workflow | The packing script unpacks each archive and tries it as a user would; the installer was tried on a local archive |
| Documentation | 11 guides, 18,800 words, and a generated website | Every code example in the docs is compiled and run by the tool tests |

## What it is ready for

Learning to program, small tools and scripts, simulations, game prototypes and
experiments with the engine pieces above, and people who want to read or work on a
self-hosting compiler. It is not ready for production systems, or for anything that needs
Windows, a stable language, or a library ecosystem.

## What is missing

Work that still needs doing in the code:

- **Windows.** Not started: the runtime, the build driver and the window module assume a
  Unix system. This is the largest gap for a language meant for everyone.
- **Performance of allocation-heavy code**, especially on x86-64 (`records` 1.73x and
  `trees` 1.43x C there). These have not been profiled on x86-64 yet.
- **Cycles** are not collected; programs must break them with `Weak` (documented).
- **Physics**: no continuous collision detection, no convex-hull or triangle-mesh bodies.
- **Debugging** works through lldb or gdb with a formatter for Soarer values, but has had
  little use.
- **Fuzzing** covers the JSON parser and stress programs; the compiler itself has not been
  fuzzed.

Steps that need your accounts or decisions (they are ready, and wait on you):

- **Publish the first release.** Pushing the tag `v0.2.0` builds and tests the archives on
  all three systems and creates a draft release; pressing Publish on GitHub makes it public,
  and the installer works from then on.
- **Turn on the website.** In the repository's Settings > Pages, choose "GitHub Actions";
  the website workflow then publishes the docs whenever a release is published.
- **VS Code Marketplace.** The extension packs and installs locally; publishing it needs a
  Marketplace publisher account.
- **A hosted package registry.** Packages come from a registry folder (which can be a
  shared network folder) or a local path; a public registry needs a server and someone to
  run it.
- **Users.** A language becomes dependable through people using it and reporting what
  breaks. Issues, a discussion forum and a 1.0 compatibility promise come after that.
