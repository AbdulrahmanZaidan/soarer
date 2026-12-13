# The self-hosted Soarer compiler

This folder holds the Soarer compiler written in Soarer. It is being ported piece by
piece from the bootstrap compiler in `compiler/soarer/` (Python). Each piece must give
exactly the same results as the Python piece before the next one starts.

| Part | File | Status |
|---|---|---|
| Lexer | [lexer.soar](lexer.soar), [unicode.soar](unicode.soar) | Done: identical to the Python lexer on every `.soar` file in the repository, on edge cases and on random inputs |
| Parser | [parser.soar](parser.soar) | Done: identical syntax trees and diagnostics to the Python parser on every `.soar` file in the repository, on edge cases and on mutated programs |
| Type checker | | Next |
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

## Speed

On 3.7 MB of Soarer source (965,801 tokens, 19,860 top-level statements), in a release
build on an Apple M4 (one run each):

| | Soarer | Python |
|---|---|---|
| lexing | 177 ms | 1,669 ms |
| lexing and parsing | 415 ms | 4,098 ms |

## Unicode tables

Names may use letters and digits from any script. [`unicode.soar`](unicode.soar) lists
those code points as ranges. It is generated from the Unicode database of the Python
that runs [`tools/gen_unicode_tables.py`](../tools/gen_unicode_tables.py) (Unicode 15.1
today), so that it matches the bootstrap compiler run by that Python. It also holds the
lowercase, uppercase and titlecase tables the parser needs (a type name starting with a
lowercase letter gets a style warning; `[N]T` is a fixed array when `N` is all uppercase).
