<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.png">
    <img src="assets/logo.png" alt="Soarer" width="260">
  </picture>
</p>

<p align="center"><em>Simple by design. Fast by nature.</em></p>

Soarer is a statically typed, compiled, general-purpose programming language with
beginner-friendly English keywords and native performance. Programs compile through
LLVM to native executables; memory is managed by deterministic reference counting
(no garbage-collector pauses), and low-level control (pointers, manual allocation,
C interop) is available behind an explicit `unsafe` opt-in.

```soarer
use window
use math

object Ball
    x: float = 400.0
    y: float = 300.0
    vx: float = 180.0

    task update(dt: float)
        x += vx * dt
        when x < 10.0 or x > 790.0
            vx = -vx
        end
    end
end

ball = Ball()
win = Window("Bounce", 800, 600)
loop while win.is_open()
    win.poll()
    ball.update(win.dt)
    win.clear(rgb(20, 22, 30))
    win.fill_circle(ball.x, ball.y, 10.0, rgb(250, 200, 80))
    win.present()
end
```

> **Status: experimental (0.1.0).** Soarer is a working language with a native compiler,
> runtime, standard library, tooling, tests and demos, but it is young and not
> production-ready. See [CHECKLIST.md](CHECKLIST.md) for what is implemented,
> tested and documented, and the known gaps.

## Quick start

Requirements: macOS or Linux (x86_64 or arm64), clang, and SDL2 for windowed programs
(`brew install sdl2` or `apt-get install libsdl2-dev`). Windows is not supported yet.
Python 3.11+ is needed only for the original compiler and for the commands that exist
only there so far (`format`, `lint`, `lsp`, `docs`, `repl`, `bench`, `profile`).

```bash
git clone https://github.com/AbdulrahmanZaidan/soarer && cd soarer
```

Build the compiler, which is written in Soarer, from its seed with clang (about 7 s on an Apple M4):

```bash
bootstrap/build.sh
```

```bash
export PATH="$PWD/bin:$PATH"
```

```bash
soarer run examples/hello.soar
```

```bash
soarer new mygame && cd mygame && soarer run
```

## What's in the box

| Part | Where |
|---|---|
| Compiler (lexer, parser, type checker, LLVM IR code generator) | [compiler/soarer](compiler/soarer) |
| Runtime (reference counting, strings, collections, threads, panics, I/O) | [runtime](runtime) |
| Standard library (prelude, math, fs, json, net, time, window, gl, ecs, memory) | [stdlib](stdlib) |
| `soarer` CLI: build, run, check, test, bench, format, lint, debug, profile, new, add, remove, update, publish, docs, repl | [compiler/soarer/cli.py](compiler/soarer/cli.py) |
| Language server and VS Code extension | [selfhost/lsp.soar](selfhost/lsp.soar) (reference: [compiler/soarer/lsp.py](compiler/soarer/lsp.py)), [editors/vscode](editors/vscode) |
| Tests (compiler suite, diagnostics, panics, toolchain) | [tests](tests) |
| Game-development demos (2D game, 3D renderer, ECS swarm, allocators, OpenGL interop) | [examples/games](examples/games) |
| Freestanding builds for kernels and microcontrollers | [examples/freestanding](examples/freestanding) |
| Benchmarks against C, C++, Rust, Go and Python, with measured results | [benchmarks](benchmarks) |
| The compiler written in Soarer: it builds itself from a seed (stages 1 and 2 identical) and gives the same results as the original Python compiler | [selfhost](selfhost) |
| Documentation and website | [docs](docs), [website](website) |

## Documentation

- [Getting started](docs/getting-started.md)
- [Language reference](docs/reference.md)
- [Keyword reference](docs/keywords.md)
- [Memory model and safety](docs/memory.md)
- [Performance log: measured optimizations, kept and not kept](docs/performance.md)
- [Concurrency](docs/concurrency.md)
- [Standard library](docs/stdlib.md)
- [Game development with Soarer](docs/gamedev.md)
- [Toolchain and packages](docs/tooling.md)
- [Grammar](docs/grammar.md)
- [Design decisions](docs/design.md)
- [Implementation checklist](CHECKLIST.md) and [project state](STATE.md)

## License

MIT, see [LICENSE](LICENSE).
