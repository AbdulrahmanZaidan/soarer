# Benchmark results: x86-64 Linux

A GitHub-hosted `ubuntu-24.04` runner: a virtual machine with 4 virtual CPUs of an AMD
EPYC 9V74, shared with other jobs, so the absolute times are noisier than on a quiet
desktop; the compiled programs' runs are interleaved, so their ratios are steadier. Run
49534446844 of `.github/workflows/bench.yml` (started by hand with `gh workflow run
bench.yml`), at commit 9eae9a8.

The previous run (2026-12-14, an Intel Xeon 6975P-C runner, before the latest runtime and
compiler changes) had Soarer / C at 1.43x for `trees`, 1.73x for `records`, 1.15x for
`entities` and 1.28x for `ecs_world`. The two runs were on different CPUs, so only
their ratios are roughly comparable.

Measured 2026-12-15 on AMD EPYC 9V74 80-Core Processor (virtual machine) (4 cores), Linux 7.0.0-1020-azure; Ubuntu clang version 18.1.3 (1ubuntu1); rustc 1.100.1 (20ddd0171 2026-11-25); go version go1.26.11 linux/amd64; Python 3.12.3.

System load average when the run finished: 1.2 (1 min). Background load makes the absolute times noisy; the compiled programs' runs are interleaved, so their ratios are less affected.

Wall-clock time per program run, median of 11 runs after one warm-up run (Python: median of up to 3). Lower is better. Includes process start-up.

| benchmark | Soarer (release) | C (clang -O2) | C++ (clang++ -O2) | Rust (opt-level=3) | Go | Python 3 | Soarer / C | Soarer / C++ | Soarer / Rust | Soarer / Go |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| fib | 0.025 s | 0.025 s | 0.026 s | 0.025 s | 0.047 s | 1.013 s | 1.00x | 0.98x | 1.00x | 0.54x |
| sieve | 0.044 s | 0.040 s | 0.042 s | 0.042 s | 0.057 s | 2.079 s | 1.11x | 1.06x | 1.05x | 0.77x |
| nbody | 0.123 s | 0.121 s | 0.123 s | 0.087 s | 0.146 s | 8.986 s | 1.02x | 1.00x | 1.42x | 0.84x |
| sort | 0.053 s | 0.262 s | 0.137 s | 0.041 s | 0.193 s | 1.713 s | 0.20x | 0.38x | 1.29x | 0.27x |
| strings_maps | 0.068 s | 0.057 s | 0.062 s | 0.083 s | 0.057 s | 0.431 s | 1.19x | 1.10x | 0.82x | 1.20x |
| entities | 0.069 s | 0.067 s | 0.070 s | 0.069 s | 0.251 s | 11.523 s | 1.02x | 0.99x | 1.00x | 0.27x |
| trees | 0.278 s | 0.230 s | 0.295 s | 0.243 s | 0.378 s | 3.936 s | 1.21x | 0.94x | 1.14x | 0.73x |
| records | 0.270 s | 0.161 s | 0.233 s | 0.258 s | 0.207 s | 1.281 s | 1.67x | 1.16x | 1.05x | 1.30x |
| ecs_world | 0.069 s | 0.055 s | 0.059 s | 0.059 s | 0.087 s | 12.511 s | 1.27x | 1.17x | 1.18x | 0.80x |

What each benchmark measures:

