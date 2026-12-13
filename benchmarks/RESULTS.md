# Benchmark results

Measured 2026-12-13 on Apple M4 (10 cores), Darwin 27.2.0; Apple clang version 21.0.0 (clang-2100.4.1.1); Python 3.13.5.

System load average when the run finished: 4.2 (1 min). Background load makes the absolute times noisy; Soarer and C runs are interleaved, so their ratio is less affected.

Wall-clock time per program run, median of 11 runs after one warm-up run (Python: median of up to 3). Lower is better. Includes process start-up.

| benchmark | what it measures | Soarer (release) | C (clang -O2) | Python 3 | Soarer / C |
|---|---|---:|---:|---:|---:|
| fib | recursive calls, fib(35) | 0.019 s | 0.019 s | 0.795 s | 0.98x |
| sieve | sieve of Eratosthenes to 20M (bool list) | 0.039 s | 0.029 s | 2.206 s | 1.33x |
| nbody | 5-body simulation, 2M steps (f64 math) | 0.103 s | 0.089 s | 6.242 s | 1.16x |
| sort | sort 2M integers (Soarer: prelude introsort, comparison inlined; C: libc qsort with a comparison callback; Python: timsort) | 0.138 s | 0.206 s | 0.968 s | 0.67x |
| strings_maps | 1M string concatenations + hash-map counts; join/split 200k items | 0.083 s | 0.091 s | 0.340 s | 0.91x |
| entities | 1M entity update, 30 steps (Soarer also runs 30 parallel steps) | 0.110 s | 0.072 s | 7.187 s | 1.53x |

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
serial:   2.19 ms/step
parallel: 0.98 ms/step
check: 3.0
```
c:
```
serial:   2.13 ms/step
check: 17
```
python:
```
serial:   230.20 ms/step 
check: 17
```
