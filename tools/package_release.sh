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
VERSION="$(sed -n 's/^fixed VERSION = "\(.*\)"$/\1/p' "$ROOT/selfhost/soarer.soar")"
case "$(uname -s)" in
  Darwin) OS=macos; ARCH=universal ;;
  Linux) OS=linux
    case "$(uname -m)" in
      arm64|aarch64) ARCH=arm64 ;;
      *) ARCH=x86_64 ;;
    esac ;;
  MINGW*|MSYS*|CYGWIN*) OS=windows
    # Git Bash runs as x86_64 on Windows on Arm: ask clang which CPU it builds for
    case "$(clang -dumpmachine | cut -d- -f1)" in
      arm64|aarch64) ARCH=arm64 ;;
      *) ARCH=x86_64 ;;
    esac ;;
  *) echo "package: unsupported system $(uname -s)" >&2; exit 1 ;;
esac
EXE=""
[ "$OS" = windows ] && EXE=".exe"
NAME="soarer-$VERSION-$OS-$ARCH"
[ -f "$ROOT/build/soarer$EXE" ] || { echo "package: build/soarer$EXE is missing (run bootstrap/build.sh)" >&2; exit 1; }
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
  cp "$ROOT/build/soarer$EXE" "$PKG/bin/soarer$EXE"
fi
if [ "$OS" = windows ]; then
  printf '@"%%~dp0soarer.exe" lsp %%*\r\n' > "$PKG/bin/soarer-lsp.cmd"
else
  cat > "$PKG/bin/soarer-lsp" <<'EOF'
#!/bin/sh
# The Soarer language server (for editors such as the VS Code extension): `soarer lsp`.
exec "$(dirname "$0")/soarer" lsp "$@"
EOF
  chmod 755 "$PKG/bin/soarer" "$PKG/bin/soarer-lsp"
fi
cp -R "$ROOT/stdlib" "$ROOT/runtime" "$ROOT/examples" "$ROOT/docs" "$PKG/"
cp -R "$ROOT/tools/lldb" "$PKG/tools/"
cp "$ROOT/LICENSE" "$ROOT/README.md" "$ROOT/CHANGELOG.md" "$PKG/"
find "$PKG" -name '__pycache__' -prune -exec rm -rf {} +
find "$PKG" -name '.DS_Store' -delete
if [ "$OS" = windows ]; then
  cat > "$PKG/INSTALL.txt" <<EOF
Soarer $VERSION (Windows, $ARCH)

Add the bin folder to your PATH. Soarer compiles through clang and links with the
Microsoft C libraries, so it needs:
  - LLVM (clang and lld): winget install LLVM.LLVM
  - the Visual Studio Build Tools with "Desktop development with C++" (the C libraries
    and the Windows SDK): winget install Microsoft.VisualStudio.2022.BuildTools

    soarer run examples\\hello.soar
    soarer new mygame
    cd mygame
    soarer run
EOF
  ARCHIVE="$NAME.zip"
  (cd "$WORK" && powershell -NoProfile -Command "Compress-Archive -Path '$NAME' -DestinationPath 'out.zip'" && mv out.zip "$OUTDIR/$ARCHIVE")
else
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
  ARCHIVE="$NAME.tar.gz"
  (cd "$WORK" && tar -czf "$OUTDIR/$ARCHIVE" "$NAME")
fi
(cd "$OUTDIR" && { shasum -a 256 "$ARCHIVE" 2>/dev/null || sha256sum "$ARCHIVE"; } > "$ARCHIVE.sha256")

# try the archive as a user would: unpacked somewhere else, no SOARER_HOME
TRY="$WORK/try"
mkdir -p "$TRY"
if [ "$OS" = windows ]; then
  (cd "$TRY" && powershell -NoProfile -Command "Expand-Archive -Path '$(cygpath -w "$OUTDIR/$ARCHIVE")' -DestinationPath '.'")
else
  (cd "$TRY" && tar -xzf "$OUTDIR/$ARCHIVE")
fi
(
  unset SOARER_HOME
  export HOME="$TRY/home"
  mkdir -p "$HOME"
  cd "$TRY"
  "$TRY/$NAME/bin/soarer$EXE" --version
  out="$("$TRY/$NAME/bin/soarer$EXE" run "$TRY/$NAME/examples/hello.soar")"
  [ -n "$out" ] || { echo "package: hello printed nothing" >&2; exit 1; }
  "$TRY/$NAME/bin/soarer$EXE" new trial >/dev/null
  (cd trial && "$TRY/$NAME/bin/soarer$EXE" run >/dev/null && "$TRY/$NAME/bin/soarer$EXE" format --check src >/dev/null)
  # the language server answers initialize, then shuts down (killed after 20 s if not)
  lsp_msg() { printf 'Content-Length: %d\r\n\r\n%s' "${#1}" "$1"; }
  { lsp_msg '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}'
    lsp_msg '{"jsonrpc":"2.0","id":2,"method":"shutdown"}'
    lsp_msg '{"jsonrpc":"2.0","method":"exit"}'; } > "$TRY/lsp.in"
  "$TRY/$NAME/bin/soarer$EXE" lsp < "$TRY/lsp.in" > "$TRY/lsp.out" 2>&1 &
  lsp_pid=$!
  ( sleep 20; kill "$lsp_pid" 2>/dev/null ) &
  dog=$!
  wait "$lsp_pid" || true
  kill "$dog" 2>/dev/null || true
  grep -q '"soarer-lsp"' "$TRY/lsp.out" || { echo "package: the language server did not answer" >&2; exit 1; }
  if [ "$OS" = macos ] && [ "$(uname -m)" = arm64 ] && arch -x86_64 /usr/bin/true 2>/dev/null; then
    arch -x86_64 "$TRY/$NAME/bin/soarer$EXE" run "$TRY/$NAME/examples/hello.soar" >/dev/null
  fi
)
echo "packed $OUTDIR/$ARCHIVE ($(wc -c < "$OUTDIR/$ARCHIVE" | tr -d ' ') bytes), tried it unpacked"
