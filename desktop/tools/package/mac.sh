#!/usr/bin/env bash
# Builds "Marionette Rune.app" for macOS.
#
#   tools/package/mac.sh [--version X.Y.Z] [--out DIR] [--identity ID] [--engine APP] [--bin EXE] [--arch ARCH]
#
# 1. A release build of `marionette-desktop` in its own target folder
#    (~/.cache/marionette-rune/target-release). `--bin EXE` uses a binary that is built already.
#    ARCH is arm64 or x64 (default: this Mac). An Apple chip builds both; it runs the x64 program with Rosetta.
# 2. The bundle in DIR (default dist/): Contents/MacOS/marionette, the native helpers
#    Contents/MacOS/speech-macos, speech-local and computer-macos, Info.plist, the icon, and the browser engine
#    app in Contents/Frameworks.
# 3. The signature (tools/package/sign.sh). With no `--identity`, the signature is ad-hoc (`-`).
# 4. A zip of the app beside it, Marionette-Rune-<version>-macos-<arch>.zip, and its SHA-256.
#
# MARIONETTE_FLAVOR=ship makes "Marionette.app" (flavor.sh).
#
# Parts of this script are ported from apps/desktop/scripts/build-app.sh of opencode-rune
# (https://github.com/anomalyco/opencode-rune), under this license:
#
#   MIT License
#
#   Copyright (c) 2026 Anomaly
#
#   Permission is hereby granted, free of charge, to any person obtaining a copy of this software
#   and associated documentation files (the "Software"), to deal in the Software without
#   restriction, including without limitation the rights to use, copy, modify, merge, publish,
#   distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the
#   Software is furnished to do so, subject to the following conditions:
#
#   The above copyright notice and this permission notice shall be included in all copies or
#   substantial portions of the Software.
#
#   THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING
#   BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
#   NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
#   DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
#   OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
CACHE=${MARIONETTE_RUNE_CACHE:-$HOME/.cache/marionette-rune}

# shellcheck source=flavor.sh
. "$HERE/flavor.sh"
EXE_NAME="marionette"
ENGINE_NAME="OpenCode Browser Engine.app"
MIN_MACOS="13.0"
# The text of the Electron app (webapp/electron-builder.yml, mac.extendInfo).
MIC_TEXT="Marionette uses the microphone only while you dictate a message. Speech becomes text on this Mac."

die() {
  echo "mac.sh: $*" >&2
  exit 1
}

