#!/usr/bin/env bash
# Marionette one-line installer (macOS Intel + Apple Silicon, Linux).
#
#   curl -fsSL https://professorpalmer.github.io/marionette/install.sh | bash
#   curl -fsSL https://raw.githubusercontent.com/professorpalmer/marionette/main/scripts/install.sh | bash
#
# On macOS 13 or later and on Linux x64 it installs the desktop app of the newest release.
#
# On other computers, or with MARIONETTE_FROM_SOURCE=1, it installs from source: it
# clones the repo, builds a per-machine Python venv with `uv` (which brings its own
# pinned Python), installs node deps, builds the renderer, and drops a `marionette`
# launcher on your PATH.
#
# Updates after this are in-app: the status-bar "Update" pill.
# Re-running this script is safe: it fast-forwards an existing checkout and
# refreshes the venv + renderer build in place.
set -euo pipefail

# A piped run has no script file, and a versions.env of the current folder is not ours.
if [ -f "${BASH_SOURCE[0]:-}" ]; then
  VERSIONS_FILE="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )/versions.env"
  if [ -f "$VERSIONS_FILE" ]; then
    # shellcheck disable=SC1090
    . "$VERSIONS_FILE"
  fi
fi

REPO_URL="${MARIONETTE_REPO_URL:-https://github.com/professorpalmer/marionette.git}"
MARIONETTE_HOME="${MARIONETTE_HOME:-$HOME/.marionette}"
DEST="${MARIONETTE_DEST:-$MARIONETTE_HOME/marionette}"
BRANCH="${MARIONETTE_BRANCH:-main}"
BIN_DIR="${MARIONETTE_BIN_DIR:-$HOME/.local/bin}"
NODE_MIN_MAJOR="${MARIONETTE_NODE_MIN_MAJOR:-20}"
PINNED_NODE="${MARIONETTE_NODE_VERSION:-}"

say()  { printf '\n== %s ==\n' "$1"; }
warn() { printf 'WARN: %s\n' "$1" >&2; }
die()  { printf 'ERROR: %s\n' "$1" >&2; exit 1; }

# At each end, also after Ctrl-C: the old app goes back when no new one took its place, then the
# work folders go.
work="" tmpdir=""
clean_up() {
  if [ -n "$work" ] && [ -e "$work/old.app" ] && [ ! -e "$APP" ] && ! mv "$work/old.app" "$APP"; then
    warn "your old app is in $work"
    work=""
  fi
  rm -rf "$work" "$tmpdir"
}
trap clean_up EXIT
step() { printf '  -> %s\n' "$1"; }

verify_sha256() {
  local file="$1" expected="$2"
  [ -n "$expected" ] || return 0
  local actual=""
  if command -v sha256sum >/dev/null 2>&1; then
    actual="$(sha256sum "$file" | awk '{print $1}')"
  elif command -v shasum >/dev/null 2>&1; then
    actual="$(shasum -a 256 "$file" | awk '{print $1}')"
  else
    warn "no sha256sum/shasum; skipping checksum for $(basename "$file")"
    return 0
  fi
  if [ "$actual" != "$expected" ]; then
    die "checksum mismatch for $(basename "$file") (expected $expected, got $actual)"
  fi
  step "checksum verified ($(basename "$file"))"
}

# --- 0. platform -------------------------------------------------------------
OS="$(uname -s)"
ARCH="$(uname -m)"
case "$OS" in
  Darwin|Linux) : ;;
  *) die "unsupported OS '$OS'. Marionette installs on macOS and Linux via this script; use install.ps1 on Windows." ;;
