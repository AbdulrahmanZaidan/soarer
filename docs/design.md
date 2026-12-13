# Design decisions

This records the engineering decisions made while building Soarer, with the reasons, so
they can be revisited deliberately.

## Principles

Speed is a design principle, not a feature. In order of priority:

1. **Predictable native performance.** Code compiles straight to machine code through LLVM.
   There is no garbage collector, no JIT warm-up and no hidden runtime thread; memory is
   freed at a known point (end of scope or last reference).
2. **Small and light.** The runtime is a few thousand lines of C, programs start in
   milliseconds, and a freestanding build needs no runtime at all. A standard-library
   module is only compiled into a program that `use`s it.
3. **Simple to read and write.** English keywords and few concepts, so the cost of each
   construct stays visible: `object` allocates, `shape` does not; `parallel` uses threads,
   `each` does not.
4. **Low-level control on request.** Pointers, manual allocation, custom allocators, SIMD
   and C interop sit behind `unsafe`, without an extra layer between the code and the
   machine.

Every new feature is judged by its run-time and memory cost first. A feature that would
slow down programs that do not use it is not added. Performance claims are backed by the
reproducible benchmarks in `benchmarks/`.

## Language

| Decision | Why |
|---|---|
| English keywords (`when`, `loop`, `give`, `each`) and `end`-closed blocks | Readable for beginners; no significant whitespace, so copy-pasting code never breaks it, and editors/formatters can re-indent freely. |
| Static typing with local inference | Errors are caught before running and code compiles to fast machine code, while most variables need no annotations. |
| Untyped parameters make a task generic | `task add(a, b)` stays beginner-friendly and is still fully typed after instantiation. |
| `object` = reference type, `shape` = value type | Games need both: shared entities and cache-friendly inline vectors. The keyword tells the reader which semantics apply. |
| `T?` optionals with flow narrowing instead of null | Missing values are visible in types and checked at compile time. |
| Recoverable errors (`fail`/`attempt`) separate from panics | Expected failures (bad input, missing files) are values the caller handles; bugs stop the program with a trace instead of being caught and ignored. Fallibility is inferred, so it costs no annotations. |
| `ref` parameters and safe `address`/`value` | Low-level control without `unsafe` where the compiler can prove the target outlives the pointer. |
| `unsafe` blocks for raw memory | Keeps the dangerous parts small and greppable. |
| Integer overflow checked in debug, wrapping in release | The same trade-off Rust makes: catches bugs during development, full speed in release. |
| `s[i]` returns a byte (`u8`) | O(1) indexing over UTF-8 storage; `chars()` gives Unicode characters. |

## Implementation

| Decision | Why |
|---|---|
| Bootstrap compiler in Python | Fastest path to a complete, well-tested front end and backend in this environment (no Rust or Go toolchain was installed when the project started). The design keeps the compiler single-pass-per-phase and data-oriented so it can be ported to Soarer itself: the whole compiler now exists in Soarer too ([selfhost](../selfhost)), builds itself from a seed without Python, and is checked to give identical results. |
| LLVM IR as text, compiled by the system clang | Native code generation and optimisation through LLVM without needing LLVM's C++ API or Python bindings. Apple clang accepts `.ll` input directly. |
| Runtime in C (about 1,700 lines) | Reference counting, strings, collections, threads, panics and I/O need direct OS access; C is the portable lowest common denominator, and it is compiled once and cached. |
| Atomic reference counting rather than tracing GC | No pauses, deterministic destruction (`drop()`), and simple interop. The cost (count updates) is reduced by borrowing in the code generator. |
| Cycles are prevented, not collected: `Weak<T>`, a compile-time `cycle` warning, and a leak report by type | A cycle collector would scan the heap (pauses, or a write barrier on every release). Weak references cost nothing for objects that never get one: a flag bit in the reference count, and a sharded side table instead of a per-object weak count. |
| Generators are LLVM stackless coroutines | `yield` only appears in the generator's own body, so no separate stack is needed. The body becomes a state machine; a step is one indirect call (~2.6 ns). An earlier thread hand-off cost ~2.3 µs, and a stackful assembly version ~40 ns. |
| Errors propagate through a thread-local flag checked after fallible calls | Zero-cost when a task cannot fail (inferred), no unwinding tables, and works across the C boundary. |
| Debug builds disable inlining of Soarer tasks and export symbols | Panics print complete, accurate stack traces using `dladdr`. |
| Parallel loops on a fixed worker pool | One thread per core avoids oversubscription; the race checker makes the simple index-write pattern safe. |
| Formatter driven by the parser's block structure | Indentation always matches the real structure, and formatting never changes meaning. |
| Package registry as a directory with checksummed lock file | Works offline and on shared drives with no server; the lock file gives reproducible builds. A hosted registry can reuse the same layout. |
| Standard library modules written in Soarer | `math`, `ecs`, `memory`, `window` and `gl` dogfood the language and its C interop; only the core runtime is C. |
| Window and GPU access through SDL2 and OpenGL | Widely available, simple C APIs; OpenGL is still shipped on macOS (as a Metal-backed layer) and on Linux/Windows. |

| Freestanding builds generate their panic entry points in IR and use a weak `soar_on_panic` | One clang invocation produces a self-contained object for any target, and the host can plug in its own reporting without a linker script. |

## Things deliberately left out (for now)

- **Tracing garbage collection**: conflicts with the no-pause goal.
- **Exceptions with stack unwinding**: the flag-based scheme is simpler and faster for this design.
- **Implicit numeric conversions**: avoid silent precision loss; `as` is explicit.
- **Transpiling to C**: the specification forbids it; Soarer emits LLVM IR.
