# Benchmark results

Measured 2026-12-14 on Apple M4 (10 cores), Darwin 27.2.0; Apple clang version 21.0.0 (clang-2100.4.1.1); rustc 1.100.1 (20ddd0171 2026-11-25) (Homebrew); go version go1.27.5 darwin/arm64; Python 3.13.5.

System load average when the run finished: 3.1 (1 min). Background load makes the absolute times noisy; the compiled programs' runs are interleaved, so their ratios are less affected.

Wall-clock time per program run, median of 7 runs after one warm-up run (Python: median of up to 3). Lower is better. Includes process start-up.

| benchmark | Soarer (release) | C (clang -O2) | C++ (clang++ -O2) | Rust (opt-level=3) | Go | Python 3 | Soarer / C | Soarer / C++ | Soarer / Rust | Soarer / Go |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| fib | 0.019 s | 0.019 s | 0.018 s | 0.018 s | 0.022 s | 0.648 s | 0.97x | 1.03x | 1.05x | 0.84x |
| sieve | 0.031 s | 0.026 s | 0.028 s | 0.028 s | 0.043 s | 1.944 s | 1.16x | 1.11x | 1.10x | 0.72x |
| nbody | 0.079 s | 0.078 s | 0.078 s | 0.064 s | 0.085 s | 5.647 s | 1.01x | 1.01x | 1.23x | 0.93x |
| sort | 0.042 s | 0.176 s | 0.046 s | 0.030 s | 0.151 s | 0.868 s | 0.24x | 0.91x | 1.39x | 0.28x |
| strings_maps | 0.054 s | 0.074 s | 0.036 s | 0.064 s | 0.034 s | 0.302 s | 0.73x | 1.49x | 0.85x | 1.60x |
| entities | 0.052 s | 0.046 s | 0.053 s | 0.050 s | 0.081 s | 6.947 s | 1.13x | 0.99x | 1.05x | 0.65x |
| trees | 0.326 s | 0.268 s | 0.327 s | 0.302 s | 0.161 s | 2.364 s | 1.22x | 1.00x | 1.08x | 2.03x |
| records | 0.180 s | 0.140 s | 0.124 s | 0.204 s | 0.123 s | 0.679 s | 1.28x | 1.45x | 0.88x | 1.46x |
| ecs_world | 0.042 s | 0.025 s | 0.025 s | 0.033 s | 0.038 s | 7.117 s | 1.67x | 1.67x | 1.29x | 1.10x |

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
serial:   1.61 ms/step
check: 17.0
```
c:
```
serial:   1.47 ms/step
check: 17
```
c++:
```
serial:   2.10 ms/step
check: 17
```
rust:
```
serial:   2.00 ms/step
check: 17
```
go:
```
serial:   2.56 ms/step
check: 17
```
python:
```
serial:   223.06 ms/step 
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
