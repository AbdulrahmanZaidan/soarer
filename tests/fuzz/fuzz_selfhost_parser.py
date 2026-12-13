"""Differential fuzzing of the self-hosted parser: mutants of real Soarer programs (tokens
deleted, duplicated, swapped or replaced, lines dropped, files cut short) must give the same
syntax tree and the same errors from selfhost/parser.soar as from the Python parser.

    python3 tests/fuzz/fuzz_selfhost_parser.py [count] [seed]
"""
import glob
import os
import random
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests", "selfhost"))

import check_parser  # noqa: E402

INSERTS = ["(", ")", "[", "]", "{", "}", ",", ":", "=", "=>", "->", ".", "..", "..<", "<", ">", ">>", "@",
           "?", "|", "...", "\n", "\n    ", "end", "when", "otherwise", "loop", "each", "task", "give",
           "match", "default", "object", "shape", "choices", "trait", "foreign", "attempt", "recover",
           "defer", "parallel", "fixed", "use", "alias", "not", "is", "as", "in", "empty", "me", "value",
           "alloc", "sizeof", "wait", "x", "_", "Name", "1", "2.5", "'c'", '"s"', '"${x}"', "-", "ref"]
TOKEN = re.compile(r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'|\w+|\.\.<|\.\.\.|=>|->|[<>=!]=|\*\*|\?\?|\S|\n[ \t]*')


def mutate(text):
    toks = TOKEN.findall(text)
    if not toks:
        return text
    for _ in range(random.randint(1, 4)):
        r = random.random()
        k = random.randrange(len(toks))
        if r < 0.3:
            del toks[k]
        elif r < 0.45:
            toks.insert(k, toks[k])
        elif r < 0.6:
            j = random.randrange(len(toks))
            toks[k], toks[j] = toks[j], toks[k]
        elif r < 0.9:
            toks.insert(k, random.choice(INSERTS))
        else:
            toks = toks[:k]
        if not toks:
            break
    out = []
    for t in toks:
        # tokens were found without their spaces: put one between words
        if out and (out[-1][-1:].isalnum() or out[-1][-1:] in "_\"')") and (t[:1].isalnum() or t[:1] in "_\"'"):
            out.append(" ")
        out.append(t)
    return "".join(out)


def main():
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    random.seed(seed)
    sources = sorted(glob.glob(os.path.join(ROOT, "tests", "run", "*.soar")) +
                     glob.glob(os.path.join(ROOT, "examples", "**", "*.soar"), recursive=True) +
                     glob.glob(os.path.join(ROOT, "stdlib", "*.soar")))
    texts = [open(f, encoding="utf-8").read() for f in sources]
    with tempfile.TemporaryDirectory() as tmp:
        files = []
        for k in range(count):
            text = random.choice(texts)
            lines = text.split("\n")
            # a window of the program keeps mutants small and varied
            a = random.randrange(len(lines))
            piece = "\n".join(lines[a:a + random.randint(5, 80)])
            p = os.path.join(tmp, f"_mut{k}.soar")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(mutate(piece))
            files.append(p)
        bad = check_parser.run(files, release=True, show=3)
        if bad:
            keep = os.path.join(tempfile.gettempdir(), "soarer-parser-fuzz")
            os.makedirs(keep, exist_ok=True)
            print(f"{bad} mismatches; inputs are kept in {keep}")
            for f in files:
                with open(f, encoding="utf-8") as src, open(os.path.join(keep, os.path.basename(f)), "w",
                                                             encoding="utf-8") as dst:
                    dst.write(src.read())
            sys.exit(1)
    print(f"fuzz selfhost parser: {count} mutants (seed {seed}) identical")


if __name__ == "__main__":
    main()
