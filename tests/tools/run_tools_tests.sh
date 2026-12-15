#!/bin/sh
# Integration tests for the toolchain beyond the compiler test suite:
# formatter, language server, project/package commands, and headless demo runs.
set -e
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SOARER="$ROOT/bin/soarer"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
pass() { echo "ok   $1"; }
# the Python tools read and write UTF-8 everywhere (Windows defaults to its code page)
export PYTHONUTF8=1
WINDOWS=""
case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) WINDOWS=1 ;; esac
# python3 is called python on Windows
PY=python3
"$PY" -c "" >/dev/null 2>&1 || PY=python
# llvm-nm reads every object format (Git's nm on Windows does not read ARM64 objects)
NM=llvm-nm
command -v llvm-nm >/dev/null 2>&1 || NM=nm
CC="${CC:-cc}"
command -v "$CC" >/dev/null 2>&1 || CC=clang
# on Windows, clang (a `cc` on the PATH there may be a GCC that does not read ARM64 objects)
[ -n "$WINDOWS" ] && CC=clang
RTLIBS="-lpthread -lm"
[ -n "$WINDOWS" ] && RTLIBS="-lws2_32 -ldbghelp -lshell32 -fuse-ld=lld"
# `timeout` is not on every macOS (GitHub's runners lack it): fall back to gtimeout, then perl
limit() {
  secs="$1"; shift
  if command -v timeout >/dev/null 2>&1; then timeout "$secs" "$@"
  elif command -v gtimeout >/dev/null 2>&1; then gtimeout "$secs" "$@"
  else perl -e 'alarm shift; exec @ARGV or die "cannot run $ARGV[0]: $!\n"' "$secs" "$@"
  fi
}

# formatter: golden output and idempotence
cp "$ROOT/tests/tools/format_input.soar" "$TMP/f.soar"
"$SOARER" format "$TMP/f.soar" >/dev/null
diff -u "$ROOT/tests/tools/format_expected.soar" "$TMP/f.soar"
"$SOARER" format --check "$TMP/f.soar" >/dev/null
pass "format"

# language server over stdio
"$PY" "$ROOT/tests/tools/lsp_smoke.py" "$ROOT" > "$TMP/lsp.txt"
grep -q "unknown name \`scoer\`" "$TMP/lsp.txt"
grep -q "task double(x: int) -> int" "$TMP/lsp.txt"
grep -q "member completion: \['push'" "$TMP/lsp.txt"
pass "lsp"
if [ -x "$ROOT/build/soarer" ]; then
  pass "lsp stability ($("$PY" "$ROOT/tests/tools/lsp_stress.py" "$ROOT" 200 | sed 's/^lsp stress: //'))"
fi

# VS Code extension: end-to-end against the real soarer-lsp (needs node), and packaging
"$PY" "$ROOT/tools/package_vscode.py" --check --out "$TMP" > /dev/null
if command -v node >/dev/null && node --version >/dev/null 2>&1; then
  node "$ROOT/editors/vscode/test/extension.test.js" > "$TMP/vscode.txt" 2>&1 || { cat "$TMP/vscode.txt"; exit 1; }
  pass "vscode extension"
else
  pass "vscode extension (packaging only: node is missing or does not start, end-to-end test skipped)"
fi

# projects and packages (registry in a temp dir)
export SOARER_REGISTRY="$TMP/registry"
cd "$TMP"
"$SOARER" new app >/dev/null
"$SOARER" new geom >/dev/null
printf 'task circle_area(r: float) -> float => 3.0 * r * r\n' > geom/src/lib.soar
(cd geom && "$SOARER" publish >/dev/null)
cd app
"$SOARER" add geom 0.1 >/dev/null
printf 'use lib\nuse geom\nshow greet("pkg"), circle_area(2.0)\n' > src/main.soar
[ "$("$SOARER" run)" = "Hello, pkg! 12.0" ]
grep -q '"sha256"' soarer.lock
"$SOARER" test >/dev/null
pass "packages"
cd "$ROOT"

# debug info: the line table maps a task back to its Soarer source line
"$SOARER" build -g -q "$ROOT/tests/run/oop.soar" -o "$TMP/oopg"
if command -v atos >/dev/null && command -v nm >/dev/null; then
  addr=$(nm "$TMP/oopg" | awk '/Dog.sound/ {print "0x"$1; exit}')
  atos -o "$TMP/oopg.dSYM/Contents/Resources/DWARF/oopg" -l 0x100000000 "$addr" | grep -q "oop.soar:"
