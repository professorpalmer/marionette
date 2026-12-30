# The release build of the app and the dictation helper (`speech-local`, beside it) for linux.sh and
# windows.sh (sourced).
# The rules are those of mac.sh, which explains them: no engine download source, debug assertions
# in browser-pane and net-trust (they read OPENCODE_BROWSER_ENGINE_APP only with them), and Rune's
# `tooling` feature for the checks of the package.
cargo_release() {
  local root=$1
  [ -f "${GHOSTTY_VT_LIB:-}" ] || { echo "set GHOSTTY_VT_LIB to the Ghostty library" >&2; return 1; }
  export OPENCODE_BROWSER_ENGINE_SOURCE="" OPENCODE_BROWSER_ENGINE_TRUST="" OPENCODE_BROWSER_CEF_TRUST=""
  export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$root/target}"
  (cd "$root" && cargo build --release --locked -p marionette-desktop --bin marionette \
    ${PACKAGE_JOBS:+-j "$PACKAGE_JOBS"} --features rune/tooling \
    --config 'profile.release.package.browser-pane.debug-assertions=true' \
    --config 'profile.release.package.net-trust.debug-assertions=true' &&
    cargo build --release --locked -p marionette-speech ${PACKAGE_JOBS:+-j "$PACKAGE_JOBS"})
}

# X.Y.Z from --version, else the version of the crate.
package_version() {
  local root=$1 version=$2
  [ -n "$version" ] || version=$(sed -n 's/^version = "\(.*\)"$/\1/p' "$root/apps/desktop/Cargo.toml" | head -1)
  [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "the version must be X.Y.Z, not '$version'" >&2; return 1; }
  echo "$version"
}

# The feed of one package (docs/updates.md): write_feed FILE VERSION OUT.
write_feed() {
  local file=$1 version=$2 out=$3 sha size
  sha=$(sha256sum "$file" | cut -d' ' -f1)
  size=$(wc -c < "$file" | tr -d ' ')
  printf '{"version": "%s", "url": "%s", "sha256": "%s", "size": %s, "notes": "Marionette %s"}\n' \
    "$version" "$(basename "$file")" "$sha" "$size" "$version" > "$out"
  echo "$(basename "$file"): $size bytes, sha256 $sha"
}
