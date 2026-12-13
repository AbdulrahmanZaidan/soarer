# Keyword reference

Every Soarer keyword, what it does, and a short example. Keywords are reserved: they cannot
be used as variable, field or parameter names (the compiler says so and suggests another
name), but they may be used as task names inside a type (`task free()`).

| Keyword | Purpose |
|---|---|
| `show` | print values to standard output, separated by spaces, followed by a newline |
| `ask` | print a prompt and read a line of input `into` a variable |
| `into` | names the target of `ask` |
| `when` | conditional statement or expression |
| `otherwise` | the else branch of `when` (`otherwise when` chains) |
| `loop` | the loop statement (`times`, `from ... to/until`, `while`, `until`) |
| `times` | `loop N times` |
| `from` | start of a counted loop; also inheritance: `object Dog from Animal` |
| `to` | inclusive end of a counted loop |
| `until` | exclusive end of a counted loop, or `loop until condition` |
| `while` | `loop while condition` |
| `by` | step of a counted loop |
| `each` | iterate over a list, map, set, range, string or channel |
| `in` | separates `each` variables from the collection |
| `task` | declares a function, method or lambda |
| `give` | returns a value from a task |
| `stop` | leaves the innermost loop |
| `skip` | continues with the next iteration |
| `use` | imports a module |
| `fixed` | declares a constant |
| `object` | declares a reference type |
| `shape` | declares a value type |
| `choices` | declares an enumeration (variants may carry data) |
| `trait` | declares a set of tasks a type can implement |
| `alias` | names a type |
| `empty` | the missing value of an optional type |
| `wait` | waits for a `Future`'s result, or sleeps for some seconds |
| `spawn` | runs a task on a new thread |
| `address` | takes a pointer to a variable |
| `value` | reads or writes the target of a pointer |
| `alloc` | allocates memory manually (`unsafe`) |
| `free` | releases manually allocated memory (`unsafe`) |
| `ref` | passes a parameter by reference |
| `sizeof` | size of a type in bytes |
| `unsafe` | block that allows raw memory operations and C pointers |
| `foreign` | declares functions implemented in C |
| `match` | pattern matching statement or expression |
| `default` | the catch-all arm of `match` |
| `attempt` | runs code that may fail |
| `recover` | handles the error from `attempt` |
| `fail` | raises a recoverable error |
| `defer` | runs a statement when the current block exits |
| `parallel` | runs loop iterations or statements on several cores |
| `end` | closes a block |
| `and`, `or`, `not` | boolean operators (short-circuiting) |
| `is` | type test and narrowing (`x is str`, `x is empty`) |
| `as` | numeric conversion and type casts |
| `true`, `false` | booleans |
| `me` | the current instance inside an object's tasks |
| `yield` | produces the next value of a generator task |

## Examples

### show, ask, into

```soarer
show "Hello World"
ask "Name?" into name
ask "How many?" into count: int
show "Hello $name, you asked for", count
```

### when, otherwise

```soarer
temp = 18
when temp > 25
    show "hot"
otherwise when temp > 15
    show "mild"
otherwise
    show "cold"
end
show when temp > 15 => "jacket optional" otherwise "bring a jacket"
```

### loop, times, from, to, until, while, by, stop, skip

```soarer
loop 2 times
    show "again"
end
loop i from 1 to 10 by 3
    when i == 7
        skip
    end
    show i
end
k = 0
loop while true
    k += 1
    when k == 3
        stop
    end
end
loop until k == 0
    k -= 1
end
show k
```

### each, in

```soarer
each fruit in ["apple", "pear"]
    show fruit
end
each i in 1..3
    show i
end
```

### task, give

```soarer
task area(w: float, h: float) -> float
    give w * h
end
square = task(x: int) -> int => x * x
show area(2.0, 3.0), square(4)
```

### use, fixed

```soarer
use math
fixed GRAVITY = 9.81
show GRAVITY * 2.0, sqrt(GRAVITY)
```

### object, shape, choices, empty, me

```soarer
object Counter
    count: int = 0
    task bump() -> Counter
        count += 1
        give me
    end
end

shape Size
    w: int
    h: int
end

choices Light
    Red
    Yellow
    Green
end

c = Counter()
c.bump().bump()
best: Size? = empty
best = Size(3, 4)
show c.count, best ?? Size(0, 0), Light.Green
```

### match, default

```soarer
choices Cmd
    Move(dx: int, dy: int)
    Say(text: str)
    Quit
end

task run(c: Cmd) -> str
    give match c
        Move(dx, dy) => "move $dx,$dy"
        Say(t) => "say $t"
        default => "bye"
    end
end
show run(Cmd.Move(1, 2)), run(Cmd.Say("hi")), run(Cmd.Quit)
```

### attempt, recover, fail, defer

```soarer
task withdraw(balance: int, amount: int) -> int
    when amount > balance
        fail "insufficient funds"
    end
    give balance - amount
end

task demo()
    defer show "done"
    attempt
        show withdraw(100, 30)
        show withdraw(100, 300)
    recover e
        show "could not withdraw: ${e.message}"
    end
end
demo()
```

### parallel, spawn, wait

```soarer
squares: [int] = [0, 0, 0, 0, 0, 0, 0, 0]
parallel each i, s in squares
    squares[i] = i * i
end
show squares

job = spawn(() => sum(range_list(1, 1000)))
show wait job
wait 0.01          -- sleep 10 ms
```

### address, value, ref, alloc, free, sizeof, unsafe

```soarer
task reset(ref n: int)
    n = 0
end

score = 99
reset(score)
p = address score
value p = 7
show score, sizeof(int), sizeof(float)

unsafe
    buf = alloc int
    value buf = 123
    show value buf
    free buf
end
```

### foreign

```soarer
foreign "c"
    @cname("abs") task c_abs(x: i32) -> i32
end
show c_abs(-5)
```

### yield

```soarer
task evens(limit: int)
    loop i from 0 to limit by 2
        yield i
    end
end
each e in evens(6)
    show e
end
```

### end

Every block (`when`, `loop`, `each`, `task`, `object`, `shape`, `choices`, `trait`,
`match`, `attempt`, `unsafe`, `parallel`, `foreign`) is closed by `end`. A missing `end`
is reported at the line where the block was opened.
