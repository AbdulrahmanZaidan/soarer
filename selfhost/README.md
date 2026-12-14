# The self-hosted Soarer compiler

This folder holds the Soarer compiler written in Soarer. It was ported piece by piece
from the original compiler in `compiler/soarer/` (Python), and each piece had to give
exactly the same results as the Python piece before the next one started.

The Soarer compiler now builds itself from a seed with only clang (see
[Bootstrap](#bootstrap)), and `bin/soarer` uses it for `build`, `run`, `check`, `test`,
`new`, `add`, `remove`, `update`, `publish`, `format`, `lint`, `docs`, `repl`, `bench`,
`debug`, `profile` and `lsp` (the language server). The Python compiler stays as the
reference that every result is compared with, and as a way to recover
(`SOARER_USE_PYTHON=1`).

| Part | File | Status |
|---|---|---|
| Lexer | [lexer.soar](lexer.soar), [unicode.soar](unicode.soar) | Done: identical to the Python lexer on every `.soar` file in the repository, on edge cases and on random inputs |
| Parser | [parser.soar](parser.soar) | Done: identical syntax trees and diagnostics to the Python parser on every `.soar` file in the repository, on edge cases and on mutated programs |
| Type checker | [types.soar](types.soar), [loader.soar](loader.soar), [checker.soar](checker.soar) | Done: identical types, call kinds and diagnostics to the Python checker on every `.soar` file in the repository, on error cases and on mutated programs |
| LLVM IR generation | [codegen.soar](codegen.soar) | Done: byte-for-byte the same LLVM IR as the Python code generator on every `.soar` file in the repository, on cases and on mutated programs, in debug, release, debug-info and freestanding builds |
| Driver and CLI | [soarer.soar](soarer.soar) | Done: `build`, `run`, `check` and `test` give the same exit status, diagnostics and LLVM IR as the Python toolchain on every `.soar` file in the repository (debug and release) and on mutated programs |
| Formatter and linter | [fmt.soar](fmt.soar) | Done: `format` and `lint` give the same files, output and exit status as the Python toolchain on every `.soar` file in the repository and on mangled copies (`tests/selfhost/check_format.py`); about 18x faster |
| REPL | [soarer.soar](soarer.soar) | Done: `soarer repl` prints the same as the Python REPL on scripted sessions (`tests/selfhost/check_format.py`) |
| bench, debug, profile | [soarer.soar](soarer.soar) | Done: `bench FILE` times a release build; `debug` builds with DWARF and starts lldb/gdb; `profile` reports wall and CPU time and peak memory of the program itself (`process.measure`), with `sample` call stacks on macOS. `bench` without a file still runs the Python benchmark script |
| API documentation | [docgen.soar](docgen.soar) | Done: `soarer docs` writes the same pages as the Python toolchain for every `.soar` file in the repository (`tests/selfhost/check_format.py`) |
| Language server | [lsp.soar](lsp.soar) | Done: `soarer lsp` (`bin/soarer-lsp`) gives the same diagnostics, symbols, formatting, completion, hover and definitions as the Python server (`tests/selfhost/check_lsp.py`). Each document's analysis runs in a forked worker, so the server's memory stays flat |
| Projects and packages | [project.soar](project.soar) | Done: the `soarer.toml` reader, `soarer.lock`, SHA-256 checksums, the registry, and `new`, `add`, `remove`, `update` and `publish` write the same files as the Python toolchain |

## Bootstrap

[`bootstrap/build.sh`](../bootstrap/build.sh) builds the compiler with clang alone:

1. **Stage 0:** clang compiles the seed and the C runtime. The seed is the compiler's own
   LLVM IR for this CPU, in [`bootstrap/`](../bootstrap).
2. **Stage 1:** stage 0 compiles [`soarer.soar`](soarer.soar).
3. **Stage 2:** stage 1 compiles it again.

The script fails unless stages 1 and 2 produce the same IR and the same executable. It
installs the result as `build/soarer`, and says whether stage 2's IR is still exactly the
seed. [`tools/update_seed.sh`](../tools/update_seed.sh) regenerates the seeds after the
compiler changes. The IR does not depend on the operating system: macOS and Linux give
the same module. It depends only on the CPU, so there is one seed for ARM64 and one for
x86-64.

[`tests/selfhost/check_native.py`](../tests/selfhost/check_native.py) also bootstraps from
the Python compiler (stage 0 built by Python, then stages 1 and 2). It checks that all
three IR files and executables are identical, then compares `check` and `build` (debug
and release) with the Python toolchain on every program in the repository.
[`tests/fuzz/fuzz_native_driver.py`](../tests/fuzz/fuzz_native_driver.py) does the same
on mutated programs.

```bash
bootstrap/build.sh
```

```bash
python3 tests/selfhost/check_native.py
```

Measured on an Apple M4 (macOS, ARM64):

- `bootstrap/build.sh`: about 7 s. Stage 0 is built from the seed without optimization
  (about 1 s): it only has to compile stage 1, which generates exactly the same IR either
  way. Stages 1 and 2 are release builds of about 2 s each (see below).
- The same script under Rosetta with `SOARER_TARGET=x86_64-apple-macos11`: stages 1 and 2
  are x86-64 executables, identical to each other, and stage 2 generates exactly the
  x86-64 seed. That compiler passes the whole test suite (`bin/soarer test`, run through
  Rosetta).
- Linux (ARM64 and x86-64) runs the same bootstrap in CI. Windows is not supported: the
  runtime uses POSIX threads, files and processes.

Porting the driver found a bug in both checkers: `show []` and `show empty` (a value whose
type is never known) reached the code generator, which crashed the Python compiler. It is
now an error.


## How the lexer is checked

[`tests/selfhost/check_lexer.py`](../tests/selfhost/check_lexer.py) builds
[`lexdump.soar`](lexdump.soar) and compares its token dump with the Python lexer's on:

- every `.soar` file in the repository
- the edge cases in [`tests/selfhost/lex_cases/`](../tests/selfhost/lex_cases): escapes,
  interpolation, triple-quoted strings, every lexer error, non-ASCII names, number
  limits, CRLF line endings, and input that ends mid-token

It compares kinds, text, byte positions, bracket depth, spacing, literal values, string
parts and error messages. [`tests/fuzz/fuzz_selfhost_lexer.py`](../tests/fuzz/fuzz_selfhost_lexer.py)
does the same with random inputs. Both run in CI.

```bash
python3 tests/selfhost/check_lexer.py
```

```bash
python3 tests/fuzz/fuzz_selfhost_lexer.py 600 1
```

Porting the lexer found three problems in the Python lexer, all now fixed in both:

- `x = ²` crashed the compiler. `str.isdigit()` accepts `²`, which `int()` rejects.
  Number literals now use ASCII digits only.
- `"\x٣c"` meant `<`. Python's `int(s, 16)` also accepts other scripts' digits, spaces,
  signs and `_`. Escapes now take ASCII hex digits only.
- `\u{D800}` (a surrogate) was accepted, though it is not a valid character.

## How the parser is checked

[`tests/selfhost/check_parser.py`](../tests/selfhost/check_parser.py) builds
[`parsedump.soar`](parsedump.soar) and compares its output with the Python parser's on
every `.soar` file in the repository, the files in
[`tests/selfhost/parse_cases/`](../tests/selfhost/parse_cases) and each snippet of
[`_errors_expr.cases`](../tests/selfhost/parse_cases/_errors_expr.cases). The cases cover
every construct and every parser error, including recovery, unclosed blocks at the end of
the file, the 40-error limit, and speculative `f<T>(x)` parses that fail.

The dump writes each node with all its fields in the order of
[`compiler/soarer/syntax.py`](../compiler/soarer/syntax.py), byte positions, and every
error and warning with its help text and notes.
[`tests/fuzz/fuzz_selfhost_parser.py`](../tests/fuzz/fuzz_selfhost_parser.py) does the
same on real programs with random tokens deleted, repeated, swapped or inserted.

```bash
python3 tests/selfhost/check_parser.py
```

```bash
python3 tests/fuzz/fuzz_selfhost_parser.py 800 1
```

The syntax tree is made of one `Node` object type: a kind (the name of the Python class),
a span, and a few typed slots. `NODE_FIELDS` in `parser.soar` says which slot holds each of
a kind's fields.

Porting the parser found these problems, now fixed:

- `t.1e5` crashed the Python parser. It is now an error.
- The runtime printed `0.00001` as `0.00001` instead of `1e-05`, though its comment said it
  followed Python. Floats now print exactly like Python's `repr`.

## How the type checker is checked

The checker is the largest part (about 5,000 lines of Python). It was ported in two stages,
each compared with the Python checker before the next one started:

- [`loader.soar`](loader.soar): finding, reading and parsing every module a program uses
  (`use` by name or by file, the standard library, the prelude), in dependency order
- [`types.soar`](types.soar): the semantic types, symbols, scopes, the checker's syntax tree
  (the parser's tree plus the file it came from and room for what the checker finds) and
  its diagnostics
- [`checker.soar`](checker.soar): collecting each module's declarations (with `@on(...)`),
  linking objects to their base objects, resolving every type expression (generics,
  aliases, module-qualified names, vectors, `Weak`, unions, fixed arrays), `choices` and
  their values, constant folding, unification, and the "did you mean" suggestions (stage 1)
- the rest of [`checker.soar`](checker.soar) (stage 2): every statement and expression,
  calls with overloads, named, `ref` and spread arguments, generic tasks and objects
  (instantiated on use), methods, `init`, `drop` and virtual tasks, traits, `choices`
  patterns and exhaustive `match`, narrowing after `when x != empty` and `x is T`,
  conversions, vectors, every built-in task and method, closures and what they capture,
  `parallel` data races, generators, `defer`, `attempt`, which tasks may fail, and the
  lints (unused names, unreachable code, reference cycles between objects)

[`tests/selfhost/check_checker.py`](../tests/selfhost/check_checker.py) builds
[`checkdump.soar`](checkdump.soar), which checks each whole program and prints every
declaration with the types it names, every task instance with the type of each expression
in its body and what the checker decided about it (the kind of call, member, index, cast or
conversion), every type's fields and default values, and every diagnostic in order. It
compares that with the same dump from the Python checker on every `.soar` file in the
repository and the cases in [`tests/selfhost/check_cases/`](../tests/selfhost/check_cases),
which reach most of the checker's errors (each Python error site was counted as reached or
not while writing them; the ones left are mostly checks that an earlier check always
pre-empts). [`tests/fuzz/fuzz_selfhost_checker.py`](../tests/fuzz/fuzz_selfhost_checker.py)
does the same on real programs whose names, numbers, operators and literals are replaced,
and whose lines are repeated or removed.

```bash
python3 tests/selfhost/check_checker.py
```

```bash
python3 tests/fuzz/fuzz_selfhost_checker.py 600 1
```

Soarer's maps do not keep the order keys were added in, and Python's dicts do; where that
order shows (the order of diagnostics, of "did you mean" candidates), the Soarer side keeps
a list of the keys next to the map. "Did you mean" lowercases ASCII letters only, so its
suggestions can differ from Python's for names with other uppercase letters.

Porting the checker found these problems, now fixed:

- Constant folding and the generated code disagreed: `fixed A = 1 << 70` folded to `0` but
  the same shift at runtime gives `64`; `-7.5 % 2.0` folded to `0.5` (Python's `%`) instead of
  `-1.5` (C's `fmod`); large integer division went through floats and lost digits, which
  could give a fixed array the wrong size. Folding now computes exactly what the generated
  code computes, and leaves anything that would overflow to the generated code.
- Assigning to a narrowed variable (`when x != empty` then `x = 5`, or `x += 5`) made
  invalid LLVM IR or an internal compiler error.
- A `choices` value that does not fit its underlying type (`B = 256` in `choices Small: u8`)
  was silently truncated. It is now an error.
- An override without parameter types (`task speak(x)` overriding `speak(x: int)`), called
  through the base type, made the checker hang after reporting the error.
- `@cname(x)` with a name instead of a string crashed the checker. It is now an error.
- "Did you mean" could suggest different names from one run to the next when two were
  equally close, and the names in `parallel` data-race errors came out in a different order
  each run: both came from iterating Python sets. They are sorted or kept in order now.

## How the code generator is checked

The code generator was ported in pieces (the type layouts, reference counting, functions
and statements, expressions and calls, `each`, the built-in tasks and methods, `match`
and patterns, `attempt`, generators, `parallel`, SIMD vectors, debug info, freestanding
objects). While a piece was missing, a task that needed it was left out of its module, and
the comparison went function by function, with block labels, string constants and
metadata numbers replaced by what they stand for.

Now nothing is left out, and [`tests/selfhost/check_codegen.py`](../tests/selfhost/check_codegen.py)
builds [`cgdump.soar`](cgdump.soar) and checks that each whole module is identical to the
Python one, on every `.soar` file in the repository and the cases in
[`tests/selfhost/codegen_cases/`](../tests/selfhost/codegen_cases) (every built-in method,
`match` on each kind of pattern, type tests and downcasts, `attempt`, generators,
`parallel`, vectors). It runs in four modes, all in CI: debug (the default), `--nodebug`
(a release build's module), `--dwarf` (debug info) and `--freestanding`.
[`tests/fuzz/fuzz_selfhost_codegen.py`](../tests/fuzz/fuzz_selfhost_codegen.py) does the
same on real programs with one or two numbers, operators or values replaced, or a line
repeated; about a third of the mutants still compile.

```bash
python3 tests/selfhost/check_codegen.py --strict
```

```bash
python3 tests/fuzz/fuzz_selfhost_codegen.py 300 1
```

## Speed

On 3.7 MB of Soarer source (965,801 tokens, 19,860 top-level statements), in a release
build on an Apple M4 (one run each):

| | Soarer | Python |
|---|---|---|
| lexing | 177 ms | 1,669 ms |
| lexing and parsing | 415 ms | 4,098 ms |

Loading and type-checking a whole program (lexing and parsing included), fastest of five
runs, same machine:

| Program | Soarer | Python |
|---|---|---|
| [`checker.soar`](checker.soar) and the modules it uses (592 task instances) | 97 ms | 623 ms |
| [`parser.soar`](parser.soar) and the modules it uses (231 task instances) | 29 ms | 174 ms |

Loading, checking and generating the LLVM IR of a whole program (a debug build's module),
fastest of five runs, same machine. The Soarer times include starting the process; both
sides give the same module:

| Program | Functions | IR | Soarer | Python |
|---|---|---|---|---|
| [`cgdump.soar`](cgdump.soar) and the modules it uses | 1,016 | 11.4 MB | 353 ms | 3,322 ms |
| [`checkdump.soar`](checkdump.soar) and the modules it uses | 697 | 7.0 MB | 220 ms | 2,084 ms |
| [`parsedump.soar`](parsedump.soar) and the modules it uses | 228 | 2.0 MB | 64 ms | 526 ms |

Whole commands, fastest of three runs, same machine. Building includes clang compiling
the IR and linking:

| Command | Soarer (`build/soarer`) | Python |
|---|---|---|
| `check selfhost/soarer.soar` (the whole compiler) | 0.20 s | 3.12 s |
| `build examples/hello.soar` | 0.08 s | 0.21 s |
| `build --release selfhost/soarer.soar` | 6.97 s (5.38 s after constant tables, see [performance](../docs/performance.md)) | 9.14 s |
| `test` (59 test programs, debug) | 1.3 to 2.0 s | 3.4 to 3.6 s |

Large programs are compiled in parts at the same time: debug builds as independent
modules, and release builds with ThinLTO, which still inlines across parts. A release build
of the compiler now takes about 2.0 s, and a debug build about 1.3 s (see
[the performance log](../docs/performance.md)).

## Unicode tables

Names may use letters and digits from any script. [`unicode.soar`](unicode.soar) lists
those code points as ranges. It is generated from the Unicode database of the Python
that runs [`tools/gen_unicode_tables.py`](../tools/gen_unicode_tables.py) (Unicode 15.1
today), so that it matches the bootstrap compiler run by that Python. It also holds the
lowercase, uppercase and titlecase tables the parser needs (a type name starting with a
lowercase letter gets a style warning; `[N]T` is a fixed array when `N` is all uppercase).