esac
# --- the desktop app ----------------------------------------------------------
# Puts the newest desktop app on this computer and sets APP to its path. The app installs its own
# backend and updates itself. A wrong checksum or signature stops all. The other failures:
#   1  no app for this computer (an old macOS, Linux on ARM, an old Linux) or no release: install from source
#   2  the download or the install failed
#   3  the old app is open
RELEASES="${MARIONETTE_RELEASES:-https://github.com/professorpalmer/marionette/releases/latest/download}"
install_app() {
  local system dir="${MARIONETTE_APPS_DIR:-}" glibc feed file sha
  [ "${MARIONETTE_FROM_SOURCE:-}" != 1 ] || return 1
  if [ "$(uname -s)" = Darwin ]; then
    [ "$(sw_vers -productVersion | cut -d. -f1)" -ge 13 ] || return 1
    # A shell under Rosetta says x86_64, and this value is still 1.
    if [ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = 1 ]; then system=macos-arm64; else system=macos-x64; fi
    if [ -z "$dir" ]; then
      dir=/Applications
      [ -w "$dir" ] || dir="$HOME/Applications"
    fi
    APP="$dir/Marionette.app"
    # Only this app has the browser engine. The Electron app has the same name and place.
    [ ! -d "$APP/Contents/Frameworks/OpenCode Browser Engine.app" ] || return 0
    if pgrep -f "^$APP/Contents/MacOS/" >/dev/null; then warn "quit the old Marionette, then run this again"; return 3; fi
  elif [ "$(uname -s)/$(uname -m)" = Linux/x86_64 ]; then
    # The app is built on glibc 2.35 (.github/workflows/desktop-package.yml).
    glibc="$(getconf GNU_LIBC_VERSION 2>/dev/null | awk '{print $2}')"
    [ "$(printf '2.35\n%s\n' "$glibc" | sort -V | head -n 1)" = 2.35 ] || return 1
    system=linux-x64 dir="${dir:-$HOME/Applications}"
    APP="$dir/Marionette.AppImage"
    [ ! -x "$APP" ] || return 0
  else
    return 1
  fi
  if ! feed="$(curl -fsSL --retry 2 -w '\n%{http_code}' "$RELEASES/feed-$system.json")"; then
    [ "$(printf '%s' "$feed" | tail -n 1)" = 404 ] && return 1 || return 2
  fi
  file="$(printf '%s' "$feed" | sed -n 's/.*"url": *"\([A-Za-z0-9._-]*\)".*/\1/p')"
  sha="$(printf '%s' "$feed" | sed -n 's/.*"sha256": *"\([0-9a-f]\{64\}\)".*/\1/p')"
  [ -n "$file" ] && [ -n "$sha" ] || return 2
  mkdir -p "$dir" && work="$(mktemp -d "$dir/.marionette.XXXXXX")" || return 2
  say "Downloading $file"
  curl -fL --retry 3 --progress-bar -o "$work/$file" "$RELEASES/$file" || return 2
  verify_sha256 "$work/$file" "$sha"
  if [ "$system" = linux-x64 ]; then
    chmod +x "$work/$file" && mv "$work/$file" "$APP" || return 2
  else
    ditto -x -k "$work/$file" "$work/new" || return 2
    codesign --verify --deep --strict -R='identifier "com.marionette.app" and anchor apple generic and certificate leaf[subject.OU] = ZDSDN9VC8M' \
      "$work/new/Marionette.app" || die "the downloaded app does not have the signature of Marionette"
    [ ! -e "$APP" ] || mv "$APP" "$work/old.app" || return 2
    mv "$work/new/Marionette.app" "$APP" || return 2 # clean_up puts the old app back
  fi
  rm -rf "$work"
  step "installed $APP"
}

# On Linux it waits for the end of the app. Only an app that ends at once with an error did not start.
start_app() {
  local t=$SECONDS
  if [ -d "$APP" ]; then open "$APP"; else "$APP" || [ $((SECONDS - t)) -ge 10 ]; fi
}

# scripts/start.sh asks for the app alone.
if [ "${1:-}" = --app ]; then install_app && start_app; exit; fi
rc=0
install_app || rc=$?
[ "$rc" != 2 ] || die "the desktop app was not installed. Run this again."
[ "$rc" != 3 ] || exit 1
if [ "$rc" = 0 ]; then
  if [ -d "$DEST/.git" ] && grep -q '^MARIONETTE_DEST=' "$BIN_DIR/marionette" 2>/dev/null; then
    # The launcher of the checkout stays. A start.sh from before the desktop app does not open it.
    if ! grep -q -e --app "$DEST/scripts/start.sh"; then
      { git -C "$DEST" fetch --no-tags origin "$BRANCH" && git -C "$DEST" merge --ff-only FETCH_HEAD; } \
        || warn "could not update $DEST: 'marionette' still opens the old window"
    fi
  else
    mkdir -p "$BIN_DIR"
    if [ -d "$APP" ]; then run="open"; else run="exec"; fi
    printf '#!/usr/bin/env bash\n# Marionette launcher (installed by scripts/install.sh).\n%s "%s"\n' "$run" "$APP" > "$BIN_DIR/marionette"
    chmod +x "$BIN_DIR/marionette"
  fi
  printf '\nMarionette is installed: %s\nStart it there, or with: marionette\nOn its first start it sets up its backend. Then add an API key in Settings.\n' "$APP"
  exit 0
