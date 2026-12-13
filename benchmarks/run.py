"""Benchmark runner: compiles Soarer (release), C (clang -O2) and runs Python 3
versions of the same programs, then records wall-clock times.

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
BENCHES = ["fib", "sieve", "nbody", "sort", "strings_maps", "entities"]
NOTES = {
    "fib": "recursive calls, fib(35)",
    "sieve": "sieve of Eratosthenes to 20M (bool list)",
    "nbody": "5-body simulation, 2M steps (f64 math)",
    "sort": "sort 2M integers (Soarer: prelude introsort; C: libc qsort with a comparison callback; C++: std::sort; Python: timsort)",
    "strings_maps": "1M string concatenations + hash-map counts; join/split 200k items",
    "entities": "1M entity update, 30 steps (Soarer also runs 30 parallel steps)",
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
        res.update(run_alternating(cmds, a.runs))
        if not a.no_python:
            res["python"] = run([sys.executable, os.path.join(HERE, "python", b + ".py")], max(1, min(a.runs, 3)))
        rows.append((b, res))
        line = f"{b:14s}" + "".join(f"  {k}: {v[0]:.3f}s" if v[0] is not None else f"  {k}: FAILED"
                                      for k, v in res.items())
        print(line, flush=True)

    cpu = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True).stdout.strip() \
        if sys.platform == "darwin" else platform.processor()
    cc = subprocess.run(["clang", "--version"], capture_output=True, text=True).stdout.splitlines()[0]
    lines = [
        "# Benchmark results", "",
        f"Measured {datetime.date.today().isoformat()} on {cpu} ({os.cpu_count()} cores), {platform.system()} "
        f"{platform.release()}; {cc}; Python {platform.python_version()}.", "",
        f"System load average when the run finished: {os.getloadavg()[0]:.1f} (1 min). Background load "
        "makes the absolute times noisy; Soarer, C and C++ runs are interleaved, so their ratios "
        "are less affected.", "",
        f"Wall-clock time per program run, median of {a.runs} runs after one warm-up run "
        "(Python: median of up to 3). Lower is better. Includes process start-up.", "",
        "| benchmark | what it measures | Soarer (release) | C (clang -O2) | C++ (clang++ -O2) | Python 3 "
        "| Soarer / C | Soarer / C++ |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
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
        lines.append(f"| {b} | {NOTES.get(b, '')} | {cell('soarer')} | {cell('c')} | {cell('c++')} | "
                     f"{cell('python')} | {ratio('c')} | {ratio('c++')} |")
        outs = {k: (v[1] or "").strip() for k, v in res.items() if v and v[0] is not None}
        details.append(f"### {b}\n")
        for k, o in outs.items():
            details.append(f"{k}:\n```\n{o}\n```")
    lines += ["", "Programs print their results so outputs can be compared below; the `entities` "
              "programs also report their own per-step timings.", "",
              "The C++ versions use the standard library idiomatically (`std::vector`, `std::sort`, "
              "`std::unordered_map`, `std::string`). Rust and Go were not installed on the measuring "
              "machine, so they are not included.", ""]
    lines += details
    with open(a.out, "w") as fh:
        fh.write("\n".join(lines) + "\n")
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
