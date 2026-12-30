#!/usr/bin/env bash
# Gets the prebuilt parts of the app from the newest desktop-parts run with the OpenCode pin and the
# engine patch of this checkout (a CI job only):
#
#   bash tools/package/ci_parts.sh macos|macos-x64|linux|windows [library]
#
# `macos` is the Apple chip, `macos-x64` an Intel Mac.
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
workflow=.github/workflows/desktop-parts.yml
pin() { tr -d '\r' | sed -n 's/^ *OPENCODE_REV: *//p'; }
patch=desktop/tools/parts/engine-popup.patch
want="$(pin < "$(dirname "$0")/../../../$workflow") $(git -C "$(dirname "$0")" rev-parse "HEAD:$patch")"
run=
while read -r id sha; do
  have=$(gh api "repos/$GITHUB_REPOSITORY/contents/$workflow?ref=$sha" -H 'Accept: application/vnd.github.raw' < /dev/null | pin) || continue
  have="$have $(gh api "repos/$GITHUB_REPOSITORY/contents/$patch?ref=$sha" -q .sha < /dev/null 2> /dev/null)" || continue
  if [ "$have" = "$want" ]; then run=$id; break; fi
done < <(gh run list -R "$GITHUB_REPOSITORY" --workflow desktop-parts.yml --status success --limit 20 --json databaseId,headSha -q '.[] | "\(.databaseId) \(.headSha)"' | tr -d '\r')
[ -n "$run" ] || { echo "::error::no successful desktop-parts run for OpenCode $want"; exit 1; }
echo "parts from run $run"
get() { gh run download "$run" -R "$GITHUB_REPOSITORY" -n "$1" -D "$2"; }

tmp=$RUNNER_TEMP tar=tar
case "$system" in
  macos) target=aarch64-apple-darwin engine=browser-engine-macos-arm64 ;;
  macos-x64) target=x86_64-apple-darwin engine=browser-engine-macos-x64 ;;
  linux) target=x86_64-unknown-linux-gnu ;;
  windows) target=x86_64-pc-windows-msvc tmp=$(cygpath -u "$RUNNER_TEMP") tar=/c/Windows/System32/tar.exe ;;
  *) echo "macos, macos-x64, linux or windows, not '$system'" >&2; exit 1 ;;
esac
get "libghostty-vt-$target" "$tmp/ghostty"
lib=$(find "$tmp/ghostty" \( -name libghostty-vt.a -o -name ghostty-vt-static.lib \) | head -1)
[ -n "$lib" ] || { echo "::error::no Ghostty library in run $run"; exit 1; }
[ "$system" != windows ] || lib=$(cygpath -m "$lib")
echo "GHOSTTY_VT_LIB=$lib" >> "$GITHUB_ENV"
[ "$what" = all ] || exit 0

mkdir -p "$tmp/engine"
if [ -n "${engine:-}" ]; then
  get "$engine" "$tmp/engine-zip"
  ditto -x -k "$tmp/engine-zip/$engine.zip" "$tmp/engine"
else
  get "browser-engine-$system-x64" "$tmp/engine-zst"
  (cd "$tmp/engine" && "$tar" -xf ../engine-zst/*.tar.zst)
fi
ls "$tmp/engine"
echo "ENGINE=$tmp/engine" >> "$GITHUB_ENV"
