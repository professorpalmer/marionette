# Install and update

One command installs the desktop app on macOS (Apple silicon), Windows x64 and Linux x64. It checks the
download first. On an Intel Mac or on ARM Linux and ARM Windows, the same command installs from source.

## Install

macOS / Linux:

```bash
curl -fsSL https://professorpalmer.github.io/marionette/install.sh | bash
```

Windows (PowerShell):

```powershell
irm https://professorpalmer.github.io/marionette/install.ps1 | iex
```

Fallback (raw GitHub URLs):

```bash
curl -fsSL https://raw.githubusercontent.com/professorpalmer/marionette/main/scripts/install.sh | bash
```

```powershell
irm https://raw.githubusercontent.com/professorpalmer/marionette/main/scripts/install.ps1 | iex
```

Or get an installer from [Releases](https://github.com/professorpalmer/marionette/releases/latest):
`arm64.dmg` for Apple silicon, `universal.dmg` for Intel Macs, `.exe` for Windows, `.AppImage` for Linux.

On its first start the app sets up its backend in `~/.marionette/release`. Updates are the `update`
button in the app.

## Install from source

Set `MARIONETTE_FROM_SOURCE=1` before the command. The installer clones the repo, builds a Python venv
with `uv`, builds the Electron window, and puts a `marionette` launcher on your PATH:

```bash
marionette            # the desktop app, or the Electron window with MARIONETTE_FROM_SOURCE=1
marionette dev        # contributor hot reload (Vite HMR)
marionette doctor     # check the environment
marionette update     # git pull and rebuild
```

It needs:

- `git`
- A C/C++ toolchain for the CodeGraph native module: Xcode Command Line
  Tools on macOS, `build-essential` on Linux, Visual Studio Build Tools on
  Windows.
- Node >= 20 (`scripts/doctor.sh` fails on an older major).

## Run from a checkout (contributors)

Desktop app with Vite hot reload:

```bash
cd webapp && npm install && npm run electron:dev
```

Or the one-command dev launcher. It cleans stale processes, then launches:

```bash
bash scripts/dev.sh          # same as: marionette dev
```

The full local setup and the PR workflow are in
[CONTRIBUTING.md](../../CONTRIBUTING.md).

## Research rig (offline, no keys)

```bash
python3 -m venv .venv && .venv/bin/pip install -e /path/to/Puppetmaster pytest
.venv/bin/python -m pytest -q                              # full suite, offline
.venv/bin/python -m pytest -q -m full_auto_safety          # Wave 6 offline safety gate
.venv/bin/python scripts/run_eval.py --drivers stub-oracle # offline oracle ceiling
```

The rig modules are described in [`pmharness/`](../../pmharness/README.md).