version=""
out="$ROOT/dist"
identity="-"
engine="${OPENCODE_BROWSER_ENGINE_APP:-$CACHE/browser-engine-ci/$ENGINE_NAME}"
bin=""
arch=$(uname -m)
while [ $# -gt 0 ]; do
  case "$1" in
    --version) version=${2:?--version needs a value}; shift 2 ;;
    --out) out=${2:?--out needs a folder}; shift 2 ;;
    --identity) identity=${2:?--identity needs a value}; shift 2 ;;
    --engine) engine=${2:?--engine needs an app}; shift 2 ;;
    --arch) arch=${2:?--arch needs a value}; shift 2 ;;
    --bin) bin=${2:?--bin needs a file}; [[ "$bin" == */* ]] || bin="./$bin"; shift 2 ;;
    -h | --help) sed -n '2,15p' "$0"; exit 0 ;;
    *) die "unknown argument: $1" ;;
  esac
done

if [ -z "$version" ]; then
  version=$(sed -n 's/^version = "\(.*\)"$/\1/p' "$ROOT/apps/desktop/Cargo.toml" | head -1)
fi
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "the version must be X.Y.Z, not '$version'"
[ -x "$engine/Contents/MacOS/opencode-browser-engine" ] || die "no browser engine app at $engine (set OPENCODE_BROWSER_ENGINE_APP or --engine)"
[ -f "$HERE/icon.icns" ] || die "no icon at $HERE/icon.icns"
case "$arch" in
  arm64) clang_arch=arm64 target=aarch64-apple-darwin ;;
  x64 | x86_64) arch=x64 clang_arch=x86_64 target=x86_64-apple-darwin ;;
  *) die "--arch is arm64 or x64, not '$arch'" ;;
esac
# An app with a part for the other chip has a good signature and does not work.
for_arch() { lipo "$1" -verify_arch "$clang_arch" || die "$1 is not built for $arch"; }
while IFS= read -r -d '' part; do
  ! lipo -archs "$part" > /dev/null 2>&1 || for_arch "$part"
done < <(find "$engine" -type f \( -perm +111 -o -name '*.dylib' \) -print0)

if [ -z "$bin" ]; then
  # The prebuilt Ghostty library: with it, cargo does not run Zig.
  export GHOSTTY_VT_LIB="${GHOSTTY_VT_LIB:-$CACHE/ghostty-vt-ci/mac/ghostty-83fb95624b04-$target-releasefast/libghostty-vt.a}"
  [ -f "$GHOSTTY_VT_LIB" ] || die "no Ghostty library at $GHOSTTY_VT_LIB (set GHOSTTY_VT_LIB)"
  export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$CACHE/target-release}"
  # The build folder stays in the target folder. A shared build folder of another checkout
  # can hold crates with the same hash (AGENTS.md, "Builds on this Mac").
  export CARGO_BUILD_BUILD_DIR="$CARGO_TARGET_DIR"
  # browser-pane takes the engine download source and its trust rule when it is built. Empty
  # values give no download source: the app never asks a public feed for an engine.
  export OPENCODE_BROWSER_ENGINE_SOURCE=""
  export OPENCODE_BROWSER_ENGINE_TRUST=""
  export OPENCODE_BROWSER_CEF_TRUST=""
  # browser-pane reads OPENCODE_BROWSER_ENGINE_APP only with debug assertions on. The app sets
  # that variable to the engine in its bundle (apps/desktop/src/bundle.rs), so browser-pane gets
  # debug assertions. Since opencode-rune 01d9612c, browser-pane reads the variable through
  # `net_trust::sidecar::debug_env_os`, and that function checks the debug assertions of
  # net-trust. Without them the release app starts no engine (found 2026-12-16). The other crates
  # keep the release profile (thin LTO, no fat LTO).
  # Rune reads its headless flags (`--snap`, `--script`, `--at`, `--size`, `--scale`) in a release
  # build only with its feature `tooling`. Without it, a release app opens a window for each
  # `--snap` run and never ends (probed 2026-12-12). The check and the update proof of the
  # bundle need those flags.
  echo "mac.sh: cargo build --release (target $CARGO_TARGET_DIR, $arch)"
  # A build for this Mac uses no --target: then cargo compiles the shared crates one time.
  cross=() release="$CARGO_TARGET_DIR/release"
  [ "$clang_arch" = "$(uname -m)" ] || cross=(--target "$target") release="$CARGO_TARGET_DIR/$target/release"
  (cd "$ROOT" && cargo build --release --locked -p marionette-desktop --bin "$EXE_NAME" ${cross[@]+"${cross[@]}"} \
    -j "${PACKAGE_JOBS:-4}" --features rune/tooling \
    --config 'profile.release.package.browser-pane.debug-assertions=true' \
    --config 'profile.release.package.net-trust.debug-assertions=true')
  # The dictation helper is beside the app. Its C++ part takes the oldest macOS from this variable.
  (cd "$ROOT" && MACOSX_DEPLOYMENT_TARGET="$MIN_MACOS" cargo build --release --locked -p marionette-speech ${cross[@]+"${cross[@]}"} -j "${PACKAGE_JOBS:-4}")
  bin="$release/$EXE_NAME"
fi
[ -x "$bin" ] || die "no binary at $bin"
for_arch "$bin"
speech="$(dirname "$bin")/speech-local"
[ -x "$speech" ] || die "no dictation helper at $speech"
for_arch "$speech"

app="$out/$APP_NAME.app"
echo "mac.sh: bundle $app ($version, $arch)"
mkdir -p "$out"
rm -rf "$app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources" "$app/Contents/Frameworks"
cp "$bin" "$app/Contents/MacOS/$EXE_NAME"
cp "$speech" "$app/Contents/MacOS/speech-local"
chmod 755 "$app/Contents/MacOS/$EXE_NAME" "$app/Contents/MacOS/speech-local"
cp "$HERE/icon.icns" "$app/Contents/Resources/icon.icns"
# The engine app keeps its own layout. Extended attributes and resource forks make codesign fail.
/usr/bin/ditto --norsrc --noextattr "$engine" "$app/Contents/Frameworks/$ENGINE_NAME"
# The native helpers (native/*.swift): universal builds of speech-macos and computer-macos beside
# the executable (apps/desktop/src/native.rs). They are plain executables, so they run from the
# bundle. The speech helper needs the macOS 26 SDK: the build tries each Xcode in turn.
"$bin" --build-native-helpers "$app/Contents/MacOS" > /dev/null || die "the native helpers did not build"

if [ "$APP_NAME" = "Marionette" ]; then
  # The updater of the Electron app opens this app through a helper at this path (mac_relaunch.c).
  # codesign takes a folder with this name only as a whole framework, so it gets a library too.
  squirrel="$app/Contents/Frameworks/Squirrel.framework"
  mkdir -p "$squirrel/Versions/A/Resources"
  cc -Os -arch "$clang_arch" -mmacosx-version-min="$MIN_MACOS" -o "$squirrel/Versions/A/Resources/ShipIt" "$HERE/mac_relaunch.c"
  echo 'int marionette_relaunch;' | cc -Os -arch "$clang_arch" -mmacosx-version-min="$MIN_MACOS" -dynamiclib \
    -install_name @rpath/Squirrel.framework/Squirrel -o "$squirrel/Versions/A/Squirrel" -x c -
  plutil -create xml1 "$squirrel/Versions/A/Resources/Info.plist"
  for pair in CFBundleExecutable=Squirrel CFBundleIdentifier=com.marionette.app.relaunch CFBundleName=Squirrel \
    CFBundlePackageType=FMWK CFBundleInfoDictionaryVersion=6.0 "CFBundleShortVersionString=$version" "CFBundleVersion=$version"; do
    plutil -insert "${pair%%=*}" -string "${pair#*=}" "$squirrel/Versions/A/Resources/Info.plist"
  done
  ln -s A "$squirrel/Versions/Current"
  ln -s Versions/Current/Squirrel "$squirrel/Squirrel"
  ln -s Versions/Current/Resources "$squirrel/Resources"
fi

cat > "$app/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>$APP_NAME</string>
  <key>CFBundleDisplayName</key><string>$APP_NAME</string>
  <key>CFBundleIdentifier</key><string>$BUNDLE_ID</string>
  <key>CFBundleExecutable</key><string>$EXE_NAME</string>
  <key>CFBundleIconFile</key><string>icon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
  <key>CFBundleShortVersionString</key><string>$version</string>
  <key>CFBundleVersion</key><string>$version</string>
  <key>LSMinimumSystemVersion</key><string>$MIN_MACOS</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.developer-tools</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSSupportsAutomaticGraphicsSwitching</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>$MIC_TEXT</string>
</dict>
</plist>
PLIST
plutil -lint "$app/Contents/Info.plist" > /dev/null
xattr -cr "$app"

bash "$HERE/sign.sh" "$app" "$identity"

zip="$out/$(package_file "$version" "macos-$arch")"
rm -f "$zip" "$zip.sha256"
/usr/bin/ditto -c -k --sequesterRsrc --keepParent "$app" "$zip"
(cd "$out" && shasum -a 256 "$(basename "$zip")" > "$(basename "$zip").sha256")
echo "mac.sh: $app"
echo "mac.sh: $zip ($(stat -f %z "$zip") bytes, sha256 $(cut -d' ' -f1 "$zip.sha256"))"
