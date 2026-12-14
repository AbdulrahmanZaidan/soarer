# Benchmark results: x86-64 Linux

A GitHub-hosted `ubuntu-24.04` runner: a KVM virtual machine with 4 virtual CPUs (2
cores with 2 threads each) of an Intel Xeon 6975P-C, shared with other jobs, so the
absolute times are noisier than on a quiet desktop; the compiled programs' runs are
interleaved, so their ratios are steadier. Run 49411783417 of `.github/workflows/bench.yml`
(started by hand with `gh workflow run bench.yml`), at commit 7badba9. The CPU name below
was taken from the job's `lscpu` log; that run's script printed only the vendor, which
`benchmarks/run.py` now fixes.

Measured 2026-12-14 on Intel(R) Xeon(R) 6975P-C (virtual machine) (4 cores), Linux 7.0.0-1018-aws; Ubuntu clang version 18.1.3 (1ubuntu1); rustc 1.100.1 (20ddd0171 2026-11-25); go version go1.26.11 linux/amd64; Python 3.12.3.

System load average when the run finished: 1.0 (1 min). Background load makes the absolute times noisy; the compiled programs' runs are interleaved, so their ratios are less affected.

Wall-clock time per program run, median of 11 runs after one warm-up run (Python: median of up to 3). Lower is better. Includes process start-up.

| benchmark | Soarer (release) | C (clang -O2) | C++ (clang++ -O2) | Rust (opt-level=3) | Go | Python 3 | Soarer / C | Soarer / C++ | Soarer / Rust | Soarer / Go |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| fib | 0.019 s | 0.021 s | 0.022 s | 0.024 s | 0.037 s | 0.723 s | 0.90x | 0.89x | 0.81x | 0.52x |
| sieve | 0.077 s | 0.073 s | 0.073 s | 0.073 s | 0.080 s | 2.588 s | 1.05x | 1.05x | 1.05x | 0.95x |
| nbody | 0.088 s | 0.086 s | 0.089 s | 0.074 s | 0.137 s | 6.287 s | 1.02x | 0.99x | 1.19x | 0.64x |
| sort | 0.055 s | 0.247 s | 0.144 s | 0.042 s | 0.188 s | 1.027 s | 0.22x | 0.39x | 1.33x | 0.30x |
| strings_maps | 0.069 s | 0.056 s | 0.057 s | 0.070 s | 0.049 s | 0.360 s | 1.23x | 1.21x | 0.98x | 1.41x |
| entities | 0.083 s | 0.072 s | 0.076 s | 0.074 s | 0.232 s | 7.847 s | 1.15x | 1.09x | 1.12x | 0.36x |
| trees | 0.303 s | 0.212 s | 0.291 s | 0.237 s | 0.349 s | 3.547 s | 1.43x | 1.04x | 1.28x | 0.87x |
| records | 0.244 s | 0.141 s | 0.203 s | 0.222 s | 0.184 s | 0.926 s | 1.73x | 1.20x | 1.10x | 1.33x |
| ecs_world | 0.063 s | 0.049 s | 0.053 s | 0.052 s | 0.069 s | 9.601 s | 1.28x | 1.19x | 1.20x | 0.91x |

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
serial:   2.16 ms/step
check: 17.0
```
c:
```
serial:   2.10 ms/step
check: 17
```
c++:
```
serial:   2.10 ms/step
check: 17
```
rust:
```
serial:   2.04 ms/step
check: 17
```
go:
```
serial:   7.50 ms/step
check: 17
```
python:
```
serial:   245.02 ms/step 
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
