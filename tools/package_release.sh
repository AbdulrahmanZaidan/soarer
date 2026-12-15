#!/bin/sh
# Packs a release archive of the toolchain for this machine:
#
#   tools/package_release.sh OUTDIR
#
# Needs build/soarer (bootstrap/build.sh). On macOS the compiler in the archive is a
# universal binary (arm64 and x86_64). The archive unpacks to soarer-VERSION-OS-ARCH/ with
# bin/soarer, bin/soarer-lsp, stdlib/, runtime/, examples/, docs/ and tools/lldb/; the compiler finds the
# standard library next to its own folder, so no setup beyond PATH is needed. After packing,
# the archive is unpacked in a temporary folder and tried there: a program runs, a new
# project builds and runs, formatting works, and the language server answers.
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUTDIR="${1:?usage: tools/package_release.sh OUTDIR}"
mkdir -p "$OUTDIR"
OUTDIR="$(cd "$OUTDIR" && pwd)"
[ -x "$ROOT/build/soarer" ] || { echo "package: build/soarer is missing (run bootstrap/build.sh)" >&2; exit 1; }
VERSION="$(sed -n 's/^fixed VERSION = "\(.*\)"$/\1/p' "$ROOT/selfhost/soarer.soar")"
case "$(uname -s)" in
  Darwin) OS=macos; ARCH=universal ;;
  Linux) OS=linux
    case "$(uname -m)" in
      arm64|aarch64) ARCH=arm64 ;;
      *) ARCH=x86_64 ;;
    esac ;;
  *) echo "package: unsupported system $(uname -s)" >&2; exit 1 ;;
esac
NAME="soarer-$VERSION-$OS-$ARCH"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
PKG="$WORK/$NAME"
mkdir -p "$PKG/bin" "$PKG/tools"

if [ "$OS" = macos ]; then
  # the other CPU's compiler, built by this one, then one binary for both
  OTHER=x86_64-apple-macos13
  [ "$(uname -m)" = x86_64 ] && OTHER=arm64-apple-macos13
  (cd "$ROOT" && SOARER_HOME="$ROOT" SOARER_TARGET=$OTHER build/soarer build --release -q \
    selfhost/soarer.soar -o "$WORK/soarer-other")
  lipo -create "$ROOT/build/soarer" "$WORK/soarer-other" -output "$PKG/bin/soarer"
else
  cp "$ROOT/build/soarer" "$PKG/bin/soarer"
fi
cat > "$PKG/bin/soarer-lsp" <<'EOF'
#!/bin/sh
# The Soarer language server (for editors such as the VS Code extension): `soarer lsp`.
exec "$(dirname "$0")/soarer" lsp "$@"
EOF
chmod 755 "$PKG/bin/soarer" "$PKG/bin/soarer-lsp"
cp -R "$ROOT/stdlib" "$ROOT/runtime" "$ROOT/examples" "$ROOT/docs" "$PKG/"
cp -R "$ROOT/tools/lldb" "$PKG/tools/"
cp "$ROOT/LICENSE" "$ROOT/README.md" "$ROOT/CHANGELOG.md" "$PKG/"
find "$PKG" -name '__pycache__' -prune -exec rm -rf {} +
find "$PKG" -name '.DS_Store' -delete
cat > "$PKG/INSTALL.txt" <<EOF
Soarer $VERSION ($OS, $ARCH)

Put the bin folder on your PATH:

    export PATH="$(printf '%s' '$PWD')/bin:\$PATH"

Soarer compiles through clang, so clang must be installed (Xcode command line tools on
macOS: xcode-select --install; on Linux: apt-get install clang). Windowed programs also
need SDL2 (brew install sdl2, or apt-get install libsdl2-dev).

    soarer run examples/hello.soar
    soarer new mygame && cd mygame && soarer run
EOF
(cd "$WORK" && tar -czf "$OUTDIR/$NAME.tar.gz" "$NAME")
(cd "$OUTDIR" && { shasum -a 256 "$NAME.tar.gz" 2>/dev/null || sha256sum "$NAME.tar.gz"; } > "$NAME.tar.gz.sha256")

# try the archive as a user would: unpacked somewhere else, no SOARER_HOME
TRY="$WORK/try"
mkdir -p "$TRY"
(cd "$TRY" && tar -xzf "$OUTDIR/$NAME.tar.gz")
(
  unset SOARER_HOME
  export HOME="$TRY/home"
  mkdir -p "$HOME"
  cd "$TRY"
  "$TRY/$NAME/bin/soarer" --version
  out="$("$TRY/$NAME/bin/soarer" run "$TRY/$NAME/examples/hello.soar")"
  [ -n "$out" ] || { echo "package: hello printed nothing" >&2; exit 1; }
  "$TRY/$NAME/bin/soarer" new trial >/dev/null
  (cd trial && "$TRY/$NAME/bin/soarer" run >/dev/null && "$TRY/$NAME/bin/soarer" format --check src >/dev/null)
  # the language server answers initialize, then shuts down (killed after 20 s if not)
  lsp_msg() { printf 'Content-Length: %d\r\n\r\n%s' "${#1}" "$1"; }
  { lsp_msg '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}'
    lsp_msg '{"jsonrpc":"2.0","id":2,"method":"shutdown"}'
    lsp_msg '{"jsonrpc":"2.0","method":"exit"}'; } > "$TRY/lsp.in"
  "$TRY/$NAME/bin/soarer-lsp" < "$TRY/lsp.in" > "$TRY/lsp.out" 2>&1 &
  lsp_pid=$!
  ( sleep 20; kill "$lsp_pid" 2>/dev/null ) &
  dog=$!
  wait "$lsp_pid" || true
  kill "$dog" 2>/dev/null || true
  grep -q '"soarer-lsp"' "$TRY/lsp.out" || { echo "package: the language server did not answer" >&2; exit 1; }
  if [ "$OS" = macos ] && [ "$(uname -m)" = arm64 ] && arch -x86_64 /usr/bin/true 2>/dev/null; then
    arch -x86_64 "$TRY/$NAME/bin/soarer" run "$TRY/$NAME/examples/hello.soar" >/dev/null
  fi
)
echo "packed $OUTDIR/$NAME.tar.gz ($(wc -c < "$OUTDIR/$NAME.tar.gz" | tr -d ' ') bytes), tried it unpacked"
