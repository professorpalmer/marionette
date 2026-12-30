#!/usr/bin/env bash
# Builds the Linux AppImage.
#
#   tools/package/linux.sh --engine DIR [--version X.Y.Z] [--out DIR] [--bin EXE | --compile]
#
# 1. A release build (cargo_release.sh). `--bin EXE` uses a binary that is built already,
#    and `--compile` stops here.
# 2. The AppDir: usr/bin/marionette and speech-local, the browser engine (`--engine`, the folder that holds
#    "OpenCode Browser Engine") in usr/lib/marionette-rune, the version file, the desktop file and
#    the icon.
# 3. The AppImage: the pinned type 2 runtime, then the AppDir as a SquashFS image (zstd).
# 4. The feed of the package, feed-linux-x64.json.
#
# The AppImage steps follow apps/desktop/scripts/package-linux.sh of OpenCode (MIT, see mac.sh).
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
# shellcheck source=cargo_release.sh
. "$HERE/cargo_release.sh"
# shellcheck source=flavor.sh
. "$HERE/flavor.sh"

ID=gg.puppetmaster.marionette-rune
ENGINE_NAME="OpenCode Browser Engine"
RUNTIME_URL=https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64
RUNTIME_SHA=2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d

die() { echo "linux.sh: $*" >&2; exit 1; }

version="" out="$ROOT/dist" engine="" bin="" compile=""
while [ $# -gt 0 ]; do
  case "$1" in
    --version) version=${2:?}; shift 2 ;;
    --out) out=${2:?}; shift 2 ;;
    --engine) engine=${2:?}; shift 2 ;;
    --bin) bin=${2:?}; shift 2 ;;
    --compile) compile=1; shift ;;
    *) die "unknown argument: $1" ;;
  esac
done
version=$(package_version "$ROOT" "$version")
mkdir -p "$out"
out=$(cd "$out" && pwd)
[ -x "$engine/$ENGINE_NAME/opencode-browser-engine" ] || die "no engine in '$engine' (--engine)"
[ -f "$HERE/icon-256.png" ] || die "no icon at $HERE/icon-256.png"
command -v mksquashfs > /dev/null || die "no mksquashfs (squashfs-tools)"
command -v patchelf > /dev/null || die "no patchelf"
[ "$(uname -m)" = x86_64 ] || die "only x86_64 has an engine and a runtime here"

if [ -z "$bin" ]; then
  cargo_release "$ROOT"
  bin="$CARGO_TARGET_DIR/release/marionette"
fi
[ -x "$bin" ] || die "no binary at $bin"
speech="$(dirname "$bin")/speech-local"
[ -x "$speech" ] || die "no dictation helper at $speech"
[ -z "$compile" ] || exit 0

mkdir -p "$out"
work=$(mktemp -d "$out/.package.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
app="$work/AppDir"
install -Dm755 "$bin" "$app/usr/bin/marionette"
install -Dm755 "$speech" "$app/usr/bin/speech-local"
strip --strip-unneeded "$app/usr/bin/marionette" "$app/usr/bin/speech-local"
mkdir -p "$app/usr/lib/marionette-rune" "$app/usr/share/marionette-rune"
# The keyboard libraries of X11. A small desktop can miss libxkbcommon-x11, and then no window
# opens (found on a clean ubuntu-24.04 machine). The app loads them by name, so the search path of
# the program names their folder. Everything else that it loads is on each desktop.
for lib in libxkbcommon-x11.so.0 libxkbcommon.so.0 libxcb-xkb.so.1; do
  from=$(ldconfig -p | awk -v l="$lib" '$1 == l && /x86-64/ {print $NF; exit}')
  [ -n "$from" ] || die "no $lib on this machine"
  install -Dm644 "$(realpath "$from")" "$app/usr/lib/marionette-rune/$lib"
  patchelf --set-rpath '$ORIGIN' "$app/usr/lib/marionette-rune/$lib"
done
patchelf --set-rpath '$ORIGIN/../lib/marionette-rune' "$app/usr/bin/marionette"
cp -a "$engine/$ENGINE_NAME" "$app/usr/lib/marionette-rune/"
echo "$version" > "$app/usr/share/marionette-rune/version"
install -Dm644 "$HERE/icon-256.png" "$app/usr/share/icons/hicolor/256x256/apps/$ID.png"
mkdir -p "$app/usr/share/applications"
cat > "$app/usr/share/applications/$ID.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=$APP_NAME
Comment=Any model drives. Puppetmaster does the work.
Exec=marionette
Icon=$ID
StartupWMClass=$ID
Categories=Development;
Terminal=false
X-AppImage-Version=$version
DESKTOP
install -m755 "$HERE/AppRun" "$app/AppRun"
ln -s "usr/share/applications/$ID.desktop" "$app/$ID.desktop"
ln -s "usr/share/icons/hicolor/256x256/apps/$ID.png" "$app/$ID.png"
ln -s "$ID.png" "$app/.DirIcon"

curl -fsSL --retry 3 -o "$work/runtime" "$RUNTIME_URL"
echo "$RUNTIME_SHA  $work/runtime" | sha256sum --check --status || die "the AppImage runtime has another SHA-256"
mksquashfs "$app" "$work/app.squashfs" -root-owned -noappend -comp zstd -Xcompression-level "${ZSTD_LEVEL:-19}" -no-progress -quiet
file="$out/$(package_file "$version" linux-x64)"
cat "$work/runtime" "$work/app.squashfs" > "$file"
chmod 755 "$file"
write_feed "$file" "$version" "$out/feed-linux-x64.json"
