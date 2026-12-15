"""Stress tests: memory churn, concurrency, allocators, ECS, generators and SIMD under load.

Each program is run as a debug and a release build with the leak checker on. Its printed
results are compared with a Python model of the same computation, and the leak report
must show no live objects at exit. `--scale N` multiplies the amount of work.

    python3 tests/fuzz/stress.py [--scale N] [--only name,...]
Exit status 1 on any failure.
"""
import argparse
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SOARER = os.path.join(ROOT, "bin", "soarer")
EXE = ""
if os.name == "nt":
    # bin/soarer is a shell script; on Windows run the compiler itself
    SOARER = os.path.join(ROOT, "build", "soarer.exe")
    EXE = ".exe"


def lcg(seed):
    return (seed * 1103515245 + 12345) % 2147483648


# ----------------------------------------------------------------------------- ECS
ECS = '''use ecs

shape Pos
    x: int
    y: int
end

task run()
    w = World()
    store = Store<Pos>()
    live: [Entity] = []
    stale: [Entity] = []
    seed = 7
    check = 0
    loop step from 0 until {N}
        seed = (seed * 1103515245 + 12345) % 2147483648
        r = seed % 100
        when r < 40 or live.len == 0
            e = w.spawn()
            live.push(e)
            when seed % 3 != 0
                store.add(e, Pos(step, e.index))
            end
        otherwise when r < 60
            k = seed % live.len
            e = live[k]
            live[k] = live[live.len - 1]
            live.pop()
            when seed % 2 == 0
                store.remove(e)
            end
            w.despawn(e)
            stale.push(e)
        otherwise when r < 80
            e = live[seed % live.len]
            p = store.get(e)
            check += when p is empty => -1 otherwise p.x * 3 + p.y
        otherwise when r < 90
            e = live[seed % live.len]
            store.remove(e)
        otherwise
            when stale.len > 0
                s = stale[seed % stale.len]
                check += when store.has(s) => 1000000 otherwise 0
                check += when w.alive(s) => 1000000 otherwise 0
            end
        end
    end
    sum = 0
    each p in store.items
        sum += p.x
    end
    show check, w.count, store.len(), sum
end
run()
'''


def ecs_model(n):
    gens, alive, free = [], [], []
    count = 0
    store = {}  # index -> (gen, (x, y))
    live, stale = [], []
    seed, check = 7, 0
    for step in range(n):
        seed = lcg(seed)
        r = seed % 100
        if r < 40 or not live:
            count += 1
            if free:
                i = free.pop()
                alive[i] = True
                e = (i, gens[i])
            else:
                gens.append(0)
                alive.append(True)
                e = (len(gens) - 1, 0)
            live.append(e)
            if seed % 3 != 0:
                store[e[0]] = (e[1], (step, e[0]))
        elif r < 60:
            k = seed % len(live)
            e = live[k]
            live[k] = live[-1]
            live.pop()
            if seed % 2 == 0 and store.get(e[0], (None,))[0] == e[1]:
                del store[e[0]]
            alive[e[0]] = False
            gens[e[0]] += 1
            free.append(e[0])
            count -= 1
            stale.append(e)
        elif r < 80:
            e = live[seed % len(live)]
            g = store.get(e[0])
            check += -1 if g is None or g[0] != e[1] else g[1][0] * 3 + g[1][1]
        elif r < 90:
            e = live[seed % len(live)]
            if store.get(e[0], (None,))[0] == e[1]:
                del store[e[0]]
        else:
            if stale:
                s = stale[seed % len(stale)]
                check += 1000000 if store.get(s[0], (None,))[0] == s[1] else 0
                check += 1000000 if (s[0] < len(gens) and alive[s[0]] and gens[s[0]] == s[1]) else 0
    total = sum(v[1][0] for v in store.values())
    return f"{check} {count} {len(store)} {total}"


