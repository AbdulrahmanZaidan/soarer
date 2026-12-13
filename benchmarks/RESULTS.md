# Benchmark results

Measured 2026-12-13 on Apple M4 (10 cores), Darwin 27.2.0; Apple clang version 21.0.0 (clang-2100.4.1.1); Python 3.13.5.

Wall-clock time per program run, median of 5 runs after one warm-up run (Python: median of up to 3). Lower is better. Includes process start-up.

| benchmark | what it measures | Mica (release) | C (clang -O2) | Python 3 | Mica / C |
|---|---|---:|---:|---:|---:|
| fib | recursive calls, fib(35) | 0.019 s | 0.019 s | 0.588 s | 0.97x |
| sieve | sieve of Eratosthenes to 20M (bool list) | 0.061 s | 0.028 s | 1.800 s | 2.17x |
| nbody | 5-body simulation, 2M steps (f64 math) | 0.135 s | 0.067 s | 5.050 s | 2.01x |
| sort | sort 2M integers (Mica: prelude quicksort; C: libc qsort; Python: timsort) | 0.219 s | 0.164 s | 0.760 s | 1.34x |
| strings_maps | 1M string concatenations + hash-map counts; join/split 200k items | 0.140 s | 0.070 s | 0.259 s | 2.00x |
| entities | 1M entity update, 30 steps (Mica also runs 30 parallel steps) | 0.071 s | 0.041 s | 6.652 s | 1.74x |

Programs print their results so outputs can be compared below; the `entities` programs also report their own per-step timings.

Rust and Go were not installed on the measuring machine, so they are not included.

### fib

mica:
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

mica:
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

mica:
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

mica:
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

mica:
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

mica:
```
serial:   1.3 ms/step
parallel: 0.82 ms/step
check: 3.0
```
c:
```
serial:   1.24 ms/step
check: 17
```
python:
```
serial:   231.68 ms/step 
check: 17
```
