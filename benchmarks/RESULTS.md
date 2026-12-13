# Benchmark results

Measured 2026-12-13 on Apple M4 (10 cores), Darwin 27.2.0; Apple clang version 21.0.0 (clang-2100.4.1.1); Python 3.13.5.

Wall-clock time per program run, median of 5 runs after one warm-up run (Python: median of up to 3). Lower is better. Includes process start-up.

| benchmark | what it measures | Soarer (release) | C (clang -O2) | Python 3 | Soarer / C |
|---|---|---:|---:|---:|---:|
| fib | recursive calls, fib(35) | 0.018 s | 0.020 s | 0.610 s | 0.92x |
| sieve | sieve of Eratosthenes to 20M (bool list) | 0.062 s | 0.026 s | 1.830 s | 2.40x |
| nbody | 5-body simulation, 2M steps (f64 math) | 0.140 s | 0.067 s | 5.160 s | 2.10x |
| sort | sort 2M integers (Soarer: prelude quicksort; C: libc qsort; Python: timsort) | 0.219 s | 0.164 s | 0.759 s | 1.33x |
| strings_maps | 1M string concatenations + hash-map counts; join/split 200k items | 0.144 s | 0.069 s | 0.256 s | 2.10x |
| entities | 1M entity update, 30 steps (Soarer also runs 30 parallel steps) | 0.068 s | 0.038 s | 6.018 s | 1.80x |

Programs print their results so outputs can be compared below; the `entities` programs also report their own per-step timings.

Rust and Go were not installed on the measuring machine, so they are not included.

### fib

soarer:
```
9227465
```
c:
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
python:
```
300 6733330
1288889 200000
```
### entities

soarer:
```
serial:   1.15 ms/step
parallel: 0.78 ms/step
check: 3.0
```
c:
```
serial:   1.05 ms/step
check: 17
```
python:
```
serial:   192.96 ms/step 
check: 17
```
