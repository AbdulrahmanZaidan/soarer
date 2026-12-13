# The self-hosted Soarer compiler

This folder holds the Soarer compiler written in Soarer. It is being ported piece by
piece from the bootstrap compiler in `compiler/soarer/` (Python). Each piece must give
exactly the same results as the Python piece before the next one starts.

| Part | File | Status |
|---|---|---|
| Lexer | [lexer.soar](lexer.soar), [unicode.soar](unicode.soar) | Done: identical to the Python lexer on every `.soar` file in the repository, on edge cases and on random inputs |
| Parser | [parser.soar](parser.soar) | Done: identical syntax trees and diagnostics to the Python parser on every `.soar` file in the repository, on edge cases and on mutated programs |
| Type checker | [types.soar](types.soar), [loader.soar](loader.soar), [checker.soar](checker.soar) | Done: identical types, call kinds and diagnostics to the Python checker on every `.soar` file in the repository, on error cases and on mutated programs. Not used by a compiler yet |
| LLVM IR generation | | Not started |
| Driver and CLI | | Not started |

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

## Unicode tables

Names may use letters and digits from any script. [`unicode.soar`](unicode.soar) lists
those code points as ranges. It is generated from the Unicode database of the Python
that runs [`tools/gen_unicode_tables.py`](../tools/gen_unicode_tables.py) (Unicode 15.1
today), so that it matches the bootstrap compiler run by that Python. It also holds the
lowercase, uppercase and titlecase tables the parser needs (a type name starting with a
lowercase letter gets a style warning; `[N]T` is a fixed array when `N` is all uppercase).
