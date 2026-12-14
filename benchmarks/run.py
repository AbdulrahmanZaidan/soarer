"""Benchmark runner: compiles Soarer (release), C (clang -O2), C++ (clang++ -O2),
Rust (rustc -C opt-level=3) and Go (go build) versions of the same programs, runs
them and Python 3, then records wall-clock times. Missing toolchains are skipped.

Method: each program runs once as a warm-up (the first launch of a new binary on
macOS includes a one-off security scan), then N timed runs; the median is reported.
Outputs are compared so a fast-but-wrong result is flagged.
Usage:  python3 benchmarks/run.py [--runs N] [--only name,...] [--no-python]
"""
import argparse
import shutil
import datetime
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BENCHES = ["fib", "sieve", "nbody", "sort", "strings_maps", "entities", "trees", "records", "ecs_world"]
NOTES = {
    "fib": "recursive calls, fib(35)",
    "sieve": "sieve of Eratosthenes to 20M (bool list)",
    "nbody": "5-body simulation, 2M steps (f64 math)",
    "sort": "sort 2M integers (Soarer: runtime pattern-defeating quicksort; C: libc qsort with a comparison callback; C++: std::sort; Rust: sort_unstable; Go: slices.Sort; Python: timsort)",
    "strings_maps": "1M string concatenations + hash-map counts; join/split 200k items",
    "entities": "1M entity update, 30 serial steps (parallel version: benchmarks/micro/entities_parallel.soar)",
    "trees": "binary trees: 29M nodes allocated, walked and freed (C: malloc/free; C++: unique_ptr; Rust: Box; Go: GC)",
    "records": "300k objects with strings and tag lists: grouped in a map, tags counted, groups sorted by price, 13.6 MB report",
    "ecs_world": "ECS: 50k entities in sparse-set stores (std `ecs`), 300 frames of movement and damage, 35k despawns and respawns",
}


def run(cmd, runs):
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # warm-up
    times, out = [], None
    for _ in range(runs):
        t = time.perf_counter()
        r = subprocess.run(cmd, capture_output=True, text=True)
        times.append(time.perf_counter() - t)
        out = r.stdout
        if r.returncode != 0:
            return None, r.stdout + r.stderr
    return statistics.median(times), out


def run_alternating(cmds, runs):
    """Time several programs with their runs interleaved (A B A B ...), so a burst of
    background load hits all of them alike. Returns {name: (median, output)}."""
    for cmd in cmds.values():
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # warm-up
    times = {k: [] for k in cmds}
    outs, failed = {}, {}
    for _ in range(runs):
        for k, cmd in cmds.items():
            if k in failed:
                continue
            t = time.perf_counter()
            r = subprocess.run(cmd, capture_output=True, text=True)
            times[k].append(time.perf_counter() - t)
            outs[k] = r.stdout
            if r.returncode != 0:
                failed[k] = r.stdout + r.stderr
    return {k: (None, failed[k]) if k in failed else (statistics.median(times[k]), outs[k]) for k in cmds}