fi
say "Installing Marionette for $OS/$ARCH"

# --- 1. git (hard requirement) ----------------------------------------------
command -v git >/dev/null 2>&1 || die "'git' is required but not on PATH. Install git and re-run."

# --- 2. uv (brings its own pinned Python) -----------------------------------
# Verified download, NOT `curl https://astral.sh/uv/install.sh | sh`: that script
# is served from a mutable URL and is therefore unpinnable by construction. We
# fetch the immutable versioned release asset for MARIONETTE_UV_VERSION and
# check it against the SHA256 BEFORE anything runs.
#
# Piped one-liners (`curl | bash`) never see scripts/versions.env because
# BASH_SOURCE is /dev/fd/N. These fallbacks MUST stay identical to versions.env
# (enforced by test_version_consistency). Sourced env values still win.
_UV_VERSION_DEFAULT="0.12.16"
_UV_SHA_DARWIN_ARM64="b6e03fae61704b1aa622f12b792a69483e837b83068e44f4fd34f8a07a8f74a3"
_UV_SHA_DARWIN_X64="a42bcc9ce97eb8b364d7f162233a9c6b8c0ee25388e551d362809795127e0c31"
_UV_SHA_LINUX_ARM64="36d913ee9c647481d64f1a0a0485f85ff2feaee605c341fc22e73398f9212c26"
_UV_SHA_LINUX_X64="8e5c6e5523dffc2dcf615bd995554c84c9feb4e577808a3fb8698a639d3f8d9c"
_UV_SHA_WIN_X64="f730454bf09019754e5e5abd71a8aa18683cb739cba0d9c720bac2e7c901160f"
_UV_SHA_WIN_ARM64="9977129f89c4036edfcb200d2484755571e51fa74517f02e478c1d7bcc353b2e"
install_uv_verified() {
  local target sha version archive
  case "$OS/$ARCH" in
    Darwin/arm64)   target="aarch64-apple-darwin";      sha="${MARIONETTE_UV_SHA256_DARWIN_ARM64:-$_UV_SHA_DARWIN_ARM64}" ;;
    Darwin/x86_64)  target="x86_64-apple-darwin";       sha="${MARIONETTE_UV_SHA256_DARWIN_X64:-$_UV_SHA_DARWIN_X64}" ;;
    Linux/aarch64)  target="aarch64-unknown-linux-gnu"; sha="${MARIONETTE_UV_SHA256_LINUX_ARM64:-$_UV_SHA_LINUX_ARM64}" ;;
    Linux/x86_64)   target="x86_64-unknown-linux-gnu";  sha="${MARIONETTE_UV_SHA256_LINUX_X64:-$_UV_SHA_LINUX_X64}" ;;
    *)
      if [ "${MARIONETTE_UV_ALLOW_UNVERIFIED:-}" = "1" ]; then
        warn "no pinned uv build for $OS/$ARCH with MARIONETTE_UV_ALLOW_UNVERIFIED=1 -- using the UNVERIFIED astral.sh installer"
        curl -LsSf https://astral.sh/uv/install.sh | sh
        return 0
      fi
      die "no pinned uv build for $OS/$ARCH. Install uv yourself (https://docs.astral.sh/uv/) and re-run, or set MARIONETTE_UV_ALLOW_UNVERIFIED=1 to accept an unverified installer."
      ;;
  esac
  version="${MARIONETTE_UV_VERSION:-$_UV_VERSION_DEFAULT}"
  [ -n "$version" ] || die "MARIONETTE_UV_VERSION missing"
  if [ -z "$sha" ]; then
    if [ "${MARIONETTE_UV_ALLOW_UNVERIFIED:-}" = "1" ]; then
      warn "no SHA256 pinned for $target with MARIONETTE_UV_ALLOW_UNVERIFIED=1 -- skipping verification"
    else
      die "no SHA256 pinned for $target in scripts/versions.env; refusing to install an unverified uv. Set MARIONETTE_UV_ALLOW_UNVERIFIED=1 to override."
    fi
  fi
  tmpdir="$(mktemp -d "${TMPDIR:-/tmp}/marionette-uv.XXXXXX")"
  archive="$tmpdir/uv.tar.gz"
  step "downloading uv $version ($target)"
  curl -fsSL -o "$archive" \
    "https://github.com/astral-sh/uv/releases/download/$version/uv-$target.tar.gz" \
    || die "uv download failed"
  verify_sha256 "$archive" "$sha"
  tar -xzf "$archive" -C "$tmpdir" || die "uv archive extraction failed"
  mkdir -p "$BIN_DIR"
  install -m 0755 "$tmpdir/uv-$target/uv" "$BIN_DIR/uv" || die "could not install uv into $BIN_DIR"
  install -m 0755 "$tmpdir/uv-$target/uvx" "$BIN_DIR/uvx" 2>/dev/null || warn "uvx not installed (uv is)"
  rm -rf "$tmpdir"
}

