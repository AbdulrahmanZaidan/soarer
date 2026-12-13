# Concurrency

Soarer programs can use all CPU cores. Threads are operating-system threads (pthreads);
reference counts are atomic, so values can be shared safely.

## Parallel loops

`parallel each` and `parallel loop` split the iterations over a pool of worker threads,
one per core. The loop finishes when every iteration has finished.

```soarer
positions: [float] = []
loop i from 0 until 100000
    positions.push(i * 1.0)
end
parallel each i, p in positions
    positions[i] = p * 0.5 + 1.0
end
show positions[99999]
```

The compiler checks for data races: inside a parallel body, you may read any captured
variable, and you may write `list[i]` where `i` is the loop index, but writing any other
captured variable is a compile error that suggests a fix (collect per-iteration results in
a list, or use `Atomic`/`Mutex`).

## Parallel blocks

A `parallel` block runs each of its statements concurrently and waits for all of them.

```soarer
a = 0
b = 0
parallel
    a = 10
    b = 20
end
show a + b
```

## Tasks on threads: spawn and wait

```soarer
task slow_square(n: int) -> int
    wait 0.01
    give n * n
end

f1 = spawn(() => slow_square(3))
f2 = spawn(() => slow_square(4))
show wait f1 + wait f2
```

`spawn` takes a task value and returns a `Future<T>`; `wait future` blocks until the
result is ready (an error raised in the spawned task is raised again by `wait`).
`wait` on a list of futures waits for all of them and gives a list of their results, in
order:

```soarer
task cube(n: int) -> int => n * n * n

jobs: [Future<int>] = []
loop i from 1 to 4
    jobs.push(spawn(() => cube(i)))
end
show wait jobs
```
`wait seconds` with a number sleeps.

## Channels

```soarer
ch = channel<int>(16)
producer = spawn(task()
    loop i from 1 to 5
        ch.send(i * i)
    end
    ch.close()
end)
total = 0
each v in ch              -- receives until the channel is closed and empty
    total += v
end
wait producer
show total
```

`ch.send(x)` blocks while the buffer is full; `ch.receive()` gives `T?` (empty once closed).

## Locks and atomics

```soarer
counter = Atomic(0)
lock = Mutex()
names: [str] = []
items: [int] = [1, 2, 3, 4, 5, 6, 7, 8]
parallel each i, x in items
    counter.add(x)
    lock.locked(task()
        names.push("item $x")
    end)
end
show counter.get(), names.len
```

## Performance notes

Measured on the development machine (Apple M4, 10 cores), updating one million entities
per step: about 1.5 ms/step serially and 0.84 ms/step with `parallel each`
(`benchmarks/micro/entities_parallel.soar`; the serial loop runs at the same speed as the
C version in `benchmarks/c/entities.c`). The work per element is small, so memory bandwidth
limits the speed-up; heavier per-element work scales better.
