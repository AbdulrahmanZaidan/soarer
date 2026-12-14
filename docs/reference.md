# Soarer language reference

This is the reference for Soarer 0.1. Every complete `soarer` code block in this document is
compiled by the test suite (`tests/tools/check_docs.py`), so the examples stay correct.

## 1. Source files

- Source files are UTF-8 text with the extension `.soar`.
- Statements end at the end of a line. Inside `()`, `[]` and `{}`, and after a binary
  operator or a comma, a statement continues onto the next line.
- Blocks are opened by a keyword (`when`, `loop`, `each`, `task`, `object`, ...) and closed
  with `end`. Indentation is not significant, but `soarer format` normalises it to 4 spaces.
- Comments start with `--` and run to the end of the line.
- Semicolons are not used; the compiler reports an error with a fix if it sees one.

## 2. Values and variables

```soarer
name = "Alex"            -- type inferred: str
health: int = 100        -- explicit type
fixed MAX_SPEED = 300.0  -- a constant; assigning to it is a compile error
score = 0
score += 10
show name, health, MAX_SPEED, score
```

A variable is declared by its first assignment. Assigning a value of a different type later
is an error; use a union type (`int | str`) if a variable must hold either.

### Literals

| Kind | Examples |
|---|---|
| integers | `42`, `-7`, `1_000_000`, `0xFF`, `0b1010` |
| floats | `3.14`, `1.0e-3`, `2.5 as f32` |
| booleans | `true`, `false` |
| characters | `'A'`, `'\n'` |
| strings | `"Hello $name, ${x + 1}"`, `r"raw \n"`, `"""multi-line"""` |
| lists | `[1, 2, 3]`, `[]` |
| maps | `{"a": 1, "b": 2}`, `{}` (with a declared type) |
| sets | `{1, 2, 3}` |
| tuples | `(1, "one")` |
| ranges | `1..10` (inclusive), `0..<10` (exclusive) |
| missing value | `empty` |

String interpolation inserts `$name` or `${expression}` and converts the value with its
`text()` task if it has one.

Lexical rules:

- **Names** start with a letter or `_` and continue with letters, digits or `_`. Letters
  and digits may come from any script (`café`, `مرحبا`, `x²`).
- **Number literals** use the ASCII digits `0`-`9`, with `_` allowed among the digits
  (`1_000_000`), and `0x`, `0b` and `0o` prefixes for hexadecimal, binary and octal. A
  literal takes no type suffix: write `2.5 as f32`.
- **Escapes** in strings and characters: `\n \t \r \0 \\ \" \' \$ \e`, `\xHH` (two hex digits:
  the character with that code, below 256) and `\u{H...}` (one to eight hex digits: a
  Unicode scalar value, so not a surrogate and at most `10FFFF`). Hex digits are ASCII.
- Line endings `\r\n` and `\r` read as `\n`.

## 3. Types

