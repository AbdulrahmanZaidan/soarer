# Benchmark results

Measured 2026-12-13 on Apple M4 (10 cores), Darwin 27.2.0; Apple clang version 21.0.0 (clang-2100.4.1.1); rustc 1.100.1 (20ddd0171 2026-11-25) (Homebrew); go version go1.27.5 darwin/arm64; Python 3.13.5.

System load average when the run finished: 4.0 (1 min). Background load makes the absolute times noisy; the compiled programs' runs are interleaved, so their ratios are less affected.

Wall-clock time per program run, median of 11 runs after one warm-up run (Python: median of up to 3). Lower is better. Includes process start-up.

| benchmark | Soarer (release) | C (clang -O2) | C++ (clang++ -O2) | Rust (opt-level=3) | Go | Python 3 | Soarer / C | Soarer / C++ | Soarer / Rust | Soarer / Go |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| fib | 0.019 s | 0.020 s | 0.018 s | 0.018 s | 0.023 s | 0.674 s | 0.95x | 1.04x | 1.06x | 0.84x |
| sieve | 0.034 s | 0.031 s | 0.031 s | 0.031 s | 0.047 s | 2.019 s | 1.11x | 1.12x | 1.10x | 0.74x |
| nbody | 0.078 s | 0.077 s | 0.078 s | 0.063 s | 0.081 s | 5.567 s | 1.01x | 1.01x | 1.25x | 0.97x |
| sort | 0.054 s | 0.184 s | 0.048 s | 0.031 s | 0.151 s | 0.853 s | 0.29x | 1.11x | 1.71x | 0.36x |
| strings_maps | 0.074 s | 0.081 s | 0.040 s | 0.068 s | 0.037 s | 0.302 s | 0.92x | 1.85x | 1.09x | 1.99x |
| entities | 0.059 s | 0.051 s | 0.058 s | 0.057 s | 0.086 s | 6.195 s | 1.16x | 1.01x | 1.03x | 0.68x |

What each benchmark measures:

- **fib**: recursive calls, fib(35)
- **sieve**: sieve of Eratosthenes to 20M (bool list)
- **nbody**: 5-body simulation, 2M steps (f64 math)
- **sort**: sort 2M integers (Soarer: runtime pattern-defeating quicksort; C: libc qsort with a comparison callback; C++: std::sort; Rust: sort_unstable; Go: slices.Sort; Python: timsort)
- **strings_maps**: 1M string concatenations + hash-map counts; join/split 200k items
- **entities**: 1M entity update, 30 serial steps (parallel version: benchmarks/micro/entities_parallel.soar)

Programs print their results so outputs can be compared below; the `entities` programs also report their own per-step timings.

The C++, Rust and Go versions use each language's standard library idiomatically (C++: `std::vector`, `std::sort`, `std::unordered_map`; Rust: `Vec`, `sort_unstable`, `HashMap` with its default SipHash hasher, safe indexing with bounds checks; Go: slices, `slices.Sort`, built-in `map`). No third-party crates or packages are used.

### fib

soarer:
```
9227465
```
c:
```
9227465
```
c++:
```
9227465
```
rust:
```
9227465
```
go:
```
9227465
```
python:
```
9227465
```
### sieve

soarer:
```
1270607
```
c:
```
1270607
```
c++:
```
1270607
```
rust:
```
1270607
```
go:
```
1270607
```
python:
```
1270607
```
### nbody

soarer:
```
-0.169075164
-0.169026286
```
c:
```
-0.169075164
-0.169026286
```
c++:
```
-0.169075164
-0.169026286
```
rust:
```
-0.169075164
-0.169026286
```
go:
```
-0.169075164
-0.169026286
```
python:
```
-0.169075164
-0.169026286
```
### sort

soarer:
```
true 1047 2147483573
```
c:
```
true 1047 2147483573
```
c++:
```
true 1047 2147483573
```
rust:
```
true 1047 2147483573
```
go:
```
true 1047 2147483573
```
python:
```
True 1047 2147483573
```
### strings_maps

soarer:
```
300 6733330
1288889 200000
```
c:
```
300 6733330
1288889 200000
```
c++:
```
300 6733330
1288889 200000
```
rust:
```
300 6733330
1288889 200000
```
go:
```
300 6733330
1288889 200000
```
python:
```
300 6733330
1288889 200000
```
### entities

soarer:
```
serial:   1.68 ms/step
check: 17.0
```
c:
```
serial:   1.50 ms/step
check: 17
```
c++:
```
serial:   1.73 ms/step
check: 17
```
rust:
```
serial:   1.66 ms/step
check: 17
```
go:
```
serial:   2.52 ms/step
check: 17
```
python:
```
serial:   246.44 ms/step 
check: 17
```
