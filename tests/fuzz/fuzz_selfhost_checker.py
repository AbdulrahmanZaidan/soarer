"""Differential fuzzing of the self-hosted type checker: mutants of real Soarer programs must
give the same declarations, types and diagnostics from selfhost/checker.soar as from the
Python checker (for the checker stages written in Soarer so far).

Most mutations keep the program parseable, so that they reach the checker: a name is
replaced by another name (a type, a misspelling, a module member), a number by an edge-case
number, or a type argument list is changed.

    python3 tests/fuzz/fuzz_selfhost_checker.py [count] [seed]
"""
import glob
import os
import random
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests", "selfhost"))

import check_checker  # noqa: E402

NAMES = ["int", "float", "str", "bool", "char", "u8", "i8", "u64", "i64", "f32", "byte", "void", "cstr",
         "f32x4", "f32x8", "i32x4", "u8x16", "f64x4", "Weak", "Future", "Channel", "Generator", "view",
         "rawptr", "Number", "Comparable", "Any", "Error", "Vec2", "Vec3", "Mat4", "Window", "Json",
         "Arena", "Player", "T", "K", "V", "Self", "math", "fs", "x", "Int", "String", "Strng"]
NUMBERS = ["0", "1", "-1", "255", "256", "-129", "127", "128", "65535", "4294967296",
           "9223372036854775807", "9223372036854775808", "18446744073709551615", "18446744073709551616",
           "-9223372036854775808", "1.5", "0x10", "1 << 70", "2 ** 63", "7 / 2"]
WORD = re.compile(r"\b[A-Za-z_]\w*\b")
NUMBER = re.compile(r"(?<![\w.])\d[\w.]*")
DECL_LINE = re.compile(r"[ \t]*(\w+\s*:|task |object |shape |choices |trait |alias |[A-Z]\w*\s*(=|\(|$))")


def typo(name):
    if len(name) < 2:
        return name + "x"
    k = random.randrange(len(name))
    r = random.random()
    if r < 0.3:
        return name[:k] + name[k + 1:]
    if r < 0.6 and k + 1 < len(name):
        return name[:k] + name[k + 1] + name[k] + name[k + 2:]
    return name[:k] + random.choice("aeiouxyz") + name[k:]


def mutate(text):
    for _ in range(random.randint(1, 4)):
        r = random.random()
        if r < 0.5:
            spots = list(WORD.finditer(text))
            decl = [m for m in spots if DECL_LINE.match(text, text.rfind("\n", 0, m.start()) + 1)]
            if decl and random.random() < 0.7:
                spots = decl  # declarations are what the checker stages so far look at
            if not spots:
                continue
            m = random.choice(spots)
            new = random.choice(NAMES) if random.random() < 0.6 else typo(m.group())
            text = text[:m.start()] + new + text[m.end():]
        elif r < 0.75:
            spots = list(NUMBER.finditer(text))
            if not spots:
                continue
            m = random.choice(spots)
            text = text[:m.start()] + random.choice(NUMBERS) + text[m.end():]
        elif r < 0.9:
            spots = [m for m in WORD.finditer(text) if m.group()[:1].isupper()]
            if not spots:
                continue
            m = random.choice(spots)
            args = ", ".join(random.choice(NAMES[:12] + ["T"]) for _ in range(random.randint(1, 3)))
            text = text[:m.end()] + f"<{args}>" + text[m.end():]
        else:
            lines = text.split("\n")
            k = random.randrange(len(lines))
            lines.insert(k, lines[random.randrange(len(lines))])
            text = "\n".join(lines)
    return text


def main():
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    random.seed(seed)
    sources = sorted(glob.glob(os.path.join(ROOT, "tests", "run", "*.soar")) +
                     glob.glob(os.path.join(ROOT, "examples", "**", "*.soar"), recursive=True) +
                     glob.glob(os.path.join(ROOT, "stdlib", "*.soar")) +
                     glob.glob(os.path.join(ROOT, "tests", "selfhost", "check_cases", "*.cases")))
    texts = [open(f, encoding="utf-8").read() for f in sources]
    with tempfile.TemporaryDirectory() as tmp:
        tmp = os.path.realpath(tmp)
        files = []
        for k in range(count):
            p = os.path.join(tmp, f"_mut{k}.soar")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(mutate(random.choice(texts)))
            files.append(p)
        bad = check_checker.run(files, release=True, show=3)
        if bad:
            keep = os.path.join(tempfile.gettempdir(), "soarer-checker-fuzz")
            os.makedirs(keep, exist_ok=True)
            print(f"{bad} mismatches; inputs are kept in {keep}")
            for f in files:
                with open(f, encoding="utf-8") as src, open(os.path.join(keep, os.path.basename(f)), "w",
                                                             encoding="utf-8") as dst:
                    dst.write(src.read())
            sys.exit(1)
    print(f"fuzz selfhost checker: {count} mutants (seed {seed}) identical")


if __name__ == "__main__":
    main()