| Type | Meaning |
|---|---|
| `int` | 64-bit signed integer (alias of `i64`) |
| `i8 i16 i32 i64`, `u8 u16 u32 u64` | sized integers |
| `float` | 64-bit IEEE float (alias of `f64`); `f32` is single precision |
| `bool`, `char` | boolean; Unicode scalar value |
| `str` | immutable UTF-8 text, reference counted |
| `[T]` | growable list |
| `[N]T` | fixed-size array stored inline |
| `f32x4 f64x2 i32x4 u8x16` ... | SIMD vector: lanes of one number type in a 128-bit register ([below](#simd-vectors)) |
| `{K: V}` | hash map |
| `{T}` | hash set |
| `(A, B)` | tuple |
| `T?` | optional: a `T` or `empty` |
| `A \| B` | union |
| `task(A, B) -> R` | function value |
| `*T` | pointer (taking one is safe; using raw ones needs `unsafe`) |
| `Future<T>`, `Channel<T>` | concurrency handles |
| `Generator<T>` | lazy sequence produced by a task that uses `yield` |
| `Weak<T>` | reference to an object that does not keep it alive (`get()` gives `T?`, `alive()`, `clear()`) |
| `rawptr`, `cstr` | C interop types (only meaningful in `unsafe`/`foreign` code) |

Numeric limits are written `int.max`, `u8.min`, `float.epsilon`, and so on.

Conversions between numeric types are explicit with `as`. In debug builds, integer
overflow panics; `x as u8` truncates on purpose.

Float arithmetic is IEEE 754, with one exception that follows C compilers: on 64-bit ARM,
a multiply and an add or subtract written in one expression (`a * b + c`, `c - a * b`,
`x += a * b`) is a fused multiply-add, rounded once instead of twice. It is faster and
slightly more accurate, but the last digit can differ from an x86_64 build. Write the
product to a variable first (`p = a * b` then `p + c`) to get two roundings everywhere.

```soarer
a: u8 = 250
b = a as int + 10
c = 3.99 as int
show b, c, int.max, 7 / 2, 7.0 / 2.0, 2 ** 10
```

Aliases name a type: `alias Id = int`.

### SIMD vectors

A vector type is a number type, `x`, and a lane count, with 128 bits in total:
`f32x4`, `f64x2`, `i8x16`, `i16x8`, `i32x4`, `i64x2`, `u8x16`, `u16x8`, `u32x4`, `u64x2`
(and the 64-bit `f32x2`, `i32x2`, `i16x4`, `u8x8` ...). A vector is a plain value like a
number: it lives in a register, costs no allocation, and can be stored in variables,
fields, lists and maps. Arithmetic works on all lanes at once and compiles to one SSE or
NEON instruction.

```soarer
a = f32x4(1.0, 2.0, 3.0, 4.0)
b = f32x4(0.5)                        -- one value: every lane
show a + b, a * 2.0, -a               -- lane by lane; a plain number is used in every lane
show a.sum(), a.dot(a), a.max()       -- across the lanes
show a.sqrt(), a.min(b), a.fma(b, a)  -- fma: a * b + a with one rounding
c = a.with(0, 9.0)                    -- copy with one lane changed
c[3] = -1.0                           -- or change a lane of a variable
show c, c[3], c.abs(), a == c

xs: [f32] = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
v = f32x4.load(xs, 2)                 -- xs[2], xs[3], xs[4], xs[5]
(v * 10.0).store(xs, 0)
show xs
```

Operators: `+ - *` on every vector, `/` on float vectors, `& | ^ ~` on integer vectors,
unary `-` on signed and float vectors, and `==`/`!=`, which compare the whole vector.
Integer lanes wrap around on overflow, like the hardware instructions, in every build
mode. Methods: `sum min max dot` (across the lanes), `min(w) max(w) clamp(lo, hi) abs`
(lane by lane), `sqrt floor ceil round fma(b, c)` (float vectors), `with(i, x)`,
`store(list, i)` and `lanes()` (a list of the lanes); `T.load(list, i)` reads `lanes`
values starting at `i`. Lane indices and loads/stores are bounds-checked in every
build mode.

Why at most 128 bits: SSE2 and NEON, the baseline of every 64-bit x86 and ARM processor,
have 128-bit registers, so these types run natively everywhere. Their 16-byte
alignment is also what `malloc` guarantees, so a vector in a list or an object is always
aligned. For wider data, use two vectors. LLVM also vectorizes plain loops on its own;
vector types are for when you want that guaranteed.

### Optionals and unions

```soarer
task find(xs: [str], target: str) -> int?
    each i, x in xs
        when x == target
            give i
        end
    end
    give empty
end

names = ["ada", "lin"]
idx = find(names, "lin")
when idx != empty
    show "found at ${idx + 1}"   -- inside this branch `idx` is an int
end
show find(names, "bob") ?? -1     -- `??` supplies a default

v: int | str = 5
v = "five"
when v is str
    show v.upper()
end
```

Using an optional without checking it is a compile error; checking with `when x != empty`,
`when x is empty ... give`, or `??` narrows it.

## 4. Output and input

```soarer
show "Hello World"
show "a", 1, 2.5          -- several values separated by spaces
ask "Your name?" into name          -- reads a line into a new str variable
ask "Your age?" into age: int       -- re-asks until a whole number is entered
show "Hi $name, next year you will be ${age + 1}"
```

At end of input, `ask` gives `""` for text and `0` for numbers.

## 5. Control flow

### Conditions

```soarer
health = 35
when health > 50
    show "Healthy"
otherwise when health > 20
    show "Hurt"
otherwise
    show "Critical"
end

when health < 50 => show "low"                          -- one-line form
label = when health > 50 => "ok" otherwise "danger"     -- as an expression
show label
grade = when health > 90 => "A"                          -- long ones continue on
    otherwise when health > 30 => "B"                    -- lines that start with
    otherwise "C"                                        -- `otherwise`
show grade
```

Conditions must be `bool`; `when count` with an `int` is a type error with a hint.

### Loops

```soarer
loop 3 times
    show "Hi"
end

loop i from 1 to 5          -- inclusive
    show i
end
loop i from 0 until 5       -- exclusive
    show i
end
loop i from 10 to 0 by -5
    show i
end

n = 0
loop while n < 3
    n += 1
end
loop until n == 0
    n -= 1
end

each item in ["a", "b"]
    show item
end
each i, item in ["a", "b"]  -- with index
    show i, item
end
each key, val in {"x": 1}
    show key, val
end
```

`stop` leaves the innermost loop and `skip` continues with its next iteration.

### Match

```soarer
task classify(n: int) -> str
    give match n
        0 => "zero"
        1, 2, 3 => "small"
        4..9 => "medium"
        x when x < 0 => "negative"
        default => "large"
    end
end
show classify(2), classify(-4), classify(50)
```

Match arms can test literals, ranges, several values, `choices` variants (with payloads),
types (`s: str => ...`), and guards (`when`). A `match` on a `choices` type or a union must
cover every case or have a `default`; the compiler lists the missing cases.

## 6. Tasks (functions)

```soarer
task add(a: int, b: int) -> int
    give a + b
end

task greet(name: str, greeting: str = "Hello") -> str => "$greeting, $name!"

task total(nums: int...) -> int     -- variadic
    t = 0
    each n in nums
        t += n
    end
    give t
end

task double_all(ref xs: [int])      -- `ref` parameters can be modified in place
    each i, x in xs
        xs[i] = x * 2
    end
end

show add(2, 3), greet("Ann"), greet("Bo", greeting: "Hi"), total(1, 2, 3)
nums = [1, 2]
double_all(nums)
show nums
```

- `give` returns a value; a task without `-> T` returns nothing.
- Parameter types may be left out; the task is then generic over them (`task add(a, b)`).
- Tasks can be nested, are values (`f = add`), and lambdas are written `x => x * 2` or
  `task(x: int) -> int ... end`. Lambdas capture variables by reference.
- Generic tasks: `task largest<T: Comparable>(xs: [T]) -> T`. Built-in constraints are
  `Comparable`, `Number`, `Hashable`, and any `trait`.

## 7. Errors

Recoverable errors use `fail` and `attempt`/`recover`. A task that can fail is inferred from
its body; callers either handle the error or pass it on automatically.

```soarer
task parse_age(text: str) -> int
    n = text.toInt()          -- fails with an error if the text is not a number
    when n < 0
        fail "not a valid age: $text"
    end
    give n
end

attempt
    show parse_age("41")
    show parse_age("old")
recover err
    show "error: ${err.message}"
end

task work()
    defer show "cleanup runs last"
    show "working"
end
work()
```

- An error that is not recovered stops the program with exit code 1 and a message.
- `fail` accepts a string or an object that derives from `Error`.
- `defer` runs a statement when the enclosing block exits, by any route.
- Bugs (out-of-bounds index, division by zero, overflow in debug builds, unwrapping
  `empty`) are *panics*: the program prints the location and a stack trace and exits with
  code 101. Panics cannot be recovered.

## 8. Objects, shapes, choices and traits

```soarer
object Player
    name: str
    health: int = 100

    task hurt(amount: int)
        health -= amount            -- fields are in scope; `me` is the instance
    end

    task text() -> str => "Player($name, $health)"
end

shape Point                         -- a value type: copied on assignment
    x: float
    y: float
    task +(o: Point) -> Point => Point(x + o.x, y + o.y)
end

choices Shape
    Circle(radius: float)
    Square(side: float)
    Dot

    task is_round() -> bool
        give match me
            Circle(r) => true
            default => false
        end
    end
end

trait Named
    task name_of() -> str
    task shout() -> str => name_of().upper()     -- default implementation
end

object Hero from Player, Named
    task name_of() -> str => name
end

p = Player("Alex")
p.hurt(30)
show p
show Point(1.0, 2.0) + Point(3.0, 4.0)
s = Shape.Circle(2.0)
area = match s
    Circle(r) => 3.14159 * r * r
    Square(a) => a * a
    Dot => 0.0
end
show area, s.is_round()
h = Hero("Zed")
show h.shout()
```

- `object` types are reference types: assignment shares the same object, and it is freed
  when the last reference goes away. `shape` types are value types stored inline.
- Construct with the type name: positional arguments fill fields without defaults in
  order, or write a custom `task init(...)`. Optional (`T?`) and `Weak<T>` fields that
  are not given start out `empty`.
- `task drop()` runs when an object is freed (deterministically).
- `object A from B` inherits fields and tasks from object `B`; tasks can be overridden and
  calls are dynamically dispatched. Listed traits must be implemented.
- Operators are defined with tasks named `+ - * / % == < [] ...`; `!=` and `>`/`<=`/`>=`
  are derived from `==` and `<`.
- `text()` controls how a value is shown; shapes and choices get one automatically.
- `choices` types can have tasks too (after the choices); inside them `me` is the value,
  usually taken apart with `match me`.
- `==` compares lists, maps, sets, tuples, shapes and choices by their contents; objects
  are compared by identity unless they define `task ==`.
- Generic types: `object Stack<T> ... end`, used as `Stack<int>()`.

## 9. Collections

```soarer
nums = [5, 3, 8]
nums.push(1)
show nums.len, nums[0], nums.last(), nums.contains(8)
show nums[1..2]                     -- slicing copies a sub-list
sort(nums)
show nums, sum(nums), nums.map(x => x * 10)

ages: {str: int} = {"ann": 31}
ages["bo"] = 25
show ages.has("bo"), ages.get("cy") ?? 0, ages.keys()

seen = {1, 2}
seen.add(3)
show seen.has(3), seen.len
```

Indexing is bounds-checked in every build mode. Indexing a string `s[i]` gives the byte at
byte position `i` as a `u8`; use `s.chars()` for characters.

Built-in methods: lists have `push pop insert remove clear copy extend reverse contains
indexOf first last swap len isEmpty reserve resize view map filter sort reduce sum join
any all`; strings `upper lower trim contains startsWith endsWith find replace split repeat
chars bytes lines toInt toFloat len isEmpty`; maps `get set has remove keys values clear
len isEmpty`; sets `add has remove items clear len isEmpty`. The prelude adds `map filter
reduce sort sorted sort_by search zip enumerate reversed unique join sum product min max
min_of max_of clamp abs any all count find_first`.

## 10. Modules

```soarer
use math            -- the standard library module stdlib/math.soar
show sqrt(16.0), PI
```

`use name` looks for `name.soar` next to the importing file, then in the project's
dependencies (`soarer.toml`), then in the standard library. `use "path/file.soar"` imports
a file by relative path, and `use name as alias` qualifies names (`alias.thing`). Names
starting with `_` are private to their module.

## 11. Memory, pointers and unsafe code

See [memory.md](memory.md) for the full model. In short:

```soarer
x = 10
ptr = address x       -- pointer to x
value ptr = 50        -- write through it
show x, value ptr

unsafe
    q = alloc int     -- manual allocation
    value q = 42
    show value q, sizeof(int)
    free q
end
```

`address`, `value` and `ref` are safe when the compiler can prove the target outlives the
pointer; manual `alloc`/`free`, pointer casts and raw C pointers need an `unsafe` block.

## 12. Concurrency

See [concurrency.md](concurrency.md). `spawn` starts a task on a new thread and returns a
`Future`; `wait` gets its result; `parallel each`/`parallel loop` split iterations across
cores; `channel<T>(n)` passes messages; `Mutex` and `Atomic` are in the prelude. The
compiler rejects writes to shared variables from parallel iterations unless they write to
distinct list elements by the loop index.

## 13. Generators

A task that uses `yield` is a generator: calling it returns a `Generator<T>` without
running anything, and `each` runs the body step by step, pausing at every `yield`.

```soarer
task countdown(from_n: int) -> Generator<int>
    loop i from from_n to 1 by -1
        yield i
    end
end

each n in countdown(3)
    show n
end

task fibs()                       -- the return type can be inferred
    a = 0
    b = 1
    loop while true               -- infinite generators are fine
        yield a
        a, b = b, a + b
    end
end
each f in fibs()
    when f > 50 => stop           -- stopping early ends the generator cleanly
    show f
end
```

- The body runs only while the consumer is asking for the next value, so side effects
  interleave exactly as in a single-threaded program.
- When the consumer stops early or drops the generator, the body is unwound at its paused
  `yield` (its `defer` statements run and its values are released).
- A generator can be iterated once; iterating it again produces nothing. Stopping a loop
  early and starting another `each` over the same generator continues where it paused.
- An error that the body does not recover reaches the consumer like any other error, at
  the `each` loop; it can be handled there with `attempt ... recover`.
- Tasks of objects, shapes and `choices` can be generators. A generator from a shape or
  `choices` task works on its own copy of the value; one from an object task keeps the
  object alive. Block lambdas can be generators too:

  ```soarer
  step = 3
  multiples = task(n: int) -> Generator<int>
      loop i from 1 to n
          yield i * step
      end
  end
  each m in multiples(4)
      show m
  end
  ```

- Generators cannot take `ref` parameters (the generator may outlive the variable).
- A generator compiles to a stackless coroutine: the body becomes a state machine whose
  locals live in a small heap frame. Asking for the next value is one indirect call, about
  2.6 ns on an Apple M4 (`benchmarks/micro/generators.soar`). There is no thread or stack
  switch, and a generator may be passed to another thread between values.

## 14. Foreign functions (C interop)

```soarer
foreign "m"
    task cbrt(x: f64) -> f64
end
show cbrt(27.0)
```

`foreign "lib"` declares C functions from a library (`"c"`, `"m"`, `"SDL2"`,
`"framework:OpenGL"`, or a path to a `.a`/`.dylib`). `@cname("c_name")` maps a different C
symbol. Pointer and `cstr` arguments must be passed inside `unsafe`.

## 15. Program entry and exit

A file's top-level statements are the program. `args()` gives command-line arguments,
`env("NAME")` an environment variable, and `exit(code)` ends the program.

## 16. Not yet supported

These are planned and produce a clear compiler error today:

- reclaiming reference cycles automatically (see [memory](memory.md))

The [checklist](../CHECKLIST.md) has the full list of known gaps.
