# Changelog

## 0.3.0 (in progress)

- Windows (x86_64): the runtime (threads, locks, processes through CreateProcessW, files
  with UTF-8 paths, Winsock, crash and stack-overflow reports, stack traces from the PDB
  of debug builds) and the compiler driver (`.exe` names, PATH with `;`, drive letters,
  USERPROFILE and TEMP, linking with LLD and the Microsoft C libraries) work on Windows.
  The compiler builds itself there from the same x86_64 seed; the test suite passes in
  debug and release builds. Release archives for Windows (`.zip`) and `install.ps1`.
- Windows: windowed programs link SDL2 from `SDL2_DIR` (the "SDL2-devel-VC" archive) and
  get `SDL2.dll` copied next to them; `-o name` gives `name.exe`; paths with `\` work on
  the command line; debug builds carry CodeView debug info in their PDB (function names
  and Soarer source lines); the VS Code extension starts `soarer lsp` itself. The
  toolchain tests (formatter, language server, VS Code extension, packages, debug info,
  freestanding objects, leak checks, fuzzers, self-hosting checks, headless SDL demos)
  run on Windows in CI.
- LLVM 22 (where `llvm.coro.end` returns `void`): a one-time probe picks the form the
  installed clang reads, in the drivers and in bootstrap.
- Physics: fast bodies are swept (`continuous`, on by default), so they cannot pass
  through thin bodies; `mesh_body` (static triangle meshes: level geometry, one-sided)
  and `hull_body` / `convex_hull` (convex shapes from points) collide with every other
  kind of body, take rays, and carry the character controller.
- `push` stores the item in place when the list has room (2-5% on six benchmarks).
- `fs.temp_dir()`: the folder for temporary files on every system.
- `.gitattributes`: text files keep `\n` line endings in a Windows checkout.
- Faster: `str(x)` of a string returns it instead of copying it (`join` of strings no
  longer copies every element: `records` 13% faster), and the runtime keeps up to 8192
  freed small blocks per size class instead of 256 (`trees` 21% faster, now faster than
  the C version on an M4; peak memory unchanged).
## 0.2.0 (2026-12-15)

- Distribution: release archives for macOS (one universal binary for arm64 and x86_64)
  and Linux (x86_64 and arm64) with `bin/soarer` and `bin/soarer-lsp`
  (`tools/package_release.sh`, which also tries each unpacked archive), an installer
  that checks SHA-256 sums (`install.sh`), a release workflow that builds and tests them
  on all three systems and drafts a GitHub release with the VS Code extension, and a
  workflow that publishes the documentation website.
- Documentation: `STATUS.md` (where the language stands and what is missing),
  `CONTRIBUTING.md`, `SECURITY.md`, issue templates; install instructions use releases;
  the platform and CI pages describe the GitHub runs.
- Physics: a character controller (`Character`): a capsule moved by collide-and-slide
  that climbs steps and walkable slopes, keeps to the ground going down, rides moving
  bodies, jumps and pushes dynamic bodies. Demo `examples/games/character_walk.soar`,
  test `character`.
- A manual benchmark workflow (`.github/workflows/bench.yml`) runs the full set on an
  x86-64 Linux runner.
- Physics: capsule bodies (`capsule_body`, `mesh_capsule`) and joints: ball joints, hinges
  with limits and motors, distance joints, ropes and springs (`add_ball_joint`,
  `add_hinge_joint`, `add_distance_joint`). New test `physics_joints` (chains, doors,
  motors, ropes, springs, a ragdoll); the demo gains a wrecking ball, logs and a gate.
- Physics bodies turn: orientation, angular velocity and inertia; box-box contacts by the
  separating axis test with up to four points per face; friction in two directions;
  forces, impulses and torques at points; rolling resistance; bodies that sleep by
  island; ray casts against turned boxes. New test `physics_rotation` (tipping, rolling,
  ramps, angular momentum).
- `Weak<T>.clear()` empties a weak reference stored in a variable, field or element. The
  scene graph uses it to detach nodes.
- New `scene` module (scene graph with weak parents) and `physics` module (spheres and
  axis-aligned boxes, impulses with restitution and friction, stacking, ray casts), and
  `FixedStep` in `time`; demo `examples/games/physics_playground.soar`.
- Game foundations: `Mat4.inverse` and `determinant`, `Transform`, `quat_euler`,
  `quat_between`, planes, view frustums for culling, `screen_ray` and `ray_triangle` for
  picking, more `AABB` helpers (std math); new `mesh` module (built-in shapes, OBJ
  loading, normals, ray picking) and `spatial` module (broad-phase grid); demo
  `examples/games/scene_picking.soar`.
- Object fields and global variables carry alias types for LLVM, so stores to list
  elements no longer force them to be reloaded (ecs_world 12% faster).
- Storing into a list element or field (`xs[i] = v`, `xs[i] += n`) no longer counts
  references to the containers on the way. New benchmark `ecs_world` (50k entities in
  std `ecs` stores, despawn/spawn churn), which this makes 2.4 times faster.
- `sort_by` sorts a private copy and passes elements to the comparison without reference
  counting: the `records` benchmark is 9% faster. The list is empty while it sorts, and
  changing it from the comparison panics. In `unsafe` code, `f(value p)` passes the value
  borrowed.
- Objects outside inheritance and traits no longer carry a method-table pointer: 8 bytes
  less per object. The `trees` benchmark uses 17.8 MB instead of 25.8 MB on macOS.
- An optional reference (`Node?`, `str?`, `[T]?`, ...) is one pointer, null when empty,
  instead of a flag and a pointer: 8 bytes instead of 16. The `trees` benchmark uses 24%
  less memory, and checking the compiler 11% less.
- On Linux ARM64 and x86-64, reference counts are plain loads and stores until the program
  starts its first thread (atomic after that): `records` 4-13% faster and `trees` about 4%
  faster on Linux ARM64. Apple ARM64 keeps atomic counts, which are cheap there. New
  benchmarks `trees` (allocation) and `records` (objects, strings, maps, sorting).
- The compiler is self-hosted. [`selfhost/soarer.soar`](selfhost/soarer.soar) is the driver
  and CLI (`build`, `run`, `check`, `test`, `new`, `add`, `remove`, `update`, `publish`).
  [`bootstrap/build.sh`](bootstrap/build.sh) builds it from a seed with clang alone, with
  no Python. Stage 1 and stage 2 are identical, and stage 2 reproduces the seed's IR.
  `bin/soarer` uses `build/soarer` when it exists. The Python compiler remains as the
  reference (`SOARER_USE_PYTHON=1`). The native compiler gives the same diagnostics, IR and
  project files as Python on every program in the repository and on fuzzed programs.
  Checking the whole compiler takes 0.20 s instead of 3.1 s; the test suite runs in about
  half the time.
- List literals of 16 or more numbers compile to a constant array and one copy instead of
  a store per item. A release build of the compiler takes 5.4 s instead of 7.0 s, and a
  debug build 4.0 s instead of 7.6 s. See [docs/performance.md](docs/performance.md),
  which also lists measured experiments that did not help.
- The language server is native: `soarer lsp` (`bin/soarer-lsp`, `selfhost/lsp.soar`),
  with the same features as before and no Python. It starts in about 3 ms instead of 50 ms
  and publishes a file's diagnostics in 3 ms instead of 90 ms. Each open document's analysis
  lives in a forked worker, so hover and definition answer from memory (3.6 ms instead of
  164 ms on a 7,000-line file) and the server's own memory does not grow. Positions count
  UTF-16 code units. New in `process`: `read_in`, and `fork`, `exit_now`, `wait_child`,
  `kill`, `pipe`, `fd_write`, `fd_read_line` and `fd_close` (POSIX).
- Comparing a string with a constant of up to 16 bytes no longer calls the runtime, and
  `push`, `pop` and similar calls on a list held in a field no longer touch its reference
  count when their arguments are simple (a push and pop loop on a field: 43% fewer
  instructions).
- Fields and list elements that are read and used at once (`me.src[i]`,
  `me.toks[p].kind == "("`, `me.items.len`) no longer touch reference counts. Checking the
  compiler retires 22% fewer instructions (127 ms instead of 159 ms).
- `soarer repl` is native too. New
  `process.write_out` (standard output without a line break) and `process.input_ended`.
- `soarer bench FILE`, `soarer debug` and `soarer profile` are native too. `profile` now
  reports the CPU time and peak memory of the program alone (the Python version also counted
  the `sample` process). New `process.measure` runs a command and reports what it used.
- `soarer docs` is part of the self-hosted compiler too, and writes the same pages.
- `soarer format` and `soarer lint` are part of the self-hosted compiler (no Python needed),
  with the same results as the Python versions: formatting every source folder takes
  0.14 s instead of 2.6 s, linting the compiler 1.3 s instead of 22 s.
- Sorting numbers uses branchless Lomuto partitioning, a ninther pivot and a check for
  lists already in order or reversed: 2M random ints 38 -> 29.5 ms, sorted 10 -> 0.5 ms,
  nearly sorted 73 -> 24 ms.
- The runtime reuses freed small objects (up to 256 bytes) per thread instead of calling
  `malloc`/`free` each time, and maps keep a slot's state in its hash: `strings_maps` runs
  13% faster.
- Large programs compile in parallel parts: debug builds as separate modules, release
  builds with ThinLTO (still reproducible). Building the compiler takes 1.3 s (debug) and
  2.0 s (release) instead of 4.0 s and 5.4 s; `bootstrap/build.sh` takes 7 s instead of 17.
- The compiler checks its own source with 201 MB instead of 300 MB, and 12% faster.
- New standard library: the `process` module (run commands, capture output, environment,
  PID, current directory, CPU count) and `fs.rename`, `fs.real_path`, `fs.modified_time`.
- `show []` and `show empty` (a value whose type is never known) are now an error instead
  of a compiler crash.
- The language is now called **Soarer** (formerly Mica): command `soarer`, files `.soar`,
  environment variables `SOARER_*`, package registry `~/.soarer/registry`.
  Slogan: *Simple by design. Fast by nature.*
- Tasks on `choices` types; structural `==` for maps and sets; `json` module.
- Generators are now LLVM stackless coroutines: about 2.6 ns per value instead of about
  2.3 µs (a thread hand-off), with no generator code left in the runtime. Generators work
  in object, shape and `choices` tasks and in block lambdas; an error inside a generator
  can be caught at the consuming loop; generators may move between threads between values.
- `Weak<T>` references, a `warning[cycle]` for strong back-reference fields, and a leak
  report that lists live objects by type (`SOARER_LEAKCHECK=1`). Optional and weak fields
  start out `empty` when a constructor does not set them.
- A line ending in `>` no longer continues onto the next line (fields typed `Future<int>`
  swallowed the next field); `>>` closing nested generic types (`[Weak<Node>]` inside
  `Future<...>`) now parses.
- `net` module: TCP connections and listeners, UDP sockets, name resolution, and an
  HTTP/1.1 client (chunked responses; no TLS). `time` module: dates, formatting,
  `Stopwatch`, durations.
- `when x is empty => stop` (or `skip`) now narrows `x` for the rest of the block, like
  `give` and `fail` already did.
- Runtime compiled with function sections and linked with dead stripping: hello world
  went from 97.7 KB to 52.6 KB.
- SIMD vector types: `f32x4`, `f64x2`, `i32x4`, `u8x16` and the other 128-bit and 64-bit
  combinations, compiled to LLVM vectors (one SSE/NEON instruction per operation).
  Lane-wise arithmetic (a plain number is used in every lane), reductions, `dot`, `fma`,
  `sqrt`, `clamp`, bounds-checked lane access and list loads/stores, and lldb support.
  About 2.7x faster than a scalar loop on `y = a*x + y`. Covered by tests, a stress test
  checked against a Python model, and the fuzzer.
- `examples/games/gpu_particles.soar`: 100k particles simulated with `f32x4` and drawn by
  OpenGL straight from the simulation's list; it checks the SIMD result against a scalar
  version and counts lit pixels read back from the GPU.
- VS Code extension: no dependencies (its own LSP client, with debounced edits). It has an
  end-to-end test against the real server, and `tools/package_vscode.py` builds the
  `.vsix` without npm. Fixed: a server path that cannot start no longer hangs restart.
- C++, Rust and Go benchmark versions next to C and Python (outputs checked against C).
  The `entities` benchmark now does the same work as the other languages (30 serial
  steps); the parallel variant moved to `benchmarks/micro/entities_parallel.soar`.
- Linux support, tested in an Ubuntu 26.04 arm64 VM (all tests, tool tests, OpenGL demos
  on Mesa, stress tests). Fixed for Linux: `_GNU_SOURCE` for `dladdr` and
  `pthread_getattr_np`, linking `-lm`/`-ldl`, unwind tables so panic stack traces are
  complete, and leak reports that name object types.
- `--target <triple>` / `SOARER_TARGET` for hosted builds for another CPU; x86_64 macOS
  and x86_64 Linux builds pass the test suite through Rosetta. Linux cross builds use LLD.
- A foreign library that is missing or built for another CPU is now reported as such
  (with the library name and a fix), not as a compiler bug.
- Fixed `examples/games/allocators.soar`: it asked the arena for 8-byte alignment for a
  20-byte shape, overflowed it and wrote through `empty` (crashed in debug builds; the
  release build only passed by luck). The tool test now checks its checksum in both modes.
- Hidden files (such as macOS `._*` metadata) are no longer picked up as tests.
- `soarer format` no longer flattens the lines after a `when` expression continued with
  `otherwise` on the next line (it had left `stdlib/json.soar` unformattable).
- `sort` on lists of numbers uses a runtime pdqsort-style routine (block partitioning
  without branches): 2.5x faster, close to `std::sort`. Map and set hashing is
  word-at-a-time, about 25% faster on map-heavy code.
- Fuzzers and stress tests (`tests/fuzz/`). Fixed what they found:
  - compiler crashes on some invalid programs
  - endless field-default construction, now a compile error
  - explicit `as Weak<T>` casts
  - JSON: control characters, surrogate pairs and strict number grammar, plus a nesting limit
  - UTF-8 `reverse`, `padLeft` and `padRight`
  - ECS stale handles
  - a string leaked by failing runtime calls

  The leak checker now releases top-level variables first, and the whole test suite is
  leak-checked.
- Faster code. List headers are marked as separate from elements, so lengths stay in
  registers (sieve about 2x, nbody about 1.8x). Also: inline `swap`; `sort` is now an
  introsort with an inlined comparison and a heapsort fallback; string concatenation
  chains build once; string builders keep short strings on the stack; integers are
  formatted without printf; `m[k] = (m.get(k) ?? d) + x` does a single lookup; faster
  `resize`. Against C (same machine, interleaved runs): fib 0.98x, sieve 1.33x,
  nbody 1.16x, sort 0.67x, strings_maps 0.91x.
- Debugger: DWARF descriptions of variables (locals, parameters, `me`, top-level) and
  types (objects, shapes, enums, optionals, tuples, lists, strings); `-g` builds use `-O0`;
  lldb formatters in `tools/lldb/soarer_lldb.py`, loaded by `soarer debug`.
- Stack overflows and invalid memory accesses report a panic with a stack trace instead of
  a bare "Segmentation fault" (handler on an alternate signal stack, one per thread).

- C calls now follow the C ABI for small types: `bool` and 8/16-bit integer arguments and
  results are marked `zeroext`/`signext`, for runtime calls, `foreign` tasks and
  `@export` tasks. Without this, a `-g` (unoptimised) build on a real x86_64 machine
  printed `not true` as `true`: the upper bits of the register were not cleared. Found by
  the first GitHub CI run (Ubuntu x86_64); Rosetta had not shown it.
- Faster release builds: bools in lists are read and written as bytes (as clang does for
  C's `bool`), so LLVM vectorises loops over them, and top-level variables that only the
  top-level code uses become locals of the main function, so LLVM keeps them in registers.
  Debug builds keep them as globals, so the debugger still sees them. sieve went from about
  1.25x C to about 1.13x C (macOS, 11 runs).
- CI: the macOS job uses `macos-latest` (the `macos-14` image is no longer offered), and
  the checkout/setup-python actions moved to versions that run on Node 24.

- The Soarer logo: at the top of the README (with a white-text variant for dark mode), on
  the documentation site (header, home page, favicon) with colours taken from the logo, and
  as the VS Code extension's icon and the icon of `.soar` files. Image files are in
  `assets/`.

- nbody now runs at the speed of C (was about 1.17x). List literals are built in place
  (one allocation, items written directly, length visible to LLVM), and `a * b + c`
  written as one float expression is a fused multiply-add on 64-bit ARM, as clang does
  for C. The rule is the same in debug and release builds, also applies to float SIMD
  vectors, and is a multiply and an add on CPUs without a guaranteed FMA (x86_64 builds).
  `soar_list_new` now panics instead of crashing when memory runs out. The particles
  demo's scalar path computes `GRAVITY * dt` once, like its SIMD path, so both round
  the same way.

- Self-hosting: the type checker's first stage is written in Soarer (`selfhost/types.soar`,
  `selfhost/loader.soar`, `selfhost/checker.soar`): loading a program's modules, collecting
  declarations, linking objects to their bases, resolving every type a declaration names,
  `choices` values, constant folding and unification. It finds the same types and reports
  the same diagnostics as the Python checker on every `.soar` file in the repository, on
  edge cases and on 3,000 mutated programs (`tests/selfhost/check_checker.py`,
  `tests/fuzz/fuzz_selfhost_checker.py`). Checking statements and expressions is next.
- Constant folding now gives exactly what the generated code computes: `fixed A = 1 << 70`
  folded to `0` (the program computes `64`), `-7.5 % 2.0` folded to `0.5` (the program computes
  `-1.5`), and dividing large integers went through floats and lost digits, which could give
  a fixed array the wrong size. Results that would overflow are left to the generated code.
- Assigning to a variable a condition narrowed (`when x != empty` then `x = 5` or `x += 5`)
  produced invalid LLVM IR or an internal compiler error; it works now.
- A `choices` value that does not fit the underlying type (`B = 256` in `choices Small: u8`,
  or `-1` in an unsigned one) was silently truncated; it is a compile error now.

- Self-hosting: the parser is written in Soarer too (`selfhost/parser.soar`). It builds the
  same syntax tree and reports the same errors, warnings, help texts and notes as the
  Python parser on every `.soar` file in the repository, on edge cases covering every
  construct and every parser error, and on thousands of mutated programs
  (`tests/selfhost/check_parser.py`, `tests/fuzz/fuzz_selfhost_parser.py`). Lexing and
  parsing a 3.7 MB source takes 415 ms against 4.1 s in Python.
- Floats print exactly like Python's `repr`: `0.00001` printed as `0.00001` instead of
  `1e-05` (the switch to scientific notation was one exponent off).
- `t.1e5` (a tuple field that is not a number) crashed the compiler; it is an error now.
- The reference states the float rule on 64-bit ARM: `a * b + c` in one expression is a
  fused multiply-add. The arithmetic fuzzer models it instead of reporting it as a bug.
- Code the code generator cannot compile (array slicing, today) is reported as a normal
  compile error at the right place; it printed a Python traceback before. An internal
  compiler error says it is a compiler bug.
- CI runs pyflakes on all Python code and fails on its findings; before, the step was never
  installed and checked nothing. Its 32 findings are fixed: unused imports and variables, a
  never-used instruction and labels emitted into the IR, and two help texts written as
  f-strings.
- Self-hosting has started: the lexer is written in Soarer (`selfhost/lexer.soar`). It
  produces the same tokens and errors as the Python lexer on every `.soar` file in the
  repository, on edge cases and on random inputs (`tests/selfhost/check_lexer.py`,
  `tests/fuzz/fuzz_selfhost_lexer.py`, both in CI). A release build lexes about 9x faster
  than the Python lexer.
- Lexer fixes found while porting: `x = ²` crashed the compiler (number literals now use
  ASCII digits only); `\x` and `\u{}` escapes accepted other scripts' digits, spaces and
  signs as hex digits; `\u{}` accepted surrogates. The reference now states the lexical
  rules, and no longer shows `2.5f32`, which was never valid (`2.5 as f32` is).
- Formatter: a line continuing an expression inside brackets, such as `or x == 2)`, kept
  its hanging indent instead of moving to the block's indentation, and a closing bracket
  on its own line lines up with its statement.

## 0.1.0 (unreleased, 2026-12-13)

First working version.

- Compiler: lexer, parser, type checker with inference and generics, LLVM IR backend
  (debug and release builds), diagnostics with fix suggestions.
- Language: all mandatory keywords; objects, shapes, choices, traits, optionals, unions,
  pattern matching, errors and panics, defer, lambdas, generics, operator overloading,
  safe pointers and `unsafe` manual memory, C interop, parallel loops, spawn/wait, channels.
- Runtime: atomic reference counting, collections, threads, stack traces.
- Standard library: prelude, math, window (SDL2), gl (OpenGL), ecs, memory (Arena, Pool).
- Toolchain: build, run, check, test, bench, format, lint, debug, profile, new, add,
  remove, update, publish, docs, repl; language server; VS Code extension; CI workflow.
- Demos: Comet Garden (2D game), 3D renderer, ECS swarm, allocators, OpenGL interop.
- Benchmarks against C and Python with measured results.
