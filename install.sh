#!/bin/sh
# Installs a released Soarer toolchain (macOS, or Linux on x86_64 or arm64):
#
#   curl -fsSL https://raw.githubusercontent.com/AbdulrahmanZaidan/soarer/master/install.sh | sh
#
# Settings (environment variables):
#   SOARER_VERSION      a release such as 0.3.0 (default: the latest release)
#   SOARER_INSTALL_DIR  where to install (default: ~/.soarer)
#   SOARER_ARCHIVE      install this downloaded archive instead of fetching one
#
# The toolchain goes to SOARER_INSTALL_DIR/VERSION, and SOARER_INSTALL_DIR/current points
# at it; add SOARER_INSTALL_DIR/current/bin to PATH. Nothing outside that folder changes.
set -e
REPO="AbdulrahmanZaidan/soarer"
DIR="${SOARER_INSTALL_DIR:-$HOME/.soarer}"

say() { printf '%s\n' "$*"; }
die() { printf 'install: %s\n' "$*" >&2; exit 1; }

case "$(uname -s)" in
  Darwin) OS=macos; ARCH=universal ;;
  Linux) OS=linux
    case "$(uname -m)" in
      x86_64|amd64) ARCH=x86_64 ;;
      arm64|aarch64) ARCH=arm64 ;;
      *) die "no release for this CPU ($(uname -m)); build from source instead (see README.md)" ;;
    esac ;;
  *) die "no release for $(uname -s) yet (macOS and Linux only)" ;;
esac

fetch() {   # fetch URL FILE
  if command -v curl >/dev/null 2>&1; then curl -fsSL "$1" -o "$2"
  elif command -v wget >/dev/null 2>&1; then wget -q "$1" -O "$2"
  else die "needs curl or wget"; fi
}

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

if [ -n "$SOARER_ARCHIVE" ]; then
  ARCHIVE="$SOARER_ARCHIVE"
  [ -f "$ARCHIVE" ] || die "no such archive: $ARCHIVE"
else
  VERSION="${SOARER_VERSION:-}"
  if [ -z "$VERSION" ]; then
    fetch "https://api.github.com/repos/$REPO/releases/latest" "$TMP/latest.json" ||
      die "could not look up the latest release"
    VERSION="$(sed -n 's/.*"tag_name": *"v\{0,1\}\([^"]*\)".*/\1/p' "$TMP/latest.json" | head -n 1)"
    [ -n "$VERSION" ] || die "could not read the latest release's version"
  fi
  NAME="soarer-$VERSION-$OS-$ARCH.tar.gz"
  URL="https://github.com/$REPO/releases/download/v$VERSION/$NAME"
  say "downloading $NAME"
  fetch "$URL" "$TMP/$NAME" || die "could not download $URL"
  fetch "$URL.sha256" "$TMP/$NAME.sha256" || die "could not download $URL.sha256"
  want="$(cut -d ' ' -f 1 < "$TMP/$NAME.sha256")"
  if command -v shasum >/dev/null 2>&1; then got="$(shasum -a 256 "$TMP/$NAME" | cut -d ' ' -f 1)"
  else got="$(sha256sum "$TMP/$NAME" | cut -d ' ' -f 1)"; fi
  [ "$want" = "$got" ] || die "checksum mismatch for $NAME (expected $want, got $got)"
  ARCHIVE="$TMP/$NAME"
fi

mkdir -p "$TMP/unpack"
tar -xzf "$ARCHIVE" -C "$TMP/unpack"
TOP="$(ls "$TMP/unpack" | head -n 1)"
[ -x "$TMP/unpack/$TOP/bin/soarer" ] || die "the archive has no bin/soarer"
VER="${TOP#soarer-}"
VER="${VER%-$OS-$ARCH}"
mkdir -p "$DIR"
rm -rf "$DIR/$VER"
mv "$TMP/unpack/$TOP" "$DIR/$VER"
ln -sfn "$DIR/$VER" "$DIR/current"
say "installed Soarer $VER in $DIR/$VER"
"$DIR/current/bin/soarer" --version

if ! command -v clang >/dev/null 2>&1; then
  say ""
  say "Soarer compiles through clang, which is not installed:"
  if [ "$OS" = macos ]; then say "  xcode-select --install"; else say "  sudo apt-get install clang   (or your system's clang package)"; fi
fi
case ":$PATH:" in
  *":$DIR/current/bin:"*) ;;
  *) say ""
     say "Add Soarer to your PATH (and to your shell's profile to keep it):"
     say "  export PATH=\"$DIR/current/bin:\$PATH\"" ;;
esac
say ""
say "Try it:  soarer new hello && cd hello && soarer run"
