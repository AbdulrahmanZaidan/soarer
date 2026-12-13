# Changelog

## 0.2.0 (in progress)

- The language is now called **Soarer** (formerly Mica): command `soarer`, files `.soar`,
  environment variables `SOARER_*`, package registry `~/.soarer/registry`.
  Slogan: *Simple by design. Fast by nature.*
- Tasks on `choices` types; structural `==` for maps and sets; `json` module.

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