# ----------------------------------------------------------------------------- memory churn
MEMORY = '''object Node
    val: int
    kids: [Node] = []
    parent: Weak<Node>
    tags: {str: int} = {}
end

task build(depth: int, val: int, parent: Node?) -> Node
    n = Node(val)
    when parent is not empty
        n.parent = parent as Weak<Node>
    end
    n.tags["v$val"] = val
    when depth > 0
        loop k from 0 until 3
            n.kids.push(build(depth - 1, val * 3 + k, n))
        end
    end
    give n
end

task total(n: Node) -> int
    s = n.val + n.kids.len
    each k in n.kids
        s += total(k)
        p = k.parent.get()
        when p is empty or p.val != n.val
            s += 1000000
        end
    end
    give s
end

task run()
    grand = 0
    text_len = 0
    loop r from 0 until {N}
        tree = build(5, r % 100, empty)
        grand += total(tree)
        words: [str] = []
        loop i from 0 until 50
            words.push("w" + str(i * r % 97))
        end
        joined = words.join(",")
        text_len += joined.split(",").len + joined.len
        m: {int: [str]} = {}
        loop i from 0 until 30
            m[i % 7] = words[i..<i + 3]
        end
        text_len += m.len
    end
    show grand, text_len
end
run()
'''


def memory_model(n):
    def build_total(depth, val):
        # total(n) = val + kids + sum(total(kid))
        s = val + (3 if depth > 0 else 0)
        if depth > 0:
            for k in range(3):
                s += build_total(depth - 1, val * 3 + k)
        return s

    grand = text_len = 0
    for r in range(n):
        grand += build_total(5, r % 100)
        words = ["w" + str(i * r % 97) for i in range(50)]
        joined = ",".join(words)
        text_len += len(joined.split(",")) + len(joined)
        text_len += 7
    return f"{grand} {text_len}"


# ----------------------------------------------------------------------------- concurrency
CONCURRENCY = '''task work(i: int) -> int
    s = 0
    loop k from 0 until 2000
        s += (i * k) % 7
    end
    give s
end

task run()
    grand = 0
    counter = Atomic(0)
    lock = Mutex()
    names: [int] = []
    items: [int] = []
    loop i from 0 until 100000
        items.push(i % 13)
    end
    loop round from 0 until {N}
        jobs: [Future<int>] = []
        loop i from 0 until 32
            jobs.push(spawn(() => work(i + round)))
        end
        each j in jobs
            grand += wait j
        end
        ch = channel<int>(8)
        producers: [Future<int>] = []
        loop p from 0 until 4
            producers.push(spawn(task() -> int
                loop v from 1 to 250
                    ch.send(v * (p + 1))
                end
                give 0
            end))
        end
        closer = spawn(task() -> int
            each f in producers
                wait f
            end
            ch.close()
            give 0
        end)
        got = 0
        each v in ch
            got += v
        end
        wait closer
        grand += got
        parallel each i, x in items
            counter.add(x)
            when i % 1000 == 0
                lock.locked(task()
                    names.push(i)
                end)
            end
        end
    end
    show grand, counter.get(), names.len
end
run()
'''


def concurrency_model(n):
    grand = 0
    per_round_items = sum(i % 13 for i in range(100000))
    for rnd in range(n):
        for i in range(32):
            ii = i + rnd
            grand += sum((ii * k) % 7 for k in range(2000))
        grand += sum(v * (p + 1) for p in range(4) for v in range(1, 251))
    return f"{grand} {per_round_items * n} {100 * n}"


# ----------------------------------------------------------------------------- allocators
ALLOCATORS = '''use memory

task run()
    pool = Pool(32, 512)
    held: [rawptr] = []
    tags: [int] = []
    seed = 3
    bad = 0
    peak = 0
    loop step from 0 until {N}
        seed = (seed * 1103515245 + 12345) % 2147483648
        when seed % 100 < 55 and held.len < 512
            p = pool.alloc()
            when p is empty
                bad += 1
            otherwise
                unsafe
                    value (p as *int) = step
                    value ((p as *int) + 3) = -step
                    held.push(p)
                end
                tags.push(step)
            end
        otherwise when held.len > 0
            k = seed % held.len
            p = held[k]
            unsafe
                when value (p as *int) != tags[k] or value ((p as *int) + 3) != -tags[k]
                    bad += 1
                end
            end
            pool.free(p)
            unsafe
                held[k] = held[held.len - 1]
            end
            held.pop()
            tags[k] = tags[tags.len - 1]
            tags.pop()
        end
        peak = max(peak, pool.in_use)
    end
    arena = Arena(1 << 16)
    loop round from 0 until {N} / 100
        n = 0
        loop while true
            q = arena.alloc(24 + (n % 5) * 8, when n % 3 == 0 => 16 otherwise 8)
            when q is empty
                stop
            end
            unsafe
                when (q as int) % 8 != 0
                    bad += 1
                end
            end
            n += 1
        end
        when n < 1000
            bad += 1
        end
        arena.reset()
    end
    show bad, pool.in_use == held.len, peak <= 512
end
run()
'''


