"""Differential fuzzing of the self-hosted lexer: random inputs, built from pieces of real
Soarer code, the characters the lexer treats specially and random Unicode, must give the
same tokens and errors from selfhost/lexer.soar as from the Python lexer.

    python3 tests/fuzz/fuzz_selfhost_lexer.py [count] [seed]
"""
import glob
import os
import random
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SPECIAL = ['"', '"""', "'", "\\", "$", "${", "}", "{", "(", ")", "[", "]", "-[", "]-", "--", "\n", "\r\n",
           "\r", "\t", " ", ".", "..", "..<", "0x", "0b", "1e", "_", "\\u{", "\\x", "r\"", ";", "#", "`",
           "é", "→", "²", "٣", "日本", "\U0001F600", "\0", "\\n", "\\$"]


def pieces():
    out = []
    for f in glob.glob(os.path.join(ROOT, "stdlib", "*.soar")) + glob.glob(os.path.join(ROOT, "tests", "run", "*.soar")):
        text = open(f, encoding="utf-8").read()
        for _ in range(40):
            a = random.randrange(len(text))
            out.append(text[a:a + random.randint(1, 40)])
    return out


def sample(src):
    parts = []
    for _ in range(random.randint(1, 60)):
        r = random.random()
        if r < 0.5:
            parts.append(random.choice(src))
        elif r < 0.85:
            parts.append(random.choice(SPECIAL))
        else:
            parts.append(chr(random.choice([random.randint(32, 126), random.randint(0x80, 0x7FF),
                                            random.randint(0x800, 0xD7FF), random.randint(0x10000, 0x1FFFF)])))
    return "".join(parts)


def main():
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 400
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    random.seed(seed)
    src = pieces()
    with tempfile.TemporaryDirectory() as tmp:
        files = []
        for k in range(count):
            p = os.path.join(tmp, f"_fuzz{k}.soar")
            # newline="" keeps \r characters as written; the lexers see them after reading
            with open(p, "w", encoding="utf-8", newline="") as fh:
                fh.write(sample(src))
            files.append(p)
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "selfhost", "check_lexer.py"),
                            "--release", *files], capture_output=True, text=True)
        print(r.stdout[-3000:].strip())
        if r.returncode != 0:
            print(r.stderr[-2000:])
            sys.exit(1)
    print(f"fuzz selfhost lexer: {count} random inputs (seed {seed}) identical")


if __name__ == "__main__":
    main()