if ! command -v uv >/dev/null 2>&1; then
  say "Installing uv (Python toolchain manager)"
  install_uv_verified
  export PATH="$BIN_DIR:$HOME/.local/bin:${PATH:-}"
  hash -r 2>/dev/null || true
  command -v uv >/dev/null 2>&1 || die "uv installed but not on PATH. Add $BIN_DIR to PATH and re-run."
else
  step "uv already on PATH ($(uv --version 2>/dev/null || echo present))"
fi

# --- 3. Node (enforce, don't just detect) -----------------------------------
ensure_node() {
  if command -v node >/dev/null 2>&1; then
    local major
    major="$(node -v | sed 's/^v//' | cut -d. -f1)"
    if [ "${major:-0}" -ge "$NODE_MIN_MAJOR" ]; then
      step "node $(node -v) meets minimum (>= v${NODE_MIN_MAJOR})"
      return 0
    fi
    warn "node $(node -v) is older than the required v${NODE_MIN_MAJOR}."
  fi
  # Try nvm against the repo's .nvmrc / pinned version if it is available.
  if [ -s "${NVM_DIR:-$HOME/.nvm}/nvm.sh" ]; then
    # shellcheck disable=SC1091
    . "${NVM_DIR:-$HOME/.nvm}/nvm.sh" || true # it fails when the version of .nvmrc is not installed
    local target="${PINNED_NODE:-}"
    if [ -z "$target" ] && [ -f "$DEST/.nvmrc" ]; then
      target="$(tr -d '[:space:]' < "$DEST/.nvmrc")"
    fi
    if [ -n "$target" ]; then
      say "Installing Node v${target} via nvm"
      nvm install "$target" >/dev/null 2>&1 || true
      nvm use "$target" >/dev/null 2>&1 || true
    elif [ -f "$DEST/.nvmrc" ]; then
      say "Installing the pinned Node via nvm ($(cat "$DEST/.nvmrc"))"
      nvm install >/dev/null 2>&1 || true
      nvm use >/dev/null 2>&1 || true
    fi
  fi
  if command -v node >/dev/null 2>&1; then
    local major
    major="$(node -v | sed 's/^v//' | cut -d. -f1)"
    if [ "${major:-0}" -ge "$NODE_MIN_MAJOR" ]; then
      step "node $(node -v) ready"
      return 0
    fi
  fi
  die "Node >= v${NODE_MIN_MAJOR} is required. Install it (https://nodejs.org or nvm) and re-run."
}

# --- 4. clone or update ------------------------------------------------------
mkdir -p "$MARIONETTE_HOME"
if [ -d "$DEST/.git" ]; then
  say "Existing checkout at $DEST -- fetching $BRANCH"
  git -C "$DEST" fetch --no-tags origin "$BRANCH"
  git -C "$DEST" checkout "$BRANCH"
  git -C "$DEST" merge --ff-only "origin/$BRANCH" || warn "local changes present; skipped fast-forward"
else
  say "Cloning $REPO_URL -> $DEST"
  git clone --branch "$BRANCH" "$REPO_URL" "$DEST"
fi
cd "$DEST"

# Node needs the checkout present first (for .nvmrc), so enforce it here.
ensure_node

# --- 5. Python backend (uv) --------------------------------------------------
say "Provisioning Python via uv (reads .python-version)"
uv python install
if [ -d .venv ]; then
  step "reusing existing .venv"
