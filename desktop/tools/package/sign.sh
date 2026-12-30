#!/usr/bin/env bash
# Signs "Marionette Rune.app" from the inside out. The app gets the hardened runtime.
#
#   tools/package/sign.sh <App.app> [identity]
#
# With no identity, or "-", the signature is ad-hoc. Gatekeeper refuses an ad-hoc app: that is
# expected for a local build. A Developer ID identity gets a secure timestamp. SIGN_KEYCHAIN names
# the keychain of that identity (CI only). This script never reads a keychain item itself.
#
# Order: the CEF libraries, the CEF framework, each engine helper app, the engine app (with the
# entitlements that CEF needs, tools/package/entitlements.plist), the native helpers in
# Contents/MacOS (speech-macos, speech-local, computer-macos), then the app (with
# tools/package/app.entitlements.plist). Then `codesign --verify --deep --strict`, and the
# output of `spctl -a` for the record.
#
# The engine code gets the hardened runtime and its entitlements only with an identity, as
# opencode-rune does (apps/browser-engine/scripts/package-release.sh for Developer ID,
# install-local.sh for an ad-hoc build: no runtime, no entitlements). The app itself always gets
# the hardened runtime. The engine does not run from inside the app (CEF stops with SIGTRAP there):
# the app runs a copy of it (apps/desktop/src/bundle.rs, install_engine).
#
# Ported from .github/release/opencode-rune-sign-engine-macos.sh and opencode-rune-sign-macos.sh
# of opencode-rune (https://github.com/anomalyco/opencode-rune), under this license:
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
app=${1:?Usage: sign.sh <App.app> [identity]}
identity=${2:--}
engine_entitlements="$HERE/entitlements.plist"
app_entitlements="$HERE/app.entitlements.plist"
engine="$app/Contents/Frameworks/OpenCode Browser Engine.app"
cef="$engine/Contents/Frameworks/Chromium Embedded Framework.framework"

die() {
  echo "sign.sh: $*" >&2
  exit 1
}

[ -d "$app" ] || die "no app at $app"
[ -d "$engine" ] || die "no engine app at $engine"
[ -d "$cef" ] || die "no CEF framework at $cef"
plutil -lint "$engine_entitlements" "$app_entitlements" > /dev/null

if [ "$identity" = "-" ]; then
  stamp=(--timestamp=none)
  echo "sign.sh: ad-hoc signature"
else
  stamp=(--timestamp)
  echo "sign.sh: signature of '$identity'"
fi
keychain=()
if [ -n "${SIGN_KEYCHAIN:-}" ]; then
  keychain=(--keychain "$SIGN_KEYCHAIN")
fi

sign() {
  codesign --force "${stamp[@]}" --options runtime ${keychain[@]+"${keychain[@]}"} --sign "$identity" "$@"
}

# The engine code: hardened runtime and entitlements with an identity, a plain ad-hoc signature
# without one.
sign_engine() {
  if [ "$identity" = "-" ]; then
    local args=()
    while [ $# -gt 1 ]; do
      case "$1" in
        --entitlements) shift 2 ;;
        *) args+=("$1"); shift ;;
      esac
    done
    codesign --force --timestamp=none --sign - ${args[@]+"${args[@]}"} "$1"
  else
    sign "$@"
  fi
}

# The CEF framework: its libraries, then the framework. They get no entitlements: those belong
# to the executables that load them.
for lib in "$cef"/Libraries/*.dylib; do
  [ -f "$lib" ] || continue
  sign_engine "$lib"
done
sign_engine "$cef"

# The engine helpers (GPU, Renderer, Plugin, Alerts), then the engine app.
helpers=0
for helper in "$engine"/Contents/Frameworks/*.app; do
  [ -d "$helper" ] || continue
  sign_engine --entitlements "$engine_entitlements" "$helper"
  helpers=$((helpers + 1))
done
[ "$helpers" -gt 0 ] || die "the engine app has no helper apps"
sign_engine --entitlements "$engine_entitlements" "$engine"

# The native helpers (tools/package/mac.sh): the hardened runtime and no entitlements. Each gets a
# fixed identifier, so a permission that the owner gives a helper (Accessibility for
# computer-macos) names one program.
for name in speech-macos speech-local computer-macos; do
  helper="$app/Contents/MacOS/$name"
  [ -x "$helper" ] || die "no native helper at $helper"
  sign --identifier "gg.puppetmaster.marionette-rune.$name" "$helper"
done

# The helper that opens the app after an update from the Electron app (mac_relaunch.c).
squirrel="$app/Contents/Frameworks/Squirrel.framework"
if [ -d "$squirrel" ]; then
  sign --identifier com.marionette.app.relaunch.ShipIt "$squirrel/Versions/A/Resources/ShipIt"
  sign "$squirrel"
fi

# The app last: this seals Contents/MacOS/marionette and the nested code.
sign --entitlements "$app_entitlements" "$app"

codesign --verify --deep --strict --verbose=2 "$app"
echo "sign.sh: spctl -a (an ad-hoc app is refused, as expected):"
spctl -a -vv -t exec "$app" 2>&1 | sed 's/^/  /' || true
