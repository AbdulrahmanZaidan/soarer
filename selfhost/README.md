# The self-hosted Soarer compiler

This folder holds the Soarer compiler written in Soarer. It is being ported piece by
piece from the bootstrap compiler in `compiler/soarer/` (Python). Each piece must give
exactly the same results as the Python piece before the next one starts.

| Part | File | Status |
|---|---|---|
| Lexer | [lexer.soar](lexer.soar), [unicode.soar](unicode.soar) | Done: identical to the Python lexer on every `.soar` file in the repository, on edge cases and on random inputs |
| Parser | | Next |
| Type checker | | Not started |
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

## Speed

On 3.7 MB of Soarer source (965,801 tokens), the Soarer lexer in a release build takes
177 ms; the Python lexer takes 1,669 ms (Apple M4, one run each).

## Unicode tables

Names may use letters and digits from any script. [`unicode.soar`](unicode.soar) lists
those code points as ranges. It is generated from the Unicode database of the Python
that runs [`tools/gen_unicode_tables.py`](../tools/gen_unicode_tables.py), so that it
matches the bootstrap compiler.
