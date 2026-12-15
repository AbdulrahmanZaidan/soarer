<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.png">
    <img src="assets/logo.png" alt="Soarer" width="260">
  </picture>
</p>

<p align="center"><em>Simple by design. Fast by nature.</em></p>

<p align="center">
  <a href="https://abdulrahmanzaidan.github.io/soarer/">Website</a> ·
  <a href="docs/getting-started.md">Getting started</a> ·
  <a href="docs/reference.md">Language reference</a> ·
  <a href="https://github.com/AbdulrahmanZaidan/soarer/releases/latest">Download</a>
</p>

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

> **Status: experimental (0.3.0).** Soarer is a working language with a native compiler,
> runtime, standard library, tooling, tests and demos, but it is young and not
> production-ready. See [STATUS.md](STATUS.md) for an honest account of where it stands
> and what is missing, and [the checklist](docs/checklist.md) for each feature.

## Install

Requirements: macOS, Linux or Windows (x86_64 or arm64), and clang
(`xcode-select --install` on macOS, `apt-get install clang` on Linux; on Windows LLVM and
the Visual Studio Build Tools, see below). Windowed programs also need SDL2 (`brew install
sdl2` or `apt-get install libsdl2-dev`).

```bash
curl -fsSL https://raw.githubusercontent.com/AbdulrahmanZaidan/soarer/master/install.sh | sh
```

On Windows, in PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/AbdulrahmanZaidan/soarer/master/install.ps1 | iex"
```

Soarer on Windows compiles through clang and links with the Microsoft C libraries:
`winget install LLVM.LLVM` and `winget install Microsoft.VisualStudio.2022.BuildTools`
(with "Desktop development with C++").

The script downloads the release archive for your system from
[Releases](https://github.com/AbdulrahmanZaidan/soarer/releases), checks its SHA-256, puts
it in `~/.soarer` and tells you the line to add to your PATH. You can also download an
archive yourself, unpack it anywhere and put its `bin` folder on your PATH.

```bash
soarer new mygame && cd mygame && soarer run
```

## Build from source

```bash
git clone https://github.com/AbdulrahmanZaidan/soarer && cd soarer
```

Build the compiler, which is written in Soarer, from its seed with clang (about 7 s on an
Apple M4). No Python is needed: every command (`build`, `run`, `test`, `format`, `lint`,
`lsp`, `docs`, `repl` and the rest) is in the native compiler. Python 3.11+ runs the
original reference compiler in `compiler/`, which the test suite compares against.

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
| Compiler (lexer, parser, type checker, LLVM IR code generator), written in Soarer | [selfhost](selfhost) (reference compiler in Python: [compiler/soarer](compiler/soarer)) |
| Runtime (reference counting, strings, collections, threads, panics, I/O) | [runtime](runtime) |
| Standard library (prelude, math, fs, json, net, time, window, gl, ecs, memory, mesh, spatial, scene, physics) | [stdlib](stdlib) |
| `soarer` CLI: build, run, check, test, bench, format, lint, debug, profile, new, add, remove, update, publish, docs, repl | [selfhost/soarer.soar](selfhost/soarer.soar) (reference: [compiler/soarer/cli.py](compiler/soarer/cli.py)) |
| Language server and VS Code extension | [selfhost/lsp.soar](selfhost/lsp.soar) (reference: [compiler/soarer/lsp.py](compiler/soarer/lsp.py)), [editors/vscode](editors/vscode) |
| Tests (compiler suite, diagnostics, panics, toolchain) | [tests](tests) |
| Game-development demos (2D game, 3D renderer, ECS swarm, physics playground, character controller, OpenGL interop) | [examples/games](examples/games) |
| Freestanding builds for kernels and microcontrollers | [examples/freestanding](examples/freestanding) |
| Benchmarks against C, C++, Rust, Go and Python, measured on an Apple M4 and on x86-64 Linux | [benchmarks](benchmarks) |
| Release archives, installers and CI (macOS, Linux and Windows, x86_64 and arm64) | [install.sh](install.sh), [install.ps1](install.ps1), [tools/package_release.sh](tools/package_release.sh), [.github/workflows](.github/workflows) |
| Bootstrapping: the compiler builds itself from a seed (stages 1 and 2 identical) and gives the same results as the Python compiler | [bootstrap](bootstrap) |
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
- [Where Soarer stands](STATUS.md) and the [implementation checklist](docs/checklist.md)

## Contributing

Bug reports and fixes are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md), and
[SECURITY.md](SECURITY.md) for reporting security problems.

## License

MIT, see [LICENSE](LICENSE).
