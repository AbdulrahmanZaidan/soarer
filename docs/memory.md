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
- The counts are atomic, so references can be shared between threads. (On Linux and
  x86-64, where an atomic add is costly, they are plain until the program starts its first
  thread.)
- An object is a header `{refcount, drop function}` and its fields. Types that take part in
  inheritance or traits also carry a pointer to their method table.
- An optional reference (`Node?`, `str?`, `[int]?`, ...) is a single pointer, null when
  `empty`, so an optional field costs 8 bytes like a plain one. Other optionals (`int?`,
  `Vec3?`) are the value plus a flag.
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

## Reference cycles and `Weak<T>`

Reference counting does not reclaim cycles (A refers to B and B refers to A), and Soarer
has no tracing collector that could, because a collector means pauses. Cycles are avoided
instead, with three tools:

1. **`Weak<T>`**: a reference to an object that does not keep it alive. Store an object
   into a `Weak<T>` variable or field and read it back with `get()`, which gives `T?`
   (`empty` once the object has been freed). `alive()` checks without taking a reference.
   A `Weak<T>` field starts out empty, and `clear()` empties a weak reference again (a
   variable, field or list element; the object itself is not affected).

   ```soarer
   object Node
       name: str
       parent: Weak<Node>               -- back reference: does not keep the parent alive
       children: [Node] = []            -- forward references own their children

       task add(child: Node)
           child.parent = me
           children.push(child)
       end
   end

   task demo()
       root = Node("root")
       leaf = Node("leaf")
       root.add(leaf)
       p = leaf.parent.get()
       when p is not empty => show "parent of leaf: ${p.name}"
       root = Node("other")             -- the old root is freed right here
       show leaf.parent.alive()         -- false
   end
   demo()
   ```

2. **Handles instead of references**: indices into a list or generational `Entity` handles
   (see `ecs.soar`). This is the usual pattern for game objects and is the fastest option.
3. **Clearing a reference** (`node.parent = empty`) before dropping a structure.

The compiler helps find cycles: a field named like a back reference (`parent`, `owner`,
`prev`, `back`, ...) that strongly holds an object which can hold this one gets a
`warning[cycle]` with the `Weak<T>` fix. At run time, `SOARER_LEAKCHECK=1` lists the
objects still alive at exit by type:

```text
soarer leakcheck: 4 reference-counted object(s) still alive at exit (top-level variables released first)
       2  list
       2  Node
```

Before reporting, the leak checker releases every top-level variable (this work runs only
when `SOARER_LEAKCHECK` is set), so anything left is a real leak: usually a reference
cycle, or an object still used by a running thread. Every test in `tests/run` ends with
zero live objects, in debug and release builds.

**Cost.** An object pays nothing for weak references until one is created: no extra
header field, one flag bit checked only when the object is freed. Creating the first weak
reference to an object allocates a 32-byte block shared by all weak references to it;
`get()` takes a short lock (one of 16, chosen by address) and is safe from any thread.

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
small makes them easy to audit. A value read through a raw pointer and passed straight to
a call (`f(value p)`) is passed borrowed, without a reference count: the pointee must stay
alive until the call returns.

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
