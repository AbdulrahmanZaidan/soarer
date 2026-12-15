#!/bin/sh
# Builds the Soarer compiler with no Python: only a C toolchain (clang) is needed.
#
#   stage 0: clang compiles the seed (the compiler's own LLVM IR for this CPU, kept in
#            bootstrap/) and the C runtime
#   stage 1: stage 0 compiles the compiler's source (selfhost/soarer.soar)
#   stage 2: stage 1 compiles it again; stage 1 and stage 2 must be identical
#
# The result is build/soarer, which bin/soarer then uses for build, run, check and test.
#   bootstrap/build.sh [--keep]     (--keep leaves the stages in build/bootstrap/)
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/build/bootstrap"
CC="${SOARER_CC:-clang}"
CPU="$(uname -m)"
case "$(uname -s)" in
  # Windows on Arm runs Git Bash as x86_64: what counts is the CPU clang compiles for
  MINGW*|MSYS*|CYGWIN*) CPU="$("$CC" -dumpmachine | cut -d- -f1)" ;;
esac
case "$CPU" in
  arm64|aarch64) ARCH=aarch64 ;;
  x86_64|amd64) ARCH=x86_64 ;;
  *) echo "bootstrap: no seed for this CPU ($CPU); build with the Python toolchain instead:" >&2
     echo "  bin/soarer build --release selfhost/soarer.soar -o build/soarer" >&2
     exit 1 ;;
esac
SEED="$ROOT/bootstrap/soarer-$ARCH.ll.gz"
[ -f "$SEED" ] || { echo "bootstrap: missing $SEED" >&2; exit 1; }
rm -rf "$OUT"
mkdir -p "$OUT/stage0" "$OUT/stage1" "$OUT/stage2"
LIBS="-lpthread -lm"
EXE=""
case "$(uname -s)" in
  Linux) LIBS="$LIBS -ldl" ;;
  MINGW*|MSYS*|CYGWIN*|Windows_NT)
    # Windows (Git Bash): clang targets the MSVC libraries; lld links reproducibly (no time
    # stamp, so stages 1 and 2 can be compared) with an 8 MB main stack like Linux and macOS
    LIBS="-lws2_32 -ldbghelp -lshell32 -fuse-ld=lld -Wl,-Brepro -Wl,-STACK:8388608"
    EXE=".exe" ;;
esac

echo "stage 0: clang builds the seed ($ARCH)"
gunzip -c "$SEED" > "$OUT/seed.ll"
# LLVM 22 made llvm.coro.end return void (it gave i1): rewrite the seed's two uses for it
# (the i1 form is tried: if this clang rejects it, the seed gets the void form)
printf 'declare i1 @llvm.coro.end(ptr, i1, token)\ndefine void @probe(ptr %%h) {\n  %%e = call i1 @llvm.coro.end(ptr %%h, i1 false, token none)\n  ret void\n}\n' > "$OUT/probe.ll"
# (read and verified only: code generation would crash on a coro.end outside a coroutine)
if ! "$CC" -S -emit-llvm -x ir "$OUT/probe.ll" -o "$OUT/probe.out" -Wno-override-module >/dev/null 2>&1; then
  echo "stage 0: this clang wants llvm.coro.end to return void"
  sed -e 's/^declare i1 @llvm\.coro\.end(/declare void @llvm.coro.end(/' \
      -e 's/^\( *\)%[A-Za-z0-9_.]* = call i1 @llvm\.coro\.end(/\1call void @llvm.coro.end(/' \
      "$OUT/seed.ll" > "$OUT/seed2.ll" && mv "$OUT/seed2.ll" "$OUT/seed.ll"
fi
for f in soar_rt soar_sys soar_net; do
  "$CC" -O2 -DNDEBUG -ffunction-sections -fdata-sections -c "$ROOT/runtime/$f.c" -o "$OUT/$f.o"
done
# stage 0 only compiles stage 1, so it is built without optimisation: much faster to build
# (about 1 s instead of 5), and the result is the same
"$CC" -O0 -x ir "$OUT/seed.ll" -x none "$OUT/soar_rt.o" "$OUT/soar_sys.o" "$OUT/soar_net.o" \
  -o "$OUT/stage0/soarer$EXE" -Wno-override-module $LIBS

export SOARER_HOME="$ROOT"
# source locations in the IR are relative to the working folder: build from the root
cd "$ROOT"
echo "stage 1: stage 0 compiles selfhost/soarer.soar"
"$OUT/stage0/soarer$EXE" build --release -q selfhost/soarer.soar -o "$OUT/stage1/soarer$EXE" \
  --emit-ir "$OUT/stage1/soarer.ll"
echo "stage 2: stage 1 compiles it again"
"$OUT/stage1/soarer$EXE" build --release -q selfhost/soarer.soar -o "$OUT/stage2/soarer$EXE" \
  --emit-ir "$OUT/stage2/soarer.ll"
if ! cmp -s "$OUT/stage1/soarer.ll" "$OUT/stage2/soarer.ll"; then
  echo "bootstrap: stage 1 and stage 2 generate different IR" >&2; exit 1
fi
if ! cmp -s "$OUT/stage1/soarer$EXE" "$OUT/stage2/soarer$EXE"; then
  echo "bootstrap: stage 1 and stage 2 executables differ" >&2; exit 1
fi
mkdir -p "$ROOT/build"
cp "$OUT/stage2/soarer$EXE" "$ROOT/build/soarer$EXE"
# stages 1 and 2 generate code for SOARER_TARGET when it is set: compare with that CPU's seed
CHECK="$SEED"
case "${SOARER_TARGET:-}" in
  x86_64*) CHECK="$ROOT/bootstrap/soarer-x86_64.ll.gz" ;;
  aarch64*|arm64*) CHECK="$ROOT/bootstrap/soarer-aarch64.ll.gz" ;;
esac
if gunzip -c "$CHECK" | cmp -s - "$OUT/stage2/soarer.ll"; then
  echo "seed is current: stage 2 generates exactly the seed's IR"
else
  echo "note: the seed is older than selfhost/ (stage 2's IR differs from it); tools/update_seed.sh refreshes it"
fi
[ "$1" = "--keep" ] || rm -rf "$OUT"
echo "built build/soarer$EXE (stages 1 and 2 identical, $(wc -c < "$ROOT/build/soarer$EXE" | tr -d ' ') bytes)"