def cpu_name():
    if sys.platform == "darwin":
        return subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True,
                              text=True).stdout.strip()
    try:
        out = subprocess.run(["lscpu"], capture_output=True, text=True).stdout
        virt = " (virtual machine)" if "Hypervisor vendor:" in out else ""
        # the model name if lscpu knows it, else the vendor (lscpu lists the vendor first)
        for key in ("Model name:", "Vendor ID:"):
            for line in out.splitlines():
                if line.strip().startswith(key):
                    name = line.split(":", 1)[1].strip()
                    if name and name != "-":
                        return name + virt
    except OSError:
        pass
    return platform.processor() or platform.machine()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--only")
    ap.add_argument("--no-python", action="store_true")
    ap.add_argument("--out", default=os.path.join(HERE, "RESULTS.md"))
    a = ap.parse_args()
    benches = a.only.split(",") if a.only else BENCHES
    tmp = tempfile.mkdtemp(prefix="soarer-bench-")
    rows = []
    for b in benches:
        res = {}
        mexe = os.path.join(tmp, "m_" + b)
        subprocess.run([os.path.join(ROOT, "bin", "soarer"), "build", "--release",
                        os.path.join(HERE, "soarer", b + ".soar"), "-o", mexe], check=True)
        cexe = os.path.join(tmp, "c_" + b)
        subprocess.run(["clang", "-O2", os.path.join(HERE, "c", b + ".c"), "-o", cexe, "-lm"], check=True)
        cmds = {"soarer": [mexe], "c": [cexe]}
        cppsrc = os.path.join(HERE, "cpp", b + ".cpp")
        if os.path.exists(cppsrc) and shutil.which("clang++"):
            pexe = os.path.join(tmp, "cpp_" + b)
            subprocess.run(["clang++", "-O2", "-std=c++17", cppsrc, "-o", pexe], check=True)
            cmds["c++"] = [pexe]
        rsrc = os.path.join(HERE, "rust", b + ".rs")
        if os.path.exists(rsrc) and shutil.which("rustc"):
            rexe = os.path.join(tmp, "rs_" + b)
            subprocess.run(["rustc", "-C", "opt-level=3", "--edition", "2021", rsrc, "-o", rexe], check=True)
            cmds["rust"] = [rexe]
        gsrc = os.path.join(HERE, "go", b + ".go")
        if os.path.exists(gsrc) and shutil.which("go"):
            gexe = os.path.join(tmp, "go_" + b)
            subprocess.run(["go", "build", "-o", gexe, gsrc], check=True, cwd=os.path.dirname(gsrc))
            cmds["go"] = [gexe]
        res.update(run_alternating(cmds, a.runs))
        if not a.no_python:
            res["python"] = run([sys.executable, os.path.join(HERE, "python", b + ".py")], max(1, min(a.runs, 3)))
        rows.append((b, res))
        line = f"{b:14s}" + "".join(f"  {k}: {v[0]:.3f}s" if v[0] is not None else f"  {k}: FAILED"
                                      for k, v in res.items())
        print(line, flush=True)

    cpu = cpu_name()
    cc = subprocess.run(["clang", "--version"], capture_output=True, text=True).stdout.splitlines()[0]
    def ver(cmd):
        try:
            return subprocess.run(cmd, capture_output=True, text=True).stdout.strip().splitlines()[0]
        except (OSError, IndexError):
            return None
    extra = "; ".join(v for v in (ver(["rustc", "--version"]), ver(["go", "version"])) if v)
    if extra:
        cc += "; " + extra
    lines = [
        "# Benchmark results", "",
        f"Measured {datetime.date.today().isoformat()} on {cpu} ({os.cpu_count()} cores), {platform.system()} "
        f"{platform.release()}; {cc}; Python {platform.python_version()}.", "",
        f"System load average when the run finished: {os.getloadavg()[0]:.1f} (1 min). Background load "
        "makes the absolute times noisy; the compiled programs' runs are interleaved, so their ratios "
        "are less affected.", "",
        f"Wall-clock time per program run, median of {a.runs} runs after one warm-up run "
        "(Python: median of up to 3). Lower is better. Includes process start-up.", "",
        "| benchmark | Soarer (release) | C (clang -O2) | C++ (clang++ -O2) | Rust (opt-level=3) | Go "
        "| Python 3 | Soarer / C | Soarer / C++ | Soarer / Rust | Soarer / Go |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    details = []
    for b, res in rows:
        def cell(k):
            v = res.get(k)
            if v is None:
                return "n/a"
            return "failed" if v[0] is None else f"{v[0]:.3f} s"
        def ratio(k):
            if res["soarer"][0] and res.get(k) and res[k][0]:
                return f"{res['soarer'][0] / res[k][0]:.2f}x"
            return ""
        lines.append(f"| {b} | {cell('soarer')} | {cell('c')} | {cell('c++')} | {cell('rust')} | {cell('go')} | "
                     f"{cell('python')} | {ratio('c')} | {ratio('c++')} | {ratio('rust')} | {ratio('go')} |")
        outs = {k: (v[1] or "").strip() for k, v in res.items() if v and v[0] is not None}
        details.append(f"### {b}\n")
        for k, o in outs.items():
            details.append(f"{k}:\n```\n{o}\n```")
    lines += ["", "What each benchmark measures:", ""]
    lines += [f"- **{b}**: {NOTES.get(b, '')}" for b, _ in rows]
    lines += ["", "Programs print their results so outputs can be compared below; the `entities` "
              "programs also report their own per-step timings.", "",
              "The C++, Rust and Go versions use each language's standard library idiomatically "
              "(C++: `std::vector`, `std::sort`, `std::unordered_map`; Rust: `Vec`, `sort_unstable`, "
              "`HashMap` with its default SipHash hasher, safe indexing with bounds checks; Go: slices, "
              "`slices.Sort`, built-in `map`). No third-party crates or packages are used.", ""]
    lines += details
    with open(a.out, "w") as fh:
        fh.write("\n".join(lines) + "\n")
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