- **fib**: recursive calls, fib(35)
- **sieve**: sieve of Eratosthenes to 20M (bool list)
- **nbody**: 5-body simulation, 2M steps (f64 math)
- **sort**: sort 2M integers (Soarer: runtime pattern-defeating quicksort; C: libc qsort with a comparison callback; C++: std::sort; Rust: sort_unstable; Go: slices.Sort; Python: timsort)
- **strings_maps**: 1M string concatenations + hash-map counts; join/split 200k items
- **entities**: 1M entity update, 30 serial steps (parallel version: benchmarks/micro/entities_parallel.soar)
- **trees**: binary trees: 29M nodes allocated, walked and freed (C: malloc/free; C++: unique_ptr; Rust: Box; Go: GC)
- **records**: 300k objects with strings and tag lists: grouped in a map, tags counted, groups sorted by price, 13.6 MB report
- **ecs_world**: ECS: 50k entities in sparse-set stores (std `ecs`), 300 frames of movement and damage, 35k despawns and respawns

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
serial:   1.57 ms/step
check: 17.0
```
c:
```
serial:   1.56 ms/step
check: 17
```
c++:
```
serial:   1.53 ms/step
check: 17
```
rust:
```
serial:   1.53 ms/step
check: 17
```
go:
```
serial:   7.40 ms/step
check: 17
```
python:
```
serial:   344.71 ms/step 
check: 17
```
### trees

soarer:
```
stretch tree of depth 17: 262143 nodes
65536 trees of depth 4: 2031616 nodes
16384 trees of depth 6: 2080768 nodes
4096 trees of depth 8: 2093056 nodes
1024 trees of depth 10: 2096128 nodes
256 trees of depth 12: 2096896 nodes
64 trees of depth 14: 2097088 nodes
16 trees of depth 16: 2097136 nodes
long-lived tree of depth 16: 131071 nodes
```
c:
```
stretch tree of depth 17: 262143 nodes
65536 trees of depth 4: 2031616 nodes
16384 trees of depth 6: 2080768 nodes
4096 trees of depth 8: 2093056 nodes
1024 trees of depth 10: 2096128 nodes
256 trees of depth 12: 2096896 nodes
64 trees of depth 14: 2097088 nodes
16 trees of depth 16: 2097136 nodes
long-lived tree of depth 16: 131071 nodes
```
c++:
```
stretch tree of depth 17: 262143 nodes
65536 trees of depth 4: 2031616 nodes
16384 trees of depth 6: 2080768 nodes
4096 trees of depth 8: 2093056 nodes
1024 trees of depth 10: 2096128 nodes
256 trees of depth 12: 2096896 nodes
64 trees of depth 14: 2097088 nodes
16 trees of depth 16: 2097136 nodes
long-lived tree of depth 16: 131071 nodes
```
rust:
```
stretch tree of depth 17: 262143 nodes
65536 trees of depth 4: 2031616 nodes
16384 trees of depth 6: 2080768 nodes
4096 trees of depth 8: 2093056 nodes
1024 trees of depth 10: 2096128 nodes
256 trees of depth 12: 2096896 nodes
64 trees of depth 14: 2097088 nodes
16 trees of depth 16: 2097136 nodes
long-lived tree of depth 16: 131071 nodes
```
go:
```
stretch tree of depth 17: 262143 nodes
65536 trees of depth 4: 2031616 nodes
16384 trees of depth 6: 2080768 nodes
4096 trees of depth 8: 2093056 nodes
1024 trees of depth 10: 2096128 nodes
256 trees of depth 12: 2096896 nodes
64 trees of depth 14: 2097088 nodes
16 trees of depth 16: 2097136 nodes
long-lived tree of depth 16: 131071 nodes
```
python:
```
stretch tree of depth 17: 262143 nodes
65536 trees of depth 4: 2031616 nodes
16384 trees of depth 6: 2080768 nodes
4096 trees of depth 8: 2093056 nodes
1024 trees of depth 10: 2096128 nodes
256 trees of depth 12: 2096896 nodes
64 trees of depth 14: 2097088 nodes
16 trees of depth 16: 2097136 nodes
long-lived tree of depth 16: 131071 nodes
```
### records

soarer:
```
weapon: 37546 items, total 186147280, cheapest item75262 item157664 item239799
armor: 37327 items, total 186394258, cheapest item20101 item38138 item203969
potion: 37202 items, total 185759404, cheapest item62587 item181602 item202831
scroll: 37751 items, total 187447078, cheapest item16682 item96443 item221346
food: 37686 items, total 187843712, cheapest item16756 item142972 item202105
tool: 37571 items, total 187778438, cheapest item72352 item96954 item170706
gem: 37405 items, total 185683768, cheapest item69760 item91578 item251084
key: 37512 items, total 186789625, cheapest item2061 item28862 item40086
rare: 89652
common: 90004
heavy: 89607
light: 90074
magic: 90380
cursed: 90560
blessed: 89839
old: 89605
new: 90162
shiny: 90117
report: 13643189 bytes
```
c:
```
weapon: 37546 items, total 186147280, cheapest item75262 item157664 item239799
armor: 37327 items, total 186394258, cheapest item20101 item38138 item203969
potion: 37202 items, total 185759404, cheapest item62587 item181602 item202831
scroll: 37751 items, total 187447078, cheapest item16682 item96443 item221346
food: 37686 items, total 187843712, cheapest item16756 item142972 item202105
tool: 37571 items, total 187778438, cheapest item72352 item96954 item170706
gem: 37405 items, total 185683768, cheapest item69760 item91578 item251084
key: 37512 items, total 186789625, cheapest item2061 item28862 item40086
rare: 89652
common: 90004
heavy: 89607
light: 90074
magic: 90380
cursed: 90560
blessed: 89839
old: 89605
new: 90162
shiny: 90117
report: 13643189 bytes
```
c++:
```
weapon: 37546 items, total 186147280, cheapest item75262 item157664 item239799
armor: 37327 items, total 186394258, cheapest item20101 item38138 item203969
potion: 37202 items, total 185759404, cheapest item62587 item181602 item202831
scroll: 37751 items, total 187447078, cheapest item16682 item96443 item221346
food: 37686 items, total 187843712, cheapest item16756 item142972 item202105
tool: 37571 items, total 187778438, cheapest item72352 item96954 item170706
gem: 37405 items, total 185683768, cheapest item69760 item91578 item251084
key: 37512 items, total 186789625, cheapest item2061 item28862 item40086
rare: 89652
common: 90004
heavy: 89607
light: 90074
magic: 90380
cursed: 90560
blessed: 89839
old: 89605
new: 90162
shiny: 90117
report: 13643189 bytes
```
rust:
```
weapon: 37546 items, total 186147280, cheapest item75262 item157664 item239799
armor: 37327 items, total 186394258, cheapest item20101 item38138 item203969
potion: 37202 items, total 185759404, cheapest item62587 item181602 item202831
scroll: 37751 items, total 187447078, cheapest item16682 item96443 item221346
food: 37686 items, total 187843712, cheapest item16756 item142972 item202105
tool: 37571 items, total 187778438, cheapest item72352 item96954 item170706
gem: 37405 items, total 185683768, cheapest item69760 item91578 item251084
key: 37512 items, total 186789625, cheapest item2061 item28862 item40086
rare: 89652
common: 90004
heavy: 89607
light: 90074
magic: 90380
cursed: 90560
blessed: 89839
old: 89605
new: 90162
shiny: 90117
report: 13643189 bytes
```
go:
```
weapon: 37546 items, total 186147280, cheapest item75262 item157664 item239799
armor: 37327 items, total 186394258, cheapest item20101 item38138 item203969
potion: 37202 items, total 185759404, cheapest item62587 item181602 item202831
scroll: 37751 items, total 187447078, cheapest item16682 item96443 item221346
food: 37686 items, total 187843712, cheapest item16756 item142972 item202105
tool: 37571 items, total 187778438, cheapest item72352 item96954 item170706
gem: 37405 items, total 185683768, cheapest item69760 item91578 item251084
key: 37512 items, total 186789625, cheapest item2061 item28862 item40086
rare: 89652
common: 90004
heavy: 89607
light: 90074
magic: 90380
cursed: 90560
blessed: 89839
old: 89605
new: 90162
shiny: 90117
report: 13643189 bytes
```
python:
```
weapon: 37546 items, total 186147280, cheapest item75262 item157664 item239799
armor: 37327 items, total 186394258, cheapest item20101 item38138 item203969
potion: 37202 items, total 185759404, cheapest item62587 item181602 item202831
scroll: 37751 items, total 187447078, cheapest item16682 item96443 item221346
food: 37686 items, total 187843712, cheapest item16756 item142972 item202105
tool: 37571 items, total 187778438, cheapest item72352 item96954 item170706
gem: 37405 items, total 185683768, cheapest item69760 item91578 item251084
key: 37512 items, total 186789625, cheapest item2061 item28862 item40086
rare: 89652
common: 90004
heavy: 89607
light: 90074
magic: 90380
cursed: 90560
blessed: 89839
old: 89605
new: 90162
shiny: 90117
report: 13643189 bytes
```
### ecs_world

soarer:
```
alive 50000, despawned 35481, with health 16667
position sums 5748217574 5733166390, health sum 1232330
```
c:
```
alive 50000, despawned 35481, with health 16667
position sums 5748217574 5733166390, health sum 1232330
```
c++:
```
alive 50000, despawned 35481, with health 16667
position sums 5748217574 5733166390, health sum 1232330
```
rust:
```
alive 50000, despawned 35481, with health 16667
position sums 5748217574 5733166390, health sum 1232330
```
go:
```
alive 50000, despawned 35481, with health 16667
position sums 5748217574 5733166390, health sum 1232330
```
python:
```
alive 50000, despawned 35481, with health 16667
position sums 5748217574 5733166390, health sum 1232330
```
