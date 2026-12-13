# Benchmark results: Linux

Ubuntu 26.04 (arm64) in a Lima virtual machine (Apple Virtualization framework, 4 virtual CPUs) on the same Apple M4 as `RESULTS.md`. Rust and Go were not installed in the VM, and Python was skipped (`--no-python`). Regenerate inside Linux with `python3 benchmarks/run.py --no-python --out benchmarks/RESULTS-linux.md`.

Measured 2026-12-13 on Apple M4 host, VM with 4 cores, Linux 7.0.0-44-generic; Ubuntu clang version 21.1.8 (6ubuntu1); Python 3.14.4.

System load average when the run finished: 0.7 (1 min). Background load makes the absolute times noisy; the compiled programs' runs are interleaved, so their ratios are less affected.

Wall-clock time per program run, median of 11 runs after one warm-up run (Python: median of up to 3). Lower is better. Includes process start-up.

| benchmark | Soarer (release) | C (clang -O2) | C++ (clang++ -O2) | Rust (opt-level=3) | Go | Python 3 | Soarer / C | Soarer / C++ | Soarer / Rust | Soarer / Go |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| fib | 0.023 s | 0.024 s | 0.024 s | n/a | n/a | n/a | 0.94x | 0.94x |  |  |
| sieve | 0.081 s | 0.071 s | 0.071 s | n/a | n/a | n/a | 1.14x | 1.14x |  |  |
| nbody | 0.096 s | 0.088 s | 0.088 s | n/a | n/a | n/a | 1.09x | 1.09x |  |  |
| sort | 0.064 s | 0.217 s | 0.135 s | n/a | n/a | n/a | 0.30x | 0.47x |  |  |
| strings_maps | 0.065 s | 0.064 s | 0.056 s | n/a | n/a | n/a | 1.02x | 1.16x |  |  |
| entities | 0.068 s | 0.057 s | 0.059 s | n/a | n/a | n/a | 1.19x | 1.16x |  |  |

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
### entities

soarer:
```
serial:   1.91 ms/step
check: 17.0
```
c:
```
serial:   1.85 ms/step
check: 17
```
c++:
```
serial:   1.67 ms/step
check: 17
```
