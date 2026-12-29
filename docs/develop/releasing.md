# Releasing Marionette

Marionette is the desktop app in `desktop/`. On its first start it installs the backend of its own
commit (a source checkout and a Python venv). The app does not contain Python.

| Computer | What it gets |
|---|---|
| Mac with Apple silicon (macOS 13 or later), Windows x64, Linux x64 | The desktop app |
| Intel Mac | The last Electron build, from `webapp/` |
| Linux or Windows on ARM | The Electron app from source (`scripts/install.sh`, `scripts/install.ps1`) |

## How an update reaches everyone

- **The desktop app** reads `feed-*.json` of the newest release ([updates](../../desktop/docs/updates.md)).
- **An installed Electron app** reads `latest*.yml` of the newest release. Its update button then
  installs the desktop app in the same place ([the switch](../../desktop/docs/switch.md)).
- **A source install** (`marionette` in a terminal) follows `main` with its update button. At its next
  start, `scripts/start.sh` or `scripts/start.ps1` installs the desktop app of the newest release and
  opens it. `MARIONETTE_FROM_SOURCE=1` keeps the Electron window.

## Cutting a version tag

Tags/versions label what checkouts and installers report via `app.getVersion()`.
Green CI Before Tag still holds: the `tests` workflow (Ubuntu 3.9 xdist,
Windows 3.9 and 3.11 four-way shards, macOS 3.11, frontend-build, and the native
Windows computer-control fixture) must be green for
**this git tree**. The tag may point at the dev-into-main merge commit. It
does not need a second `tests` run on that SHA when `merge^{tree}` equals the
already-green dev tree.

One commit, one run: `tests.yml` runs when a commit is pushed to `dev`. The
release PR shows the checks of that same commit and starts no second run.

`.github/workflows/release.yml` does **not** re-run pytest. On a dev-into-main
PR it starts the installer builds. Open that PR only when the audit is done
and the version bump is on `dev`: each later push builds the installers again. On a `v*` tag it
checks that a successful `tests` run exists for this tree (or this commit), and a
successful `desktop` run for this `desktop/` folder. It then reuses those PR installers when the tree matches, and publishes only after
that check. Dev-PR mac builds must Developer ID-sign
(`CSC_FOR_PULL_REQUEST` for the Intel build); an unsigned zip fails ShipIt on existing installs
and must not be adopted. Users wait `max(tests, builds)`, not tests + builds
+ a second pytest gate.

When a release needs its own notes, make its draft before you push the tag:
`gh release create vX.Y.Z --draft --title vX.Y.Z --notes-file FILE`. The workflow keeps those notes.
With no draft it makes a list of the changes.

To test the whole release build with no release, start it on `dev`:
`gh workflow run release.yml --ref dev`. It publishes only on a tag.

If a conflict resolution changes the tree, wait for `tests` on the new tree.
That is the only exception.

When changing job or matrix names, inspect the repository's active rulesets
as well as classic branch protection. Required Windows checks are named
`pytest-windows (<python-version>, <shard>)`. Update required check names to
match the new matrix before merging; keep the other rules and bypass policy
unchanged. A 404 from the classic protection endpoint does not mean the branch
has no ruleset protection.

`tests.yml` calls `skip-if-green` first. When the commit is already in `main`
and its tree has a successful `tests` run (the push to `dev`), the pytest and
frontend jobs are skipped so Latest is not a second flake lottery on the same
bytes. A changed tree fails closed and runs the matrix.

```bash
# Preferred ship path (version bump already on dev, dev contains main):
# 1. Open dev -> main. Wait for the tests of its head commit and the installers.
# 2. Merge. Confirm merge^{tree} == dev^{tree}.
# 3. Tag immediately:
git tag vX.Y.Z
git push origin vX.Y.Z

# Or the source-run helper (refuses to tag a red/unknown tree):
bash scripts/release.sh X.Y.Z
```

`scripts/release.sh` bumps `webapp/package.json`, commits `release: vX.Y.Z` if
needed, requires a green `tests` workflow for the resulting tree, then tags
and pushes. A version bump on `main` that was not in the dev PR changes the
tree; wait for `tests` on that commit.

### Faster Windows (optional)

`tests.yml` reads `vars.CI_WINDOWS_RUNNER` and falls back to `windows-latest`.
Do not hardcode a third-party runner label: if the app is not installed on
this repo, Windows jobs queue forever.

Blacksmith (`blacksmith-4vcpu-windows-2025`) is organization-only. These
repos stay on the `professorpalmer` user account, so that label will not
provision runners. Leave `CI_WINDOWS_RUNNER` unset and keep GitHub-hosted
`windows-latest`. Hosted alternatives that accept personal accounts
(for example Namespace `nscloud-windows-2022-amd64-4x8`) can use the same
variable later without a YAML change.

## Diverged / self-edited checkouts

Because Marionette can edit its own source, a checkout may be dirty or ahead of
`origin/main`. Fast-forward-only update refuses to rewrite local work; the update
UI surfaces the diverged-tree options (stash + apply, update onto a branch, or
reset) instead of failing silently. See `update-bridge.cjs` for the handling.
