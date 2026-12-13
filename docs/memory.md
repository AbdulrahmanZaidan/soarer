# Memory model and safety

Soarer's goal is predictable performance without garbage-collector pauses, with memory
safety by default and explicit, greppable escape hatches.

## Ownership by reference counting

- **Value types** (`int`, `float`, `bool`, `char`, sized numbers, `shape`, fixed arrays
  `[N]T`, tuples, `choices` without heap payloads) live inline: in a variable, a field,
  or a list's storage. Assigning copies them.
- **Reference types** (`str`, `[T]`, `{K: V}`, `{T}`, `object`, closures, futures,
  channels) live on the heap behind a header `{refcount, drop function}`. Assigning shares
  the object and increments the count; when the last reference disappears the object is
  freed immediately and its `drop()` task runs.
- The counts are atomic, so references can be shared between threads.
- The compiler avoids most count traffic: expressions produce owned values, locals that
  are only read are borrowed, and captured variables that are never reassigned are borrowed
  inside parallel loops (this removed a 70x slowdown from count contention in
  `parallel each`, see the [benchmarks](../benchmarks/RESULTS.md)).

Freeing is deterministic, so `drop()` is a reliable place to release files, windows or GPU
resources:

```soarer
object Texture
    id: int
    task drop()
        show "released texture $id"
    end
end

task load_level()
    t = Texture(7)
    show "level uses texture ${t.id}"
end                    -- t is released here, at a known point
load_level()
show "after level"
```

**Cycles.** Reference counting does not reclaim cycles (A refers to B and B refers to A).
Break them explicitly (set a field to `empty`) or use indices/handles into a list, which is
the usual pattern in games (see `ecs.soar`'s generational `Entity` handles).

## Safety checks

Checked in every build: list, string and array indexing; slices; `empty` unwraps; division
by zero; null pointers from C in safe code; use of `ask`/conversions on bad input (errors,
not crashes).

Checked in debug builds (`soarer build`) and removed by `--release`: integer overflow.

Checked at compile time:
- using an optional without testing it for `empty`
- writing to a `fixed` constant
- a pointer (`address x`) that would outlive the variable it points to
  (for example, returning `address` of a local)
- data races in `parallel` blocks: writes to captured variables, except writing a list
  element indexed by the loop variable
- raw memory operations outside `unsafe`

A violated runtime check is a *panic*: the program prints the message, the source location
and a stack trace, then exits with status 101.

## Pointers

```soarer
hp = 100
p = address hp       -- a typed pointer: *int
value p -= 25        -- write through the pointer
show hp
```

Safe pointers come from `address` of a variable or field and are tracked by the compiler.
`ref` parameters are the usual way to let a task modify the caller's variable.

## Manual memory (`unsafe`)

Inside `unsafe` you can allocate and free memory yourself, cast pointers, do pointer
arithmetic, and pass raw pointers to C. The compiler trusts you there; keeping these blocks
small makes them easy to audit.

```soarer
shape Particle
    x: f32
    y: f32
end

unsafe
    p = alloc Particle
    value p = Particle(1.0, 2.0)
    show (value p).x, sizeof(Particle)
    free p
end
```

`alloc T` returns a `*T` to uninitialised memory; `free` releases it. Using memory after
`free` or freeing twice is undefined behaviour, as in C.

## Custom allocators

The standard library's `memory` module provides two allocators written in Soarer itself:

- `Arena(capacity)`: bump allocation, everything released at once with `reset()`. Ideal
  for per-frame scratch data.
- `Pool(block_size, count)`: fixed-size blocks recycled through an intrusive free list,
  with an ownership check on `free`.

`examples/games/allocators.soar` compares them with reference-counted objects (1.5 million
allocations per run). On the development machine (Apple M4, release build) one run took
about 25 ms with reference-counted objects, 4 ms with the arena and 7 ms with the pool.
These are single runs of the demo, not a rigorous benchmark.

## No garbage collector

There is no tracing collector, so there are no collection pauses: the cost of memory
management is spread evenly over the program as reference-count updates and frees.
Programs that need zero allocation in a hot loop can preallocate (`reserve`), use shapes
and fixed arrays, or use the arena and pool allocators.

## Freestanding mode

`soarer build --freestanding file.soar -o module.o` compiles to a relocatable object file
that needs no C library, no Soarer runtime and no heap, for kernels, bootloaders and
microcontrollers. `--target` cross-compiles to any target clang supports, for example
`aarch64-none-elf`, `x86_64-unknown-none-elf` or `thumbv7em-none-eabi` (Cortex-M).

- Entry points are tasks marked `@export` (or `@export("c_name")`); everything not
  reachable from them is removed. There is no main program, so top-level statements are
  rejected.
- Freestanding code can use numbers, `bool`, `char`, shapes, fixed arrays `[N]T`, choices,
  pointers and `unsafe`, and `foreign` functions. Anything that needs the heap or the
  operating system (text values, lists, maps, objects, closures, `show`, errors, threads)
  is reported by the compiler with the feature that caused it.
- Safety checks stay on. A failed check calls `soar_on_panic(message, location)`, which the
  host may define (it must not return); the default executes a trap instruction.
- The object may reference `memcpy`/`memset` and the compiler's helper routines
  (`__aeabi_*`, `__divdi3`, ...), which every bare-metal toolchain provides.

`examples/freestanding/kernel.soar` and `host.c` show a module and a C program that uses it:

```text
$ soarer build --freestanding examples/freestanding/kernel.soar -o kernel.o
$ nm -u kernel.o                       (no undefined symbols)
$ cc examples/freestanding/host.c kernel.o -o host && ./host
bounced=2  x: 15 1002 -4  v: 5 -4 7
fletcher16("abcde") = 51440 (expected 51440)
table(7) = 49
table(8) = ...
panic caught by host: index out of bounds at .../kernel.soar:49:10
```
