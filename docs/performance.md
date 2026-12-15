# Performance log

Each change to speed, memory or size is measured before it is kept. Changes that did not
help are listed too, with their numbers, so they are not tried again blindly. All numbers
are from an Apple M4 (macOS, ARM64) unless stated otherwise. Each time is the fastest of
several runs.

## Kept

### Number tables are copied from constant arrays

A list literal of 16 or more number or character literals (`[170, 170, 181, ...]`) used
to compile to one store per item and one length update per item. It now compiles to a
constant array in the executable and one `memcpy`. The Unicode tables of the compiler
were a single function of 16,444 instructions, which was very slow for LLVM's instruction
scheduler.

| Building the compiler (`selfhost/soarer.soar`) | Before | After |
|---|---|---|
| `clang -O2` on the IR | 6.19 s | 4.84 s |
| `soarer build --release` | 6.97 s | 5.38 s |
| `soarer build` (debug, `-O1`) | 7.55 s | 4.02 s |
| Executable size | 1,712,400 bytes | 1,695,896 bytes |
| `soarer check selfhost/soarer.soar` | 185 ms | 186 ms (unchanged) |

Smaller lists keep the stores, so LLVM still sees their values (it can unroll a loop over
`[1, 2, 3]`). Lists with any other item (`-1`, `k * 2`, `true`) are built as before.
Covered by [`tests/run/list_tables.soar`](../tests/run/list_tables.soar).

### Syntax-tree nodes share their empty lists (compiler memory)

Each node of the compiler's syntax tree had six lists, so checking the compiler's source
created 1.9 million lists. Five of them (`extra`, `vars`, `nodes`, `modes`, `refs`) are
empty on almost every node, so they now start out as one shared empty list. Code that
fills one of them gives the node a list of its own first. The driver and the test dump
tools fail with an internal error if a shared list is ever changed. It never was, across
every repository program and the checker, code generator and driver fuzzers.

| `soarer check selfhost/soarer.soar` | Before | After |
|---|---|---|
| Peak memory | 300 MB | 201 MB |
| Time | 192 ms | 169 ms |

### Large programs are compiled in parts, at the same time

clang used one core for the whole program. The driver now splits the IR of a large
program (1 MB or more) into parts. [`selfhost/split.soar`](../selfhost/split.soar) gives
each part the shared declarations, the constants it uses, and declarations of the
functions in other parts.

- **Debug builds** (every task is `noinline` there) compile the parts as ordinary modules,
  one per core, up to 16.
- **Release builds** compile them with ThinLTO (`-flto=thin`). The linker still inlines
  across parts and runs the backend in parallel. The number of parts depends only on the
  size of the IR, not on the machine, so the executable is the same everywhere. Linking
  needs a linker that reads LLVM bitcode: macOS's always does, and on Linux the driver
  uses ThinLTO only when `ld.lld` is installed. Builds for another target
  (`--target`) and debugger builds (`-g`) stay one module.

| Building the compiler (`selfhost/soarer.soar`, 10-core M4) | Before | After |
|---|---|---|
| Debug build | 4.02 s | 1.28 s |
| Release build | 5.38 s | 2.02 s |
| `bootstrap/build.sh` (stage 0 now also unoptimized) | 17.1 s | 7.1 s |
| Release executable | 1,695,896 bytes | 1,763,800 bytes (+4%) |
| `soarer check selfhost/soarer.soar` with that executable | 169 ms | 162 ms |

The output is still reproducible: building the compiler twice, or from different folders,
gives the same executable, and bootstrap stages 1 and 2 are identical. A release build
compiled with ThinLTO is about 4% larger. `SOARER_NO_LTO=1` turns it off, and
`SOARER_JOBS` limits the number of parts of a debug build. The test suite also runs with
splitting forced on every program (`SOARER_SPLIT_MIN=0`).

Running clang several times at once exposed a problem in `process.output`: a child could
inherit the pipe another thread had just created for its own child, so that thread's read
did not end until both children had exited. Children now get only the descriptors meant
for them (`POSIX_SPAWN_CLOEXEC_DEFAULT` on macOS, close-on-exec pipes on Linux).

### Small objects are reused instead of freed (runtime)

