# Benchmark results

Measured 2026-12-13 on Apple M4 (10 cores), Darwin 27.2.0; Apple clang version 21.0.0 (clang-2100.4.1.1); Python 3.13.5.

System load average when the run finished: 3.1 (1 min). Background load makes the absolute times noisy; Soarer, C and C++ runs are interleaved, so their ratios are less affected.

Wall-clock time per program run, median of 11 runs after one warm-up run (Python: median of up to 3). Lower is better. Includes process start-up.

| benchmark | what it measures | Soarer (release) | C (clang -O2) | C++ (clang++ -O2) | Python 3 | Soarer / C | Soarer / C++ |
|---|---|---:|---:|---:|---:|---:|---:|
| fib | recursive calls, fib(35) | 0.021 s | 0.022 s | 0.021 s | 0.762 s | 0.96x | 0.99x |
| sieve | sieve of Eratosthenes to 20M (bool list) | 0.038 s | 0.030 s | 0.030 s | 2.263 s | 1.27x | 1.26x |
| nbody | 5-body simulation, 2M steps (f64 math) | 0.103 s | 0.089 s | 0.090 s | 6.329 s | 1.15x | 1.14x |
| sort | sort 2M integers (Soarer: prelude introsort; C: libc qsort with a comparison callback; C++: std::sort; Python: timsort) | 0.058 s | 0.198 s | 0.053 s | 0.923 s | 0.29x | 1.09x |
| strings_maps | 1M string concatenations + hash-map counts; join/split 200k items | 0.078 s | 0.085 s | 0.042 s | 0.328 s | 0.91x | 1.84x |
| entities | 1M entity update, 30 steps (Soarer also runs 30 parallel steps) | 0.097 s | 0.068 s | 0.072 s | 6.993 s | 1.42x | 1.35x |

Programs print their results so outputs can be compared below; the `entities` programs also report their own per-step timings.

The C++ versions use the standard library idiomatically (`std::vector`, `std::sort`, `std::unordered_map`, `std::string`). Rust and Go were not installed on the measuring machine, so they are not included.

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
python:
```
300 6733330
1288889 200000
```
### entities

soarer:
```
serial:   1.97 ms/step
parallel: 1.04 ms/step
check: 3.0
```
c:
```
serial:   2.10 ms/step
check: 17
```
c++:
```
serial:   1.77 ms/step
check: 17
```
python:
```
serial:   235.42 ms/step 
check: 17
```
