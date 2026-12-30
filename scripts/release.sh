#!/bin/bash
# Bump the version, tag it, and push to main. The tag starts
# .github/workflows/release.yml, which makes the GitHub release with its files.
#
# Usage:  scripts/release.sh 0.7.0
set -euo pipefail

VERSION="${1:-}"
if [ -z "$VERSION" ]; then
  echo "usage: scripts/release.sh X.Y.Z" >&2
  exit 1
fi
VERSION="${VERSION#v}"
TAG="v${VERSION}"

REPO_ROOT="$( cd "$( dirname "${BASH_SOURCE[0]}" )/.." && pwd )"
cd "$REPO_ROOT"

echo "== preflight =="
if [ -n "$(git status --porcelain | grep -v 'results/' || true)" ]; then
  echo "ERROR: working tree is dirty. Commit or stash first." >&2
  git status --short | grep -v 'results/' >&2
  exit 1
fi
BRANCH="$(git rev-parse --abbrev-ref HEAD)"
if [ "$BRANCH" != "main" ]; then
  echo "ERROR: not on main (on $BRANCH)." >&2
  exit 1
fi
# releases push as professorpalmer (gh drifts to cary_jepp)
gh auth switch --user professorpalmer >/dev/null 2>&1 || true

echo "== set version $VERSION =="
# Marionette has THREE version stamps that MUST stay in lockstep (guarded by
# tests/test_version_consistency.py): webapp/package.json, pyproject.toml, and
# harness/__init__.py __version__. Bump all three here so a release can never
# ship with version drift (which previously red-CI'd the docs commit).
python3 - "$VERSION" <<'PY'
import re, sys
v = sys.argv[1]

p = "webapp/package.json"
s = open(p).read()
s = re.sub(r'"version":\s*"[^"]*"', f'"version": "{v}"', s, count=1)
open(p, "w").write(s)
print("package.json ->", v)

p = "pyproject.toml"
s = open(p).read()
s = re.sub(r'(?m)^version\s*=\s*"[^"]*"', f'version = "{v}"', s, count=1)
open(p, "w").write(s)
print("pyproject.toml ->", v)

p = "harness/__init__.py"
s = open(p).read()
s = re.sub(r'(?m)^__version__\s*=\s*"[^"]*"', f'__version__ = "{v}"', s, count=1)
open(p, "w").write(s)
print("harness.__version__ ->", v)
PY

echo "== commit + tag + push =="
git -c user.name=professorpalmer -c user.email=professorpalmer@users.noreply.github.com \
  add webapp/package.json pyproject.toml harness/__init__.py
git -c user.name=professorpalmer -c user.email=professorpalmer@users.noreply.github.com \
  commit -q -m "release: ${TAG}" || echo "(nothing to commit)"

echo "== require green tests for this tree =="
python3 "$REPO_ROOT/scripts/ci_release_gate.py" require-green

git tag -f "$TAG"
git push origin main
git push -f origin "$TAG"

echo
echo "DONE. ${TAG} tagged + pushed. The release workflow publishes it with its files."
echo "Own notes, after that: gh release edit ${TAG} --notes \"...\""
echo "Checkouts on an older commit get ${VERSION} on their next 'Update & Relaunch' (git pull + rebuild)."