def allocators_model(n):
    return "0 true true"


# ----------------------------------------------------------------------------- generators
GENERATORS = '''task evens(n: int) -> Generator<int>
    loop i from 0 until n
        when i % 2 == 0
            yield i
        end
    end
end

task products(n: int) -> Generator<int>
    each x in evens(n)
        each y in evens(6)
            yield x * y + 1
        end
    end
end

object Box
    items: [str] = []
    task each_upper() -> Generator<str>
        each s in items
            yield s.upper()
        end
    end
end

task run()
    total = 0
    count = 0
    loop r from 0 until {N}
        each v in products(40)
            total += v
            count += 1
        end
        -- stop early: the paused generator is destroyed when the loop ends
        each v in products(1000)
            when v > 50
                stop
            end
            total += v
        end
        b = Box()
        b.items.push("a$r")
        b.items.push("bb")
        each s in b.each_upper()
            count += s.len
        end
    end
    show total, count
end
run()
'''


def generators_model(n):
    total = count = 0
    for r in range(n):
        for x in range(0, 40, 2):
            for y in range(0, 6, 2):
                total += x * y + 1
                count += 1
        stop = False
        for x in range(0, 1000, 2):
            for y in range(0, 6, 2):
                v = x * y + 1
                if v > 50:
                    stop = True
                    break
                total += v
            if stop:
                break
        count += len(("a" + str(r)).upper()) + 2
    return f"{total} {count}"

# ----------------------------------------------------------------------------- SIMD
# Random vector operations on lists of i32, u8 and f64, compared lane by lane with a
# Python model: wrapping integer arithmetic, min/max/abs, horizontal sums, loads and
# stores at unaligned offsets. Float values stay whole numbers, so results are exact.
SIMD = '''task run()
    a: [i32] = []
    b: [u8] = []
    f: [f64] = []
    seed = 11
    loop i from 0 until 64
        seed = (seed * 1103515245 + 12345) % 2147483648
        a.push((seed % 2001 - 1000) as i32)
        b.push((seed % 256) as u8)
        f.push((seed % 201 - 100) as f64)
    end
    check = 0
    loop step from 0 until {N}
        seed = (seed * 1103515245 + 12345) % 2147483648
        op = seed % 7
        i = (seed / 7) % 61
        j = (seed / 427) % 61
        k = (seed / 26047) % 61
        x = i32x4.load(a, i)
        y = i32x4.load(a, j)
        r = x
        when op == 0
            r = x + y
        otherwise when op == 1
            r = x - y
        otherwise when op == 2
            r = x * y
        otherwise when op == 3
            r = x & y
        otherwise when op == 4
            r = x ^ y
        otherwise when op == 5
            r = x.min(y).abs()
        otherwise
            r = x.max(y) + 7
        end
        r.store(a, k)
        check = (check * 31 + r.sum() as int) % 1000000007
        bi = (seed / 13) % 49
        bj = (seed / 91) % 49
        u = u8x16.load(b, bi)
        v = u8x16.load(b, bj)
        w = when op % 2 == 0 => u + v otherwise u * v - u
        w.store(b, (seed / 637) % 49)
        check = (check * 31 + w.max() as int + w.min() as int) % 1000000007
        fi = (seed / 17) % 63
        fj = (seed / 289) % 63
        g = f64x2.load(f, fi)
        h = f64x2.load(f, fj)
        q = when op < 3 => (g + h).clamp(f64x2(-100000.0), f64x2(100000.0)) otherwise (g - h).abs().min(f64x2(5000.0))
        q.store(f, (seed / 4913) % 63)
        check = (check * 31 + q.sum() as int) % 1000000007
    end
    show check, a[0], b[0], f[0]
end
run()
'''


