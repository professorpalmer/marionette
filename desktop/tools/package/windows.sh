#!/usr/bin/env bash
# Builds the Windows installer. Run it in Git Bash on Windows x64 with NSIS 3 installed.
#
#   tools/package/windows.sh --engine DIR [--version X.Y.Z] [--out DIR] [--bin EXE | --compile]
#
# 1. A release build (cargo_release.sh) with the icon and the version resource.
# 2. The stage folder: marionette.exe, speech-local.exe, version.txt, the C runtime DLLs, and the browser engine
#    (`--engine`, the folder that holds "OpenCode Browser Engine").
# 3. The installer (installer.nsi).
# 4. The feed of the package, feed-windows-x64.json.
#
# FAST=1 packs with zlib: a large file in one minute, for a test.
# --compile stops after step 1.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
# shellcheck source=cargo_release.sh
. "$HERE/cargo_release.sh"
# shellcheck source=flavor.sh
. "$HERE/flavor.sh"

ENGINE_NAME="OpenCode Browser Engine"
die() { echo "windows.sh: $*" >&2; exit 1; }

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
[ -f "$engine/$ENGINE_NAME/opencode-browser-engine.exe" ] || die "no engine in '$engine' (--engine)"
pf86=$(cygpath -u "$(printenv 'ProgramFiles(x86)')")
makensis="$pf86/NSIS/makensis.exe"
[ -f "$HERE/icon.ico" ] || die "no icon at $HERE/icon.ico"
[ -f "$makensis" ] || die "no NSIS at $makensis"

if [ -z "$bin" ]; then
  # The icon resource. The app crate has no resource compiler, so the linker gets the object.
  rc=$(ls -d "$pf86"/Windows\ Kits/10/bin/10.*/x64/rc.exe | sort -V | tail -1)
  mkdir -p "$ROOT/target"
  res="$ROOT/target/marionette.res"
  printf '1 ICON "%s"\n' "$(cygpath -m "$HERE/icon.ico")" > "$ROOT/target/marionette.rc"
  MSYS_NO_PATHCONV=1 "$rc" /nologo /fo "$(cygpath -w "$res")" "$(cygpath -w "$ROOT/target/marionette.rc")"
  MARIONETTE_WINDOWS_RES=$(cygpath -m "$res")
  export MARIONETTE_WINDOWS_RES
  cargo_release "$ROOT"
  bin="$CARGO_TARGET_DIR/release/marionette.exe"
fi
[ -f "$bin" ] || die "no binary at $bin"
speech="$(dirname "$bin")/speech-local.exe"
[ -f "$speech" ] || die "no dictation helper at $speech"
[ -z "$compile" ] || exit 0

mkdir -p "$out"
stage="$out/stage"
rm -rf "$stage"
mkdir -p "$stage"
cp "$bin" "$stage/marionette.exe"
cp "$speech" "$stage/speech-local.exe"
printf '%s\r\n' "$version" > "$stage/version.txt"
cp "$HERE/icon.ico" "$stage/"
cp -r "$engine/$ENGINE_NAME" "$stage/"
# The C runtime beside the program, so a new Windows needs no separate install.
vs=$("$pf86/Microsoft Visual Studio/Installer/vswhere.exe" -latest -products '*' -property installationPath | tr -d '\r')
crt=$(ls -d "$(cygpath -u "$vs")"/VC/Redist/MSVC/*/x64/Microsoft.VC*.CRT | sort -V | tail -1)
[ -d "$crt" ] || die "no C runtime folder in $vs"
for dll in vcruntime140.dll vcruntime140_1.dll msvcp140.dll; do cp "$crt/$dll" "$stage/"; done

file="$out/$(package_file "$version" windows-x64)"
ship=""
[ "${MARIONETTE_FLAVOR:-rune}" = ship ] && ship=1
MSYS_NO_PATHCONV=1 "$makensis" /V2 ${FAST:+/DFAST} ${ship:+/DSHIP} "/DVERSION=$version" "/DSTAGE=$(cygpath -w "$stage")" \
  "/DOUTFILE=$(cygpath -w "$file")" "$(cygpath -w "$HERE/installer.nsi")"
write_feed "$file" "$version" "$out/feed-windows-x64.json"