fi
# on Windows the debug info is CodeView in a PDB: function names and Soarer source lines
if [ -n "$WINDOWS" ] && command -v llvm-pdbutil >/dev/null 2>&1; then
  llvm-pdbutil dump --symbols "$TMP/oopg.pdb" > "$TMP/pdb.txt"
  grep -q "Dog.sound" "$TMP/pdb.txt" || { echo "no Dog.sound in the PDB"; head -40 "$TMP/pdb.txt"; exit 1; }
  llvm-pdbutil dump --l "$TMP/oopg.pdb" | grep -qi "oop.soar" || { echo "no oop.soar lines in the PDB"; exit 1; }
  pass "debug info (PDB: names and source lines)"
fi
# every run test also builds and runs correctly as a debugger build (-g, -O0)
for t in "$ROOT"/tests/run/*.soar; do
  b="${t%.soar}"
  [ -f "$b.in" ] && continue
  "$SOARER" build -g -q "$t" -o "$TMP/g"
  (cd "$(dirname "$t")" && "$TMP/g") > "$TMP/g.txt" 2>&1 || true
  diff -q "$b.out" "$TMP/g.txt" >/dev/null || { echo "-g output differs: $t"; diff "$b.out" "$TMP/g.txt" | head; exit 1; }
done
# variables, their types and the str formatter, read statically by lldb (no process)
cat > "$TMP/vars.soar" <<'SOAR'
object Hero
    name: str
    hp: int = 100
end
task play(rounds: int) -> int
    h = Hero("Ada")
    label = "brave"
    best: int? = 7
    total = rounds * 2 + h.hp + label.len + (best ?? 0)
    give total
end
level = 3
show play(level)
SOAR
"$SOARER" build -g -q "$TMP/vars.soar" -o "$TMP/vars"
if command -v lldb >/dev/null && [ -z "$WINDOWS" ]; then
  limit 120 lldb --batch -o "image lookup -v -r -n ^play" -o "target variable level" "$TMP/vars" > "$TMP/lldb.txt" 2>&1 || true
  for v in 'name = "rounds", type = "int"' 'name = "h", type = "Hero \*"' 'name = "label", type = "str \*"' \
           'name = "best", type = "int?"' '(long) level'; do
    grep -q "$v" "$TMP/lldb.txt" || { echo "missing in lldb output: $v"; cat "$TMP/lldb.txt"; exit 1; }
  done
  limit 120 lldb --batch -o "command script import \"$ROOT/tools/lldb/soarer_lldb.py\"" \
      -o "command script import \"$ROOT/tests/tools/lldb_formatters.py\"" -o "check_str $TMP/vars" 2>&1 \
      | grep -q "lldb formatters: ok"
fi
pass "debug info"

# freestanding: an object with no undefined symbols, linked into a C host
"$SOARER" build --freestanding -q "$ROOT/examples/freestanding/kernel.soar" -o "$TMP/kernel.o"
# (weak symbols, which COFF lists as undefined, have a default in the object)
[ -z "$("$NM" -u "$TMP/kernel.o" | grep -v '^ *[wv] ')" ]
"$CC" "$ROOT/examples/freestanding/host.c" "$TMP/kernel.o" -o "$TMP/host"
"$TMP/host" > "$TMP/host.txt"
grep -q "bounced=2  x: 15 1002 -4" "$TMP/host.txt"
grep -q "= 51440 (expected 51440)" "$TMP/host.txt"
grep -q "panic caught by host: index out of bounds" "$TMP/host.txt"
"$SOARER" build --freestanding -q --target aarch64-none-elf "$ROOT/examples/freestanding/kernel.soar" -o "$TMP/k64.o"
"$SOARER" build --freestanding -q --target thumbv7em-none-eabi "$ROOT/examples/freestanding/kernel.soar" -o "$TMP/k32.o"
printf '@export\ntask f(n: int) -> int\n    s = "n=$n"\n    give s.len\nend\n' > "$TMP/heap.soar"
if "$SOARER" build --freestanding -q "$TMP/heap.soar" -o "$TMP/heap.o" 2> "$TMP/heap.txt"; then exit 1; fi
grep -q "cannot be compiled freestanding" "$TMP/heap.txt"
printf 'show 1\n@export\ntask g() -> int => 1\n' > "$TMP/top.soar"
if "$SOARER" build --freestanding -q "$TMP/top.soar" -o "$TMP/top.o" 2> "$TMP/top.txt"; then exit 1; fi
grep -q "top-level statements never run" "$TMP/top.txt"
pass "freestanding"

# memory: every run test ends with no live objects (top-level variables are released
# before the report), in debug and release builds; a cycle is reported by type; the
# compiler warns about back references
for t in "$ROOT"/tests/run/*.soar; do
  [ -f "${t%.soar}.in" ] && continue
  for mode in "" --release; do
    (cd "$ROOT/tests/run" && SOARER_LEAKCHECK=1 "$SOARER" run $mode "$(basename "$t")" 2> "$TMP/leak.txt" >/dev/null) || true
    grep -q "leakcheck: 0 reference-counted" "$TMP/leak.txt" || { echo "leak in $t $mode"; cat "$TMP/leak.txt"; exit 1; }
  done
done
printf 'object Node\n    name: str\n    parent: Node?\n    children: [Node] = []\nend\ntask make()\n    r = Node("r")\n    r.children.push(Node("k", parent: r))\nend\nmake()\n' > "$TMP/cycle.soar"
SOARER_LEAKCHECK=1 "$SOARER" run "$TMP/cycle.soar" > "$TMP/cycle.txt" 2>&1
grep -q "warning\[cycle\]" "$TMP/cycle.txt"
grep -q "2  Node" "$TMP/cycle.txt"
pass "memory (leak check, cycles)"

# fuzzers and stress tests, a short pass (tests/fuzz/run_fuzz.sh --long for more)
"$PY" "$ROOT/tests/fuzz/fuzz_frontend.py" --cases 600 --seed 11 --ir 4 > "$TMP/fuzz.txt" 2>&1 || { cat "$TMP/fuzz.txt"; exit 1; }
"$PY" "$ROOT/tests/fuzz/fuzz_arith.py" --programs 4 --exprs 40 --seed 11 > "$TMP/fuzz.txt" 2>&1 || { cat "$TMP/fuzz.txt"; exit 1; }
"$PY" "$ROOT/tests/fuzz/fuzz_strings.py" --programs 2 --ops 100 --seed 11 > "$TMP/fuzz.txt" 2>&1 || { cat "$TMP/fuzz.txt"; exit 1; }
"$PY" "$ROOT/tests/fuzz/fuzz_json.py" --docs 150 --seed 11 > "$TMP/fuzz.txt" 2>&1 || { cat "$TMP/fuzz.txt"; exit 1; }
"$PY" "$ROOT/tests/fuzz/stress.py" > "$TMP/fuzz.txt" 2>&1 || { cat "$TMP/fuzz.txt"; exit 1; }
pass "fuzz and stress (short pass)"

# headless demos (SDL dummy video driver + software renderer); SOARER_SKIP_SDL=1 where
# there is no SDL2
if [ -z "$SOARER_SKIP_SDL" ]; then
  export SDL_VIDEODRIVER=dummy SDL_RENDER_DRIVER=software
  for demo in window_input comet_garden render3d ecs_swarm scene_picking physics_playground character_walk; do
    SOARER_FRAMES=20 SWARM=2000 COMET_BOT=1 "$SOARER" run --release "examples/games/$demo.soar" > "$TMP/$demo.txt"
  done
  pass "demos (headless)"
fi
for mode in "" --release; do
  "$SOARER" run $mode examples/games/allocators.soar > "$TMP/alloc.txt"
  grep -q "blocks in use after run: 0" "$TMP/alloc.txt"
  grep -q "peak 100000 bytes, checksum 3749250000.0" "$TMP/alloc.txt"
done
pass "allocators"
# the runtime's number sort against qsort, sanitized when the C compiler can
RT="$ROOT/runtime"
# (not on Windows: the sanitizers' runtime DLLs are not on the PATH there)
if [ -n "$WINDOWS" ] || ! "$CC" -O1 -g -fsanitize=address,undefined -I"$RT" "$ROOT/tests/runtime/sort_check.c" "$RT/soar_rt.c" \
     "$RT/soar_sys.c" "$RT/soar_net.c" -o "$TMP/sort_check" $RTLIBS 2>/dev/null; then
  "$CC" -O2 -I"$RT" "$ROOT/tests/runtime/sort_check.c" "$RT/soar_rt.c" "$RT/soar_sys.c" "$RT/soar_net.c" \
    -o "$TMP/sort_check" $RTLIBS
fi
"$TMP/sort_check" | grep -q "^ok "
pass "runtime sort"
if [ -z "$SOARER_SKIP_GPU" ]; then
  unset SDL_VIDEODRIVER SDL_RENDER_DRIVER
  SOARER_FRAMES=5 "$SOARER" run examples/games/gpu_interop.soar | grep -q "cube rendered: yes"
  SOARER_FRAMES=3 PARTICLES=20000 "$SOARER" run examples/games/gpu_particles.soar > "$TMP/particles.txt"
  grep -q "simd matches scalar: yes" "$TMP/particles.txt"
  grep -q "particles rendered: yes" "$TMP/particles.txt"
  pass "gpu interop"
fi
# self-hosting: the compiler written in Soarer matches the Python reference compiler. These
# run the Python toolchain through bin/soarer (a shell script), so they run on macOS and
# Linux; Windows uses the self-hosted compiler only.
if [ -z "$WINDOWS" ]; then
  # self-hosting: the lexer written in Soarer matches the Python lexer token for token
  "$PY" "$ROOT/tests/selfhost/check_lexer.py" > "$TMP/selfhost.txt" || { cat "$TMP/selfhost.txt"; exit 1; }
  pass "selfhost lexer ($(tail -1 "$TMP/selfhost.txt" | sed 's/^lexer: //'))"
  "$PY" "$ROOT/tests/selfhost/check_parser.py" > "$TMP/selfhost.txt" || { cat "$TMP/selfhost.txt"; exit 1; }
  pass "selfhost parser ($(tail -1 "$TMP/selfhost.txt" | sed 's/^parser: //'))"
  "$PY" "$ROOT/tests/selfhost/check_checker.py" > "$TMP/selfhost.txt" || { cat "$TMP/selfhost.txt"; exit 1; }
  pass "selfhost checker ($(tail -1 "$TMP/selfhost.txt" | sed 's/^checker: //'))"
  for mode in "" --nodebug --dwarf --freestanding; do
    "$PY" "$ROOT/tests/selfhost/check_codegen.py" --strict $mode > "$TMP/selfhost.txt" || { cat "$TMP/selfhost.txt"; exit 1; }
    pass "selfhost codegen ${mode:-(debug)} ($(tail -1 "$TMP/selfhost.txt" | sed 's/^codegen: //'))"
  done
  "$PY" "$ROOT/tests/selfhost/check_project.py" > "$TMP/selfhost.txt" || { cat "$TMP/selfhost.txt"; exit 1; }
  pass "selfhost projects ($(tail -1 "$TMP/selfhost.txt" | sed 's/^project: //'))"
  "$PY" "$ROOT/tests/selfhost/check_native.py" > "$TMP/selfhost.txt" || { cat "$TMP/selfhost.txt"; exit 1; }
  pass "selfhost compiler ($(tail -2 "$TMP/selfhost.txt" | tr '\n' ' ' | sed 's/native: //'))"
  out=$("$PY" "$ROOT/tests/selfhost/check_format.py")
  pass "selfhost format, lint, docs and repl ($out)"
  "$PY" "$ROOT/tests/selfhost/check_lsp.py" "$ROOT" --limit 25 --points 10 > "$TMP/lsp_cmp.txt" || { cat "$TMP/lsp_cmp.txt"; exit 1; }
  pass "selfhost language server ($(grep -c 'alike' "$TMP/lsp_cmp.txt") request kinds alike on $(tail -1 "$TMP/lsp_cmp.txt" | cut -d';' -f1))"
else
  pass "self-hosting comparisons (skipped on Windows: they run on macOS and Linux)"
fi
# documentation: every example compiles and runs; the website builds
"$PY" "$ROOT/tests/tools/check_docs.py" >/dev/null
"$PY" "$ROOT/website/build.py" >/dev/null
pass "docs and website"
echo "all tool tests passed"
