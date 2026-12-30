#!/bin/bash
# Puts the files of a public Marionette release together, on this machine only (docs/switch.md):
#
#   bash tools/switch/assemble.sh VERSION DIR INTEL_ZIP
#
# DIR holds the packages of rune-mac and rune-package-pc (flavor ship, same VERSION).
# INTEL_ZIP is the universal zip of the Electron app with the same VERSION: Intel Macs get it.
# It writes latest-mac.yml, latest.yml and latest-linux.yml (the Electron updater reads them), and
# checks the feeds of this app. It uploads nothing.
set -euo pipefail
version=$1 dir=$2 intel=$3
here=$(cd "$(dirname "$0")" && pwd)
MARIONETTE_FLAVOR=ship
# shellcheck source=../package/flavor.sh
. "$here/../package/flavor.sh"
die() { echo "assemble.sh: $*" >&2; exit 1; }
mac="$dir/$(package_file "$version" macos-arm64)"
windows="$dir/$(package_file "$version" windows-x64)"
linux="$dir/$(package_file "$version" linux-x64)"
for file in "$mac" "$windows" "$linux" "$intel" "$dir/Marionette-$version-arm64.dmg"; do [ -s "$file" ] || die "no $file"; done

work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
rule='identifier "com.marionette.app" and anchor apple generic and certificate leaf[subject.OU] = ZDSDN9VC8M'
for zip in "$mac" "$intel"; do
  ditto -x -k "$zip" "$work/app"
  app="$work/app/Marionette.app"
  # Squirrel.Mac of the installed app takes only an app that meets this rule.
  codesign --verify --deep --strict -R="$rule" "$app" || die "$zip: the installed app refuses this signature"
  xcrun stapler validate -q "$app" || die "$zip: no Apple ticket"
  [ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$app/Contents/Info.plist")" = "$version" ] || die "$zip: another version"
  rm -rf "$work/app"
done
for system in macos-arm64 linux-x64 windows-x64; do
  python3 - "$dir" "$system" "$version" <<'PY' || die "feed-$system.json does not match its package"
import hashlib, json, sys
from pathlib import Path
folder, system, version = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
feed = json.loads((folder / f"feed-{system}.json").read_text())
sys.exit(not (feed["version"] == version and hashlib.sha256((folder / feed["url"]).read_bytes()).hexdigest() == feed["sha256"]))
PY
done
[ "$dir/$(basename "$intel")" -ef "$intel" ] || cp "$intel" "$dir/"
python3 "$here/../package/electron_feed.py" --version "$version" --out "$dir" --mac "$mac" --intel "$intel" --windows "$windows" --linux "$linux"
ls -l "$dir"