`malloc` and `free` were about a third of the time of programs that make many small
objects (strings, list headers, objects). Each thread now keeps freed blocks of up to
256 bytes in a short list per 16-byte size class, and the next allocation of that class
takes one from there. The size class is stored in unused bits of the reference count, so
freeing needs no lookup. A list holds at most 256 blocks (at most 1 MB per thread), and a
thread's blocks go back to `free()` when it ends. A block freed on another thread just
joins that thread's list.

Maps also lost an array: a slot's state (empty, removed, full) is now kept in its hash
(0 and 1 are reserved, hashes are moved past them). A lookup reads one array until a hash
matches.

| M4, release, best of 9-15 runs | Before | After |
|---|---|---|
| `strings_maps` benchmark | 61.5 ms | 53.3 ms (-13%) |
| `sort`, `entities`, `fib`, `nbody`, `sieve` | | the same, within noise |
| `entities_parallel` (objects freed on other threads) | 64.7 ms | 65.5 ms (noise) |
| Checking the compiler's source | 162 ms | 159 ms |
| Peak memory: `strings_maps` / checking the compiler | 19.0 / 193.3 MB | 18.9 / 193.2 MB |

Strings are not zeroed when allocated, since they write every byte anyway. Building
`word + str(i % 100)` a million times went from 23.6 to 20.5 ms, best of 21 runs
alternating old and new on a loaded machine.

### Number sorting: branchless Lomuto partitioning (runtime)

`sort` on a list of numbers used a pattern-defeating quicksort with block partitioning
(BlockQuicksort). It now partitions with branchless Lomuto, picks the pivot from three
medians of three on more than 128 elements, and first checks in one pass whether the list
is already in order or strictly descending. That pass stops after a few elements on
random data. Still in place, no allocation.

| 2M `int`, best of 7, M4 | Before | After |
|---|---|---|
| random | 38.2 ms | 29.5 ms |
| already sorted | 10.4 ms | 0.5 ms |
| reversed | 11.1 ms | 0.9 ms |
| 4 distinct values | 5.0 ms | 2.6 ms |
| all equal | 1.0 ms | 0.5 ms |
| organ pipe (up, then down) | 72.9 ms | 26.8 ms |
| sawtooth (`i % 1000`) | 21.9 ms | 12.5 ms |
| nearly sorted (1% random) | 73.4 ms | 23.6 ms |
| 2,000 lists of 1,000 | 24.3 ms | 21.3 ms |

A C test compares the result with `qsort` on 10 patterns, many sizes and 4 element types,
with the address and undefined-behaviour sanitizers, and checks that lists full of NaN
finish. In [the benchmarks](../benchmarks/RESULTS.md), `sort` went from 1.71x to 1.36x
Rust's `sort_unstable`, and is now faster than C++'s `std::sort` (0.88x).

### Reading fields and list elements without reference counts (compiler)

A profile of `soarer check` on the compiler (Linux, perf) put half the time in reference
counting: `soar_retain`, `soar_release` and their atomic adds. Most of it came from reads
such as `me.src[i]`, `me.toks[p].kind == "("` and `me.items.len`. Each one retained the
list held in the field, read from it, and released it at the end of the statement.

The code generator now reads a *place* without touching counts. A place is a borrowed
variable, a field of a place, or an element of a list that is a place at an index that
runs no code of the program. It is read this way only where the value is used at once (a
field or element that is then retained, `.len`, `s[i]` on a string), or in a comparison or
arithmetic on strings and numbers when the other operand runs no code of the program
either. Nothing can then reassign the field or change the list before the value is used.
Retaining and releasing a constant string is also left out: its count is never used.

| `soarer check selfhost/soarer.soar`, M4 | Before | After |
|---|---|---|
| instructions retired | 2.60 G | 2.02 G |
| time, best of 20 (alternating) | 158.5 ms | 127.1 ms |
| release build of the compiler, best of 5 | 2.64 s | 2.54 s |

The benchmarks stay within noise (their hot loops read numbers, which have no counts).
Both code generators make the change and still produce the same IR.

### Comparing with a short constant string inline (compiler)

