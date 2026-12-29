#!/usr/bin/env bash
# Gets the prebuilt parts of the app from the newest desktop-parts run (a CI job only):
#
#   bash tools/package/ci_parts.sh macos|linux|windows [library]
#
# It writes GHOSTTY_VT_LIB to GITHUB_ENV, and without `library` also ENGINE, the folder that holds
# the browser engine. A run that still works can bring newer parts, so the script waits for it.
set -euo pipefail
system=$1 what=${2:-all}
runs() { gh run list -R "$GITHUB_REPOSITORY" --workflow desktop-parts.yml "$@" --json databaseId -q '.[0].databaseId // empty'; }
for state in in_progress queued; do
  busy=$(runs --status "$state" --limit 1)
  [ -z "$busy" ] || gh run watch "$busy" -R "$GITHUB_REPOSITORY" --interval 60 > /dev/null || true
done
run=$(runs --status success --limit 1)
[ -n "$run" ] || { echo "::error::no successful desktop-parts run"; exit 1; }
echo "parts from run $run"
get() { gh run download "$run" -R "$GITHUB_REPOSITORY" -n "$1" -D "$2"; }

tmp=$RUNNER_TEMP tar=tar
case "$system" in
  macos) target=aarch64-apple-darwin ;;
  linux) target=x86_64-unknown-linux-gnu ;;
  windows) target=x86_64-pc-windows-msvc tmp=$(cygpath -u "$RUNNER_TEMP") tar=/c/Windows/System32/tar.exe ;;
  *) echo "macos, linux or windows, not '$system'" >&2; exit 1 ;;
esac
get "libghostty-vt-$target" "$tmp/ghostty"
lib=$(find "$tmp/ghostty" \( -name libghostty-vt.a -o -name ghostty-vt-static.lib \) | head -1)
[ -n "$lib" ] || { echo "::error::no Ghostty library in run $run"; exit 1; }
[ "$system" != windows ] || lib=$(cygpath -m "$lib")
echo "GHOSTTY_VT_LIB=$lib" >> "$GITHUB_ENV"
[ "$what" = all ] || exit 0

mkdir -p "$tmp/engine"
if [ "$system" = macos ]; then
  get browser-engine-macos-arm64 "$tmp/engine-zip"
  ditto -x -k "$tmp/engine-zip/browser-engine-macos-arm64.zip" "$tmp/engine"
else
  get "browser-engine-$system-x64" "$tmp/engine-zst"
  (cd "$tmp/engine" && "$tar" -xf ../engine-zst/*.tar.zst)
fi
ls "$tmp/engine"
echo "ENGINE=$tmp/engine" >> "$GITHUB_ENV"
