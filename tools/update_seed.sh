#!/bin/sh
# Regenerates the bootstrap seeds (bootstrap/soarer-<cpu>.ll.gz): the LLVM IR of the
# self-hosted compiler for each CPU. The IR does not depend on the operating system (macOS
# and Linux give the same module), only on the CPU (fused multiply-add on ARM64).
#   tools/update_seed.sh        (uses build/soarer, else the Python toolchain)
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SOARER="$ROOT/build/soarer"
[ -x "$SOARER" ] || SOARER="$ROOT/bin/soarer"
TMP="$(mktemp -d)"
# source locations in the IR are relative to the working folder: build from the root
cd "$ROOT"
for pair in aarch64:aarch64-unknown-linux-gnu x86_64:x86_64-unknown-linux-gnu; do
  arch="${pair%%:*}"; triple="${pair#*:}"
  # the build stops at linking (no cross C library), after the IR is written
  SOARER_HOME="$ROOT" "$SOARER" build --release -q selfhost/soarer.soar --target "$triple" \
    -o "$TMP/x" --emit-ir "$TMP/$arch.ll" >/dev/null 2>&1 || true
  [ -s "$TMP/$arch.ll" ] || { echo "update_seed: no IR for $arch" >&2; exit 1; }
  gzip -n -9 -c "$TMP/$arch.ll" > "$ROOT/bootstrap/soarer-$arch.ll.gz"
  echo "bootstrap/soarer-$arch.ll.gz: $(wc -c < "$ROOT/bootstrap/soarer-$arch.ll.gz" | tr -d ' ') bytes"
done
rm -rf "$TMP"