After the change above, string equality was the next largest cost of `soarer check`
(`soar_str_eq` and `memcmp` about 11% of a Linux profile). The compiler compares node kinds
with constants (`n.kind == "Name"`) all the time, and kinds of the same length (`"Name"`,
`"Call"`) reached `memcmp`. A comparison with a constant of at most 16 bytes now checks
the length, then compares the bytes as up to four integers with the constant's bytes,
without a call. `match` on strings uses it too.

| `soarer check selfhost/soarer.soar`, M4 | Before | After |
|---|---|---|
| instructions retired | 2.07 G | 2.00 G |
| time, best of 15 (alternating, busy machine) | 189 ms | 181 ms |

### Lists in fields as receivers (compiler)

`me.items.push(x)` retained and released the list on every call. `push`, `pop`, `insert`,
`remove`, `reserve`, `first`, `last`, `swap` and `copy` run no code of the program, so when
their arguments run none either, a list that is a place is now used without counting.
`clear` and `resize` are left out: releasing elements may run `drop` tasks.

| Program | Before | After |
|---|---|---|
| 50 x (push 1M ints into a field, then pop them all) | 7.12 G instructions | 4.07 G |
| `soarer check selfhost/soarer.soar` | 1.995 G | 1.994 G |

### Plain reference counts until the first thread, where atomics are calls (runtime)

Reference counts are updated atomically. On Linux ARM64 the runtime is built for the
baseline ARMv8.0, which has no single-instruction atomic add, so each one is a call to a
helper (`__aarch64_ldadd8_acq_rel`, `__aarch64_ldadd8_relax`): 6.9% of the `records`
benchmark's time there. On x86-64 each one is a locked instruction. On those targets
`soar_retain` and `soar_release` now use plain loads and stores until the program starts
its first thread (`parallel each`, `spawn`, `thread.start`), and atomics from then on. The
flag is set by the program's only thread before `pthread_create`, which orders it for the
new thread, and is never cleared. On Apple ARM64 (`__ARM_FEATURE_ATOMICS`) the atomics are
single cheap instructions and the counts stay atomic, as the measurements below showed.

Linux ARM64 virtual machine on the M4, release builds, five interleaved runs (ms):

| Program | Atomic | Plain until a thread starts |
|---|---|---|
| records | 171 173 173 176 179 | 149 154 166 169 174 |
| trees | 402 415 419 422 427 | 392 394 400 401 409 |

macOS ARM64, before the change was limited to targets without inline atomics:

| Program | Atomic | Plain until a thread starts |
|---|---|---|
| `soarer check selfhost/soarer.soar` | 184.5 ms | 194.4 ms |
| fib | 18.4 ms | 20.0 ms |
| sieve | 29.5 ms | 30.9 ms |
| strings_maps | 61.1 ms | 62.4 ms |
| records | 161.7 ms | 164.3 ms |
| trees | 264.0 ms | 280.8 ms |

With the change limited, macOS builds are unchanged (records 162.8 ms either way). x86-64
still needs measuring on a real machine: Rosetta does not give representative numbers.
The test suite and stress tests pass with the plain path on x86-64 (Rosetta and the Linux
cross target) and on Linux ARM64.

### Optional references as nullable pointers (compiler)

An optional was always `{ i1 has, T value }`. For a reference type (object, `str`, list,
map, set, future, channel, generator, weak reference) that is 16 bytes for an 8-byte
pointer, and such pointers are never null otherwise. Those optionals are now the pointer
itself, null when empty; other optionals keep the flag. A tree node with two `Node?`
children goes from 56 to 40 bytes.

The first version retained and released optional references by calling `soar_retain` and
`soar_release` directly, which skip null, but each empty value then cost two calls into
the runtime: `trees` was 9% slower (half its nodes are leaves). Optionals now go through
the inlined retain and drop helpers, which test for null first, as they tested the flag.

| Program | Before | After |
|---|---|---|
| trees: peak memory | 33.8 MB | 25.8 MB |
| trees: instructions | 6.32 G | 6.19 G |
| trees: time (median of 11, interleaved) | 283.0 ms | 277.3 ms |
| `soarer check selfhost/soarer.soar`: peak memory | 209.8 MB | 186.7 MB |
| `soarer check selfhost/soarer.soar`: instructions | 1.98 G | 1.96 G |
| `soarer check selfhost/soarer.soar`: time (median of 15) | 125.3 ms | 124.4 ms |
| records: instructions | 2.64 G | 2.66 G |