def simd_model(n):
    def w32(x):
        x &= 0xFFFFFFFF
        return x - (1 << 32) if x >= 1 << 31 else x

    def rem(x, m):  # Soarer's % keeps the sign of the dividend, like C
        r = abs(x) % m
        return -r if x < 0 else r

    a, b, f = [], [], []
    seed = 11
    for _ in range(64):
        seed = lcg(seed)
        a.append(seed % 2001 - 1000)
        b.append(seed % 256)
        f.append(float(seed % 201 - 100))
    check = 0
    for _ in range(n):
        seed = lcg(seed)
        op = seed % 7
        i, j, k = (seed // 7) % 61, (seed // 427) % 61, (seed // 26047) % 61
        x, y = a[i:i + 4], a[j:j + 4]
        if op == 0:
            r = [w32(p + q) for p, q in zip(x, y)]
        elif op == 1:
            r = [w32(p - q) for p, q in zip(x, y)]
        elif op == 2:
            r = [w32(p * q) for p, q in zip(x, y)]
        elif op == 3:
            r = [p & q for p, q in zip(x, y)]
        elif op == 4:
            r = [p ^ q for p, q in zip(x, y)]
        elif op == 5:
            r = [w32(abs(min(p, q))) for p, q in zip(x, y)]
        else:
            r = [w32(max(p, q) + 7) for p, q in zip(x, y)]
        a[k:k + 4] = r
        check = rem(check * 31 + w32(sum(r)), 1000000007)
        bi, bj = (seed // 13) % 49, (seed // 91) % 49
        u, v = b[bi:bi + 16], b[bj:bj + 16]
        if op % 2 == 0:
            wv = [(p + q) & 255 for p, q in zip(u, v)]
        else:
            wv = [(p * q - p) & 255 for p, q in zip(u, v)]
        b[(seed // 637) % 49:(seed // 637) % 49 + 16] = wv
        check = rem(check * 31 + max(wv) + min(wv), 1000000007)
        fi, fj = (seed // 17) % 63, (seed // 289) % 63
        g, h = f[fi:fi + 2], f[fj:fj + 2]
        if op < 3:
            q = [min(max(p + s, -100000.0), 100000.0) for p, s in zip(g, h)]
        else:
            q = [min(abs(p - s), 5000.0) for p, s in zip(g, h)]
        o = (seed // 4913) % 63
        f[o:o + 2] = q
        check = rem(check * 31 + int(q[0] + q[1]), 1000000007)
    fv = f[0]
    return f"{check} {a[0]} {b[0]} {fv:.1f}"



TESTS = {
    "ecs": (ECS, ecs_model, 20000),
    "memory": (MEMORY, memory_model, 60),
    "concurrency": (CONCURRENCY, concurrency_model, 6),
    "allocators": (ALLOCATORS, allocators_model, 20000),
    "generators": (GENERATORS, generators_model, 300),
    "simd": (SIMD, simd_model, 50000),
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scale", type=int, default=1)
    ap.add_argument("--only")
    a = ap.parse_args()
    names = a.only.split(",") if a.only else list(TESTS)
    tmp = tempfile.mkdtemp(prefix="soarer-stress-")
    failed = 0
    for name in names:
        src, model, base = TESTS[name]
        n = base * a.scale
        want = model(n)
        path = os.path.join(tmp, "stress_" + name + ".soar")  # never the name of a module
        with open(path, "w") as fh:
            fh.write(src.replace("{N}", str(n)))
        for mode in ([], ["--release"]):
            label = f"{name} ({'release' if mode else 'debug'}, n={n})"
            exe = path[:-5] + ("_r" if mode else "_d") + EXE
            b = subprocess.run([SOARER, "build", "-q", path, "-o", exe] + mode, capture_output=True, text=True)
            if b.returncode != 0:
                print(f"FAIL {label}: build failed\n{b.stdout}{b.stderr}"[:3000])
                failed += 1
                continue
            env = dict(os.environ, SOARER_LEAKCHECK="1")
            t = time.perf_counter()
            r = subprocess.run([exe], capture_output=True, text=True, env=env, timeout=600)
            dt = time.perf_counter() - t
            got = r.stdout.strip()
            leak_ok = "leakcheck: 0 reference-counted" in r.stderr
            if r.returncode != 0 or got != want or not leak_ok:
                failed += 1
                print(f"FAIL {label}: exit {r.returncode}\n   got  {got!r}\n   want {want!r}\n"
                      f"   {r.stderr.strip()[-800:]}")
            else:
                print(f"ok   {label}: {got}  ({dt:.2f}s, no leaks)")
    print("stress: " + ("all passed" if not failed else f"{failed} failed"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
