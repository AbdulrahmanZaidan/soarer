#!/bin/sh
# Integration tests for the toolchain beyond the compiler test suite:
# formatter, language server, project/package commands, and headless demo runs.
set -e
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
MICA="$ROOT/bin/mica"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
pass() { echo "ok   $1"; }

# formatter: golden output and idempotence
cp "$ROOT/tests/tools/format_input.mica" "$TMP/f.mica"
"$MICA" format "$TMP/f.mica" >/dev/null
diff -u "$ROOT/tests/tools/format_expected.mica" "$TMP/f.mica"
"$MICA" format --check "$TMP/f.mica" >/dev/null
pass "format"

# language server over stdio
python3 "$ROOT/tests/tools/lsp_smoke.py" "$ROOT" > "$TMP/lsp.txt"
grep -q "unknown name \`scoer\`" "$TMP/lsp.txt"
grep -q "task double(x: int) -> int" "$TMP/lsp.txt"
grep -q "member completion: \['push'" "$TMP/lsp.txt"
pass "lsp"

# projects and packages (registry in a temp dir)
export MICA_REGISTRY="$TMP/registry"
cd "$TMP"
"$MICA" new app >/dev/null
"$MICA" new geom >/dev/null
printf 'task circle_area(r: float) -> float => 3.0 * r * r\n' > geom/src/lib.mica
(cd geom && "$MICA" publish >/dev/null)
cd app
"$MICA" add geom 0.1 >/dev/null
printf 'use lib\nuse geom\nshow greet("pkg"), circle_area(2.0)\n' > src/main.mica
[ "$("$MICA" run)" = "Hello, pkg! 12.0" ]
grep -q '"sha256"' mica.lock
"$MICA" test >/dev/null
pass "packages"
cd "$ROOT"

# debug info: the line table maps a task back to its Mica source line
"$MICA" build -g -q "$ROOT/tests/run/oop.mica" -o "$TMP/oopg"
if command -v atos >/dev/null && command -v nm >/dev/null; then
  addr=$(nm "$TMP/oopg" | awk '/Dog.sound/ {print "0x"$1; exit}')
  atos -o "$TMP/oopg.dSYM/Contents/Resources/DWARF/oopg" -l 0x100000000 "$addr" | grep -q "oop.mica:"
fi
pass "debug info"

# headless demos (SDL dummy video driver + software renderer)
export SDL_VIDEODRIVER=dummy SDL_RENDER_DRIVER=software
for demo in window_input comet_garden render3d ecs_swarm; do
  MICA_FRAMES=20 SWARM=2000 COMET_BOT=1 "$MICA" run --release "examples/games/$demo.mica" > "$TMP/$demo.txt"
done
pass "demos (headless)"
"$MICA" run --release examples/games/allocators.mica | grep -q "blocks in use after run: 0"
pass "allocators"
if [ -z "$MICA_SKIP_GPU" ]; then
  unset SDL_VIDEODRIVER SDL_RENDER_DRIVER
  MICA_FRAMES=5 "$MICA" run examples/games/gpu_interop.mica | grep -q "cube rendered: yes"
  pass "gpu interop"
fi
# documentation: every example compiles and runs; the website builds
python3 "$ROOT/tests/tools/check_docs.py" >/dev/null
python3 "$ROOT/website/build.py" >/dev/null
pass "docs and website"
echo "all tool tests passed"