else
  uv venv .venv
fi
say "Installing Marionette (editable) + Puppetmaster into .venv"
# The pinned runtime spec, mirrored on every operational surface so a version
# bump must touch them all together. The default path below does not need this
# string: uv.lock carries the same pin WITH SHA256 hashes and `uv sync --frozen`
# refuses to run if the lock drifts from pyproject. The literal stays declared
# here so the pin remains visible and greppable (and is what an override-free
# pip fallback would install).
PUPPETMASTER_SPEC="${MARIONETTE_PUPPETMASTER_SPEC:-puppetmaster-ai==1.62.0}"
if [ -n "${MARIONETTE_PUPPETMASTER_SPEC:-}" ]; then
  # Developer escape hatch: an arbitrary spec cannot be hash-verified, so say so.
  warn "MARIONETTE_PUPPETMASTER_SPEC override in use -- installing WITHOUT lock hash verification"
  uv pip install --python .venv -e .
  uv pip install --python .venv "$PUPPETMASTER_SPEC"
else
  # Hash-verified install: uv.lock pins a SHA256 for every artifact (including
  # puppetmaster-ai==1.62.0), so the whole dependency graph is checked against
  # recorded hashes instead of trusting the transport. --frozen never rewrites
  # the lock; --inexact leaves any packages a contributor already has installed.
  uv sync --frozen --inexact
fi

# --- 6. renderer -------------------------------------------------------------
say "Installing node deps + building the renderer"
( cd webapp && npm ci && npm run build )

# --- 7. launcher shim --------------------------------------------------------
say "Installing the 'marionette' launcher into $BIN_DIR"
mkdir -p "$BIN_DIR"
cat > "$BIN_DIR/marionette" <<EOF
#!/usr/bin/env bash
# Marionette launcher (installed by scripts/install.sh).
set -euo pipefail
MARIONETTE_DEST="$DEST"
case "\${1:-}" in
  doctor)  exec bash "\$MARIONETTE_DEST/scripts/doctor.sh" ;;
  dev)     exec bash "\$MARIONETTE_DEST/scripts/dev.sh" ;;
  update)
    # Self-update runs the checked-out tree's own build, so the update source is
    # pinned to origin/main and never a user-settable ref. NOTE: this is
    # transport-trusted (TLS + GitHub), not signature-verified -- the repo's
    # release tags are lightweight, so there is no signing key to verify against.
    # Real supply-chain assurance here needs signed release tags (follow-up).
    git -C "\$MARIONETTE_DEST" fetch --no-tags origin main
    if ! git -C "\$MARIONETTE_DEST" merge-base --is-ancestor HEAD FETCH_HEAD; then
      echo "ERROR: local checkout is not an ancestor of origin/main; refusing to update." >&2
      exit 1
    fi
    echo "Incoming commits:"
    git -C "\$MARIONETTE_DEST" log --oneline -n 20 "HEAD..FETCH_HEAD"
    git -C "\$MARIONETTE_DEST" merge --ff-only FETCH_HEAD
    ( cd "\$MARIONETTE_DEST/webapp" && npm run build )
    ;;
  ""|desktop) exec bash "\$MARIONETTE_DEST/scripts/start.sh" ;;
  *) echo "usage: marionette [desktop|dev|doctor|update]" >&2; exit 2 ;;
esac
EOF
chmod +x "$BIN_DIR/marionette"

# --- 8. final gate: doctor ---------------------------------------------------
say "Verifying the install"
if ! bash "$DEST/scripts/doctor.sh"; then
  warn "doctor reported problems above -- Marionette may not run correctly until they are fixed."
fi

cat <<EOF

Marionette is installed at: $DEST

Launch it:
  marionette            # daily use (built renderer, in-app updates)
  marionette dev        # contributor hot-reload (Vite HMR)
  marionette doctor     # re-check the environment
  marionette update     # git pull + rebuild

If 'marionette' is not found, add this to your shell profile:
  export PATH="$BIN_DIR:\$PATH"

Open Marionette, then Settings: paste any Full stack API key (OpenRouter,
Anthropic, OpenAI, Gemini, …) or sign in with Codex / OpenCode Go. That one
credential runs the chat pilot and agentic workers. Cursor / Claude / Codex
CLI installs are optional — not required.
EOF
