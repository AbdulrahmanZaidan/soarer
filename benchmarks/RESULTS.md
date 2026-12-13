# Benchmark results

Measured 2026-12-13 on Apple M4 (10 cores), Darwin 27.2.0; Apple clang version 21.0.0 (clang-2100.4.1.1); rustc 1.100.1 (20ddd0171 2026-11-25) (Homebrew); go version go1.27.5 darwin/arm64; Python 3.13.5.

System load average when the run finished: 3.5 (1 min). Background load makes the absolute times noisy; the compiled programs' runs are interleaved, so their ratios are less affected.

Wall-clock time per program run, median of 11 runs after one warm-up run (Python: median of up to 3). Lower is better. Includes process start-up.

| benchmark | Soarer (release) | C (clang -O2) | C++ (clang++ -O2) | Rust (opt-level=3) | Go | Python 3 | Soarer / C | Soarer / C++ | Soarer / Rust | Soarer / Go |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| fib | 0.027 s | 0.028 s | 0.027 s | 0.026 s | 0.034 s | 0.821 s | 0.98x | 1.03x | 1.06x | 0.81x |
| sieve | 0.041 s | 0.032 s | 0.032 s | 0.032 s | 0.051 s | 2.171 s | 1.26x | 1.27x | 1.28x | 0.81x |
| nbody | 0.108 s | 0.092 s | 0.092 s | 0.075 s | 0.099 s | 6.756 s | 1.17x | 1.17x | 1.45x | 1.09x |
| sort | 0.060 s | 0.197 s | 0.052 s | 0.034 s | 0.166 s | 0.955 s | 0.31x | 1.16x | 1.77x | 0.37x |
| strings_maps | 0.076 s | 0.085 s | 0.041 s | 0.071 s | 0.039 s | 0.320 s | 0.90x | 1.86x | 1.07x | 1.97x |
| entities | 0.061 s | 0.052 s | 0.075 s | 0.069 s | 0.087 s | 6.638 s | 1.16x | 0.81x | 0.88x | 0.70x |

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
serial:   1.74 ms/step
check: 17.0
```
c:
```
serial:   1.48 ms/step
check: 17
```
c++:
```
serial:   2.10 ms/step
check: 17
```
rust:
```
serial:   2.02 ms/step
check: 17
```
go:
```
serial:   2.54 ms/step
check: 17
```
python:
```
serial:   212.29 ms/step 
check: 17
```