### A vtable pointer only where inheritance or traits need it (compiler)

Every object started with `{ refcount, drop, vtable }`. The vtable pointer is read only by
virtual calls, `as T?` and `is T`, so it is now kept only by types that take part in
inheritance or traits: a type that names a base or a trait, or that another object names as
its base. Other objects start with `{ refcount, drop }`, 8 bytes less. For an object without
a vtable, `as T?` and `is T` are answered from the static type: it is exactly that type. The
tree node of the `trees` benchmark goes from 40 to 32 bytes (C's is 16).

| Program | Before | After |
|---|---|---|
| trees: peak memory, macOS | 25.8 MB | 17.8 MB |
| trees: peak memory, Linux ARM64 VM | 35.6 MB | 27.6 MB |
| trees: instructions | 6.19 G | 6.07 G |
| trees: time (median of 11, interleaved) | 316.3 ms | 308.9 ms |
| `soarer check selfhost/soarer.soar`: instructions | 1.98 G | 1.96 G |
| `soarer check selfhost/soarer.soar`: time (median of 15) | 124.5 ms | 122.4 ms |
| `soarer check selfhost/soarer.soar`: peak memory, Linux | 182.3 / 181.9 / 182.6 MB | 181.6 / 182.5 / 182.1 MB |
| `soarer check selfhost/soarer.soar`: peak memory, macOS | 187.0 MB | 191.8 MB |
| native compiler size | 1717352 bytes | 1697304 bytes |

The compiler's own peak memory is unchanged on Linux but 2.6% higher on macOS, consistently
over four runs. No object grew, so this comes from how the macOS allocator places blocks of
the new sizes; the cause has not been pinned down further.

### `sort_by` on a private copy (prelude, compiler)

`sort_by` passed each element to the comparison with a reference count: `less(xs[i],
pivot)` retained `xs[i]` and released it after the call, because the comparison runs
program code that could change `xs` and free the element. Now `sort_by` sorts a copy and
leaves `xs` empty meanwhile, as Python does: the comparison cannot reach the copy, so no
element can be freed during a call. The loops read elements through the copy's data
pointer, and the compiler passes a raw-pointer read given straight to a call (`f(value
p)`) borrowed. A sort costs 4n reference count updates (copy, clear, put back) instead of
two per comparison. Changing the list from the comparison now panics instead of quietly
mixing old and new elements.

| Program | Before | After |
|---|---|---|
| records: instructions | 2.66 G | 2.42 G |
| records: time (median of 11, interleaved) | 167.3 ms | 152.7 ms |
| `soarer check selfhost/soarer.soar`: instructions | 1.96 G | 1.96 G |

### Stores through places (compiler)

The new `ecs_world` benchmark spent 53% of its time in `soar_retain` and `soar_release`.
Each `pos.items[s] = V2(x, y)` retained the list `pos.items` while it found the element's
address and released it after the store. An assignment computes its value first, and
`store_at` writes it before it releases the old value (whose `drop` may run program code),
and touches nothing after that. So nothing of the program runs between finding the
address and storing, and the containers on the way can be reached like a read place
(`gen_read_addr`), without counts. Compound assignments (`xs[i] += n`) do the same when the
right side is simple and the operator is not one of the program's. `tests/run/store_places.soar`
replaces elements whose `drop` clears, replaces or writes next to the list being stored into.

| Program | Before | After |
|---|---|---|
| ecs_world: instructions | 1.79 G | 0.87 G |
| ecs_world: time (median of 11, interleaved) | 96.6 ms | 40.1 ms |
| `soarer check selfhost/soarer.soar`: instructions | 1.968 G | 1.963 G |

C, C++, Rust and Go take 24.7, 24.5, 31.6 and 37.0 ms in the same run. What remains in
Soarer is the loop itself (three bounds checks per entity, global pointers reloaded after
each store), not reference counting: `soar_retain` and `soar_release` are 0.7% each.

### Alias types for object fields and globals (compiler)

After the stores above, LLVM still reloaded `pos.items` and the global `pos` for every
entity: those loads had no alias tag, so a store to a list element might, as far as LLVM
knew, have changed them. Object fields (a `getelementptr` into an object's struct) and
global variables now get their own TBAA types next to "list header" and "list element".
Accesses through raw pointers, `ref` parameters and the runtime stay untagged, and an
untagged access may alias anything; `tests/run/alias_kinds.soar` writes globals, object
fields, shapes inside fields and list elements through such paths inside loops that read
them back.

| Program | Before | After |
|---|---|---|
| ecs_world: instructions | 0.872 G | 0.782 G |
| ecs_world: time (median of 11, interleaved) | 38.6 ms | 33.9 ms |
| records: instructions | 2.417 G | 2.392 G |
| `soarer check selfhost/soarer.soar`: instructions | 1.963 G | 1.975 G (+0.6%) |

C, Rust and Go took 23.1, 30.0 and 35.8 ms in the same run. Some loads in the movement
loop are still repeated per entity because they come after a bounds check that may
panic, so LLVM cannot move them out of the loop.

### `str` of a string is the string (compiler)

`join` turns every element into text with `str(x)`, and `str` of a string went through a
string builder, copying it. `lines.join("\n")` in `records` copied all 300,000 lines once
before joining them (13.6 MB), and every `tags.join("|")` copied its three tags. A sample
of `records` run 15 times showed `memmove` under `join` as the largest single cost. Now
`str(x)` where `x` is already a string gives `x` itself (one more reference, no copy), in
both compilers.

| Program | Before | After |
|---|---|---|
| records: time (Apple M4, median of 11, interleaved) | 154 ms | 134 ms |

The output is byte-identical. C took about 110 ms in the same session.

### Keeping more freed small blocks (runtime)

The runtime kept at most 256 freed blocks per size class and thread. `trees` frees a
whole tree (up to 2^16 nodes) and then builds one of the same size, so nearly all of its
frees and allocations still went to `free` and `malloc`, which were the top of its
profile. The limit is now 8192. The blocks kept are ones the program had allocated
anyway, so its peak memory does not grow: it measured the same for `trees`, `records` and
`strings_maps` (17.8, 110.8 and 19.0 MB).

| Apple M4, median of 15, interleaved | Before | After |
|---|---|---|
| trees | 328 ms | 258 ms |
| records | 160 ms | 157 ms |
| strings_maps | 59.8 ms | 60.1 ms |
| ecs_world | 45.2 ms | 44.9 ms |
| sort | 44.2 ms | 44.3 ms |

C took about 333 ms for `trees` in the same session: Soarer is now faster there.

### `push` in place (compiler)

`xs.push(v)` called `soar_list_push`, which copies the item with a `memcpy` whose size it
reads from the list. Now the compiler stores the item itself when the list has room, and
only a full list calls the runtime (which grows it):

```
len < cap:  data[len] = v; len += 1
otherwise:  soar_list_push(xs, &v)
```

| Apple M4, median of 15, interleaved | Before | After |
|---|---|---|
| ecs_world | 46.4 ms | 44.0 ms |
| sort | 52.1 ms | 50.2 ms |
| records | 165.0 ms | 159.3 ms |
| entities | 48.6 ms | 47.4 ms |
| strings_maps | 60.8 ms | 59.6 ms |
| sieve | 41.4 ms | 40.5 ms |
| trees | 260.5 ms | 260.5 ms |

Outputs are byte-identical. The compiler grew from 1,715,448 to 1,747,736 bytes (1.9%).

## Tried and not kept

### A fixed-size copy in `soar_list_push` (runtime)

Before `push` was compiled in place, the runtime's push and pop got a `switch` on the item
size, so that 8- and 16-byte items were copied with a load and a store instead of a call
to `memmove`. The six benchmarks it should help changed by less than the noise (for
example `ecs_world` 42.0 to 41.7 ms, `entities` 49.9 to 51.2 ms); not kept.

### Cycle collection

Reference cycles are not collected; programs break them with `Weak`, a debug build's
leak check names the types of the objects in a cycle, and the compiler warns about
fields that point back to their owner. A collector (trial deletion) would need a
function per type that visits its references, in both compilers, and a record of every
object whose count is lowered but not to zero, including where the compiler lowers counts
inline. That costs every program, not only those with cycles; not done.

### Telling LLVM that object pointers can be read early

The loads that stay in the `ecs_world` movement loop come after bounds checks that may
panic. LLVM may only move such a load out of the loop if the pointer is known to be
readable at the loop's start. An experiment added `!nonnull`, `!dereferenceable` and
`!align` to every load of an object or list pointer from a field or a global in that
program's IR (by hand, as a test of the idea). LLVM then moved the loads of `vel`'s lists
out of the loop, but not those of `pos`, and the time went from 61.5 to 59.2 ms (median of
15, interleaved): under 4%. Doing this in the compilers needs the type of every loaded
pointer at the load and a careful argument that a freed object is never read early, for
a small gain; not done.

### One shared exit block per task

About 74% of the `soar_release` calls in the compiler's IR were cleanup repeated before
each `ret` (5.3 per return on average). The experiment sent every return to one exit
block that released all local variables once. This is correct, because a variable that is
not alive has an empty slot. The leak report gave the same count.

| Building the compiler | Before | Shared exit |
|---|---|---|
| IR size | 12.8 MB | 10.8 MB |
| `clang -O2` | 6.19 s | 6.17 s |
| Executable size | 1,712,400 bytes | 1,779,392 bytes |
| `soarer check selfhost/soarer.soar` | 185 ms | 198 ms |

The IR was smaller but clang was not faster: LLVM removes most of the duplicates itself.
The executable was larger and the compiler 7% slower, because an early return now
released every local, including the empty ones. Not kept.

### Unrolling the Lomuto loop by two

Rust unrolls its branchless Lomuto loop by two. In C, on the M4, it made no measurable
difference (29.6 vs 28.9 ms, then 31.0 vs 30.8 ms, on random data), so the loop stays simple.

### Compiling the runtime into the program's ThinLTO

With ThinLTO, the runtime could be compiled to bitcode and optimized with the program, so
that small calls such as `soar_retain` are inlined. `soarer check selfhost/soarer.soar`
retired 2.58 G instructions without LTO, 2.54 G with the program's ThinLTO, and 2.535 G
with the runtime included. That is no gain worth the longer builds, so not kept.

Instruction counts (`/usr/bin/time -l`, "instructions retired") are used for comparisons
like this one: on a busy machine, wall time varies by more than the difference measured.

## On x86-64

[`benchmarks/RESULTS-x86_64.md`](../benchmarks/RESULTS-x86_64.md) is the full set
measured on a GitHub-hosted x86-64 runner (a shared virtual machine, so expect some
noise). Soarer's time against C there, before and after the changes of 2026-12-15 (`str`
of a string, the larger small-block cache, `push` in place), next to the M4:

| benchmark | x86-64, 2026-12-14 (Intel Xeon) | x86-64, 2026-12-15 (AMD EPYC) | M4, 2026-12-15 |
|---|---:|---:|---:|
| fib | 0.90x | 1.00x | 0.93x |
| sieve | 1.05x | 1.11x | 1.10x |
| nbody | 1.02x | 1.02x | 1.02x |
| sort (C: qsort) | 0.22x | 0.20x | 0.24x |
| strings_maps | 1.23x | 1.19x | 0.69x |
| entities | 1.15x | 1.02x | 1.16x |
| trees | 1.43x | 1.21x | 0.93x |
| records | 1.73x | 1.67x | 1.08x |
| ecs_world | 1.28x | 1.27x | 1.50x |

The two x86-64 runs were on different CPUs, so compare their ratios only roughly. Number
crunching lands within about 10% of C everywhere. `records` is the largest gap left on
x86-64 (1.67x, against 1.08x on the M4): there the C program uses glibc's malloc and
`memcpy`, and Soarer's string building and sorting by key cost more than on macOS. It has
not been profiled on an x86-64 machine yet.

## Where the time goes now

Building the compiler in release mode takes about 2.5 s on an M4: the IR is compiled in
parallel parts with ThinLTO, and nearly all of that time is clang. Inside clang,
instruction selection, scheduling and register allocation take the largest share, so the
amount of machine code drives the time.

Checking the compiler's source takes about 130 ms and 200 MB, most of the memory being the
syntax tree (316,000 nodes). Before the change above, reference counting was half of its
profile; it has not been profiled again since.
