#!/bin/bash
# Puts the files of a public Marionette release together, on this machine only (docs/switch.md):
#
#   bash tools/switch/assemble.sh VERSION DIR
#
# DIR holds the packages of desktop-package.yml (flavor ship, same VERSION).
# It writes latest-mac.yml, latest.yml and latest-linux.yml (the Electron updater reads them), and
# checks the feeds of this app. It uploads nothing.
set -euo pipefail
version=$1 dir=$2
here=$(cd "$(dirname "$0")" && pwd)
MARIONETTE_FLAVOR=ship
# shellcheck source=../package/flavor.sh
. "$here/../package/flavor.sh"
die() { echo "assemble.sh: $*" >&2; exit 1; }
mac="$dir/$(package_file "$version" macos-arm64)"
intel="$dir/$(package_file "$version" macos-x64)"
windows="$dir/$(package_file "$version" windows-x64)"
linux="$dir/$(package_file "$version" linux-x64)"
for file in "$mac" "$windows" "$linux" "$intel" "$dir/Marionette-$version-arm64.dmg" "$dir/Marionette-$version-x64.dmg"; do [ -f "$file" ] && [ -s "$file" ] || die "no $file"; done

work=$(mktemp -d); image=
# Another program (Spotlight, a virus check) can still read the image, so the eject is forced. It is
# read-only and each chip has its own folder: an image that stays open changes no result.
eject() { [ -z "$image" ] || hdiutil detach -quiet -force "$image" || true; image=; }
trap 'eject; rm -rf "$work"' EXIT
rule='identifier "com.marionette.app" and anchor apple generic and certificate leaf[subject.OU] = ZDSDN9VC8M'
# check_app PACKAGE ARCH: the app of PACKAGE, in $work/app
check_app() {
  local app="$work/app/Marionette.app"
  # Squirrel.Mac of the installed app takes only an app that meets this rule.
  codesign --verify --deep --strict -R="$rule" "$app" || die "$1: the installed app refuses this signature"
  xcrun stapler validate -q "$app" || die "$1: no Apple ticket"
  [ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$app/Contents/Info.plist")" = "$version" ] || die "$1: another version"
  lipo "$app/Contents/MacOS/marionette" -verify_arch "$2" || die "$1: not for $2"
  rm -rf "$work/app"
}
for arch in arm64 x86_64; do
  zip=$mac dmg="$dir/Marionette-$version-arm64.dmg"
  [ "$arch" = arm64 ] || zip=$intel dmg="$dir/Marionette-$version-x64.dmg"
  ditto -x -k "$zip" "$work/app"
  check_app "$zip" "$arch"
  # The disk image is the file that a new user opens.
  image="$work/$arch"
  hdiutil attach -quiet -readonly -nobrowse -mountpoint "$image" "$dmg" || die "$dmg does not open"
  ditto "$image/Marionette.app" "$work/app/Marionette.app" || die "$dmg: no app"
  eject
  check_app "$dmg" "$arch"
done
for system in macos-arm64 macos-x64 linux-x64 windows-x64; do
  python3 - "$dir" "$system" "$version" "$(package_file "$version" "$system")" <<'PY' || die "feed-$system.json does not match its package"
import hashlib, json, sys
from pathlib import Path
folder, system, version, package = Path(sys.argv[1]), *sys.argv[2:]
feed = json.loads((folder / f"feed-{system}.json").read_text())
sys.exit(not (feed["version"] == version and feed["url"] == package and hashlib.sha256((folder / package).read_bytes()).hexdigest() == feed["sha256"]))
PY
done
python3 "$here/../package/electron_feed.py" --version "$version" --out "$dir" --mac "$mac" --intel "$intel" --windows "$windows" --linux "$linux"
ls -l "$dir"
