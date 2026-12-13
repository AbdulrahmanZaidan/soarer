"""Differential fuzzing of the self-hosted code generator: mutants of real Soarer programs
must give the same LLVM IR from selfhost/codegen.soar as from the Python code generator.

The mutations are those of the checker fuzzer, but fewer per program (one or two), so that
many mutants still type-check and reach the code generator. A mutant that does not compile
on either side only has to fail on both. Each run picks the kind of module (debug, release
or with debug info) from the seed.

    python3 tests/fuzz/fuzz_selfhost_codegen.py [count] [seed]
"""
import glob
import os
import random
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests", "selfhost"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import check_codegen  # noqa: E402
import fuzz_selfhost_checker as fz  # noqa: E402
from check_parser import split_cases  # noqa: E402


def mutate(text):
    """One to two small changes: a number, an operator, a value or a repeated line."""
    for _ in range(random.randint(1, 2)):
        r = random.random()
        before = text
        if r < 0.3:
            spots = list(fz.NUMBER.finditer(text))
            if spots:
                m = random.choice(spots)
                text = text[:m.start()] + random.choice(fz.NUMBERS) + text[m.end():]
        elif r < 0.55:
            spots = list(fz.OPERATOR.finditer(text))
            if spots:
                m = random.choice(spots)
                text = text[:m.start()] + random.choice(fz.OPERATORS) + text[m.end():]
        elif r < 0.7:
            spots = list(fz.VALUE.finditer(text))
            if spots:
                m = random.choice(spots)
                text = text[:m.start()] + random.choice(fz.VALUES) + text[m.end():]
        elif r < 0.85:
            lines = text.split("\n")
            k = random.randrange(len(lines))
            lines.insert(k, lines[random.randrange(len(lines))])
            text = "\n".join(lines)
        if text == before:
            text = fz.mutate(text)
    return text


def main():
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 200
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    random.seed(seed)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = os.path.realpath(tmp)
        sources = sorted(glob.glob(os.path.join(ROOT, "tests", "run", "*.soar")) +
                         glob.glob(os.path.join(ROOT, "examples", "**", "*.soar"), recursive=True) +
                         glob.glob(os.path.join(ROOT, "benchmarks", "soarer", "*.soar")))
        for c in sorted(glob.glob(os.path.join(ROOT, "tests", "selfhost", "codegen_cases", "*.cases"))):
            sources += split_cases(c, tmp)
        texts = [open(f, encoding="utf-8").read() for f in sources]
        files = []
        for k in range(count):
            p = os.path.join(tmp, f"_mut{k}.soar")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(mutate(random.choice(texts)))
            files.append(p)
        mode = random.choice(["debug", "release", "dwarf"])
        bad, matched, total, compiled = check_codegen.run(files, release=random.random() < 0.5, strict=True,
                                                          show=3, mode=mode)
        if bad:
            keep = os.path.join(tempfile.gettempdir(), "soarer-codegen-fuzz")
            os.makedirs(keep, exist_ok=True)
            print(f"{bad} mismatches; inputs are kept in {keep}")
            for f in files:
                with open(f, encoding="utf-8") as src, open(os.path.join(keep, os.path.basename(f)), "w",
                                                             encoding="utf-8") as dst:
                    dst.write(src.read())
            sys.exit(1)
    print(f"fuzz selfhost codegen: {count} mutants (seed {seed}, {mode} modules), {compiled} compiled, "
          f"{matched} functions identical")


if __name__ == "__main__":
    main()
