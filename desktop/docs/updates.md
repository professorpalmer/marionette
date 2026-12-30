# Auto-update

The packaged app updates itself from a feed on macOS, Linux and Windows. The update service is the
crate `features/updater` (`mn-updater`), a port of the macOS parts of the opencode-rune updater
(MIT), with one module for each system. `apps/desktop/src/update.rs` connects it to the update
banner (`features/banners`).

## The packages

| System | Script | Package | Feed file |
| --- | --- | --- | --- |
| macOS | `tools/package/mac.sh` | `Marionette-Rune-<version>-macos-arm64.zip` (Intel: `-macos-x64.zip`) | `feed-macos-arm64.json` (Intel: `feed-macos-x64.json`) |
| Linux | `tools/package/linux.sh` | `Marionette-Rune-<version>-linux-x64.AppImage` | `feed-linux-x64.json` |
| Windows | `tools/package/windows.sh` | `Marionette-Rune-<version>-windows-x64-Setup.exe` | `feed-windows-x64.json` |

`desktop-package.yml` builds them (the names are those of the flavor `rune`). Each package carries the
browser engine of `desktop-parts.yml`, so the app downloads no engine.

What an update does on each system:

- **macOS:** it swaps the app bundle. The signing team must match (see "The trust rules").
- **Linux:** the new AppImage takes the place of the old file with one rename. The running app keeps
  the old file until it quits. The folder of the AppImage must be writable.
- **Windows:** a file of a running program cannot change, so the installer does the work:
  `Setup.exe /S /PID=<app> /RUN /D=<folder>` waits until the app ends, replaces the files and starts
  the new app. The install is for one user, in `%LOCALAPPDATA%\Programs\Marionette Rune` or in the
  folder that the person chose, with no administrator rights.

The updater does not check a signature on Linux and Windows. Its trust rule there is the one of
electron-updater for an unsigned app: the feed comes over https, and the package must have the size
and the SHA-256 of the feed. The staged file is checked again before the install. Linux packages
and Windows packages are not signed.

## The feed

The env var `MARIONETTE_UPDATE_FEED` sets the feed. Without it, the app uses the feed that the
build baked in: the env var `MARIONETTE_UPDATE_FEED_DEFAULT` at compile time (see "The feed host").
With no feed, the updater is off, and `updates.check` replies "not available".

The feed is one JSON object:

```json
{"version": "0.0.2", "url": "Marionette-Rune-0.0.2-macos-arm64.zip", "sha256": "<64 hex digits>", "size": 123456, "notes": "Test release"}
```

- `url` is the package (see the table above). A relative `url` is relative to
  the folder of the feed. A relative `url` with `..` or a start `/` is refused.
- `size` is the size of the package in bytes. `sha256` is its SHA-256.
- `notes` is optional.

The accepted feed URLs:

| Feed | Kind |
| --- | --- |
| `https://...` | real feed |
| `http://127.0.0.1:<port>/...` | test mode (loopback) |
| `file:///...` | test mode (a local file) |

The updater refuses all other URLs: plain `http` to another host, `localhost`, a user part, a bare
path. A real feed cannot point to a test package.

## The trust rules

These are the rules on macOS.

- A bare `cargo` binary (not in an `.app`) never updates.
- A running app that a team signed accepts only an update that the same team signed. The check is
  `codesign --verify --deep --strict -R '=anchor apple generic and certificate leaf[subject.OU] = "<team>"'`,
  then the `TeamIdentifier` of the update must be the team of the running app.
- An ad-hoc signed running app updates only in test mode (a loopback or `file://` feed). Test
  mode accepts a valid ad-hoc signature and writes `updater: test mode: accepting a valid ad-hoc
  signature` to stderr. An ad-hoc app with an `https` feed does not update.
- The update must have the bundle id of the running app and the version of the feed.

## The steps

1. Check: the app reads the feed. A version newer than the running app is an update.
2. Download: the zip goes to `~/Library/Caches/gg.puppetmaster.marionette-rune/Updates/stage-<pid>-<n>/`.
   The download starts after a check that finds an update.
3. Verify, in this order: the size, the SHA-256, the unpack (exactly one `.app`), the bundle id and
   version, `codesign --verify --deep --strict`, the signing team. A failed step removes the stage
   folder and shows the error.
4. Ready: the banner shows the new version. "Restart now" posts `updates.apply`.
5. Install: the app checks the staged app again (bundle id, version, signature, team), swaps the
   bundle in place (the old bundle comes back when the last move fails), starts a helper that
   waits for the app to quit, and quits. The helper opens the new bundle. In test mode it opens
   the bundle in the background (`open -g`).

The states of the service are `Idle`, `Checking`, `Available`, `Downloading`, `Ready`,
`Installing` and `Error` (`features/updater/src/machine.rs`). `update.rs` has the map from the
states to the banner.

## Checks

```sh
cargo test -q -p mn-updater --target-dir $HOME/.cache/marionette-rune/target-test-updater -j 4
```

The tests make small ad-hoc signed app bundles in the temp folder. They cover the state machine,
the feed parse, the URL rules, the trust rules, a wrong SHA-256, a wrong size, a bad signature
(changed after the signature, and no signature), another team, another bundle id or version, an
ad-hoc app outside test mode, the swap on a temp folder, and a full update from a `file://` feed
and from a loopback server.

## The loopback update proof

This proof uses two real bundles and the update banner. Do it on a Mac with the browser engine app
and the Ghostty library of `tools/package/mac.sh`. Use `open -g -n`, so the app does not take the
focus. Quit each app that you open.

1. Build two bundles in two folders:

   ```sh
   tools/package/mac.sh --version 0.0.1 --out dist/v1
   tools/package/mac.sh --version 0.0.2 --out dist/v2
   ```

2. Put the 0.0.2 zip in a feed folder and write the feed:

   ```sh
   mkdir -p dist/feed
   cp dist/v2/Marionette-Rune-0.0.2-macos-*.zip dist/feed/
   zip=$(ls dist/feed/*.zip)
   name=$(basename "$zip")
   size=$(stat -f %z "$zip")
   sha=$(shasum -a 256 "$zip" | cut -d' ' -f1)
   printf '{"version": "0.0.2", "url": "%s", "sha256": "%s", "size": %s, "notes": "Loopback test"}\n' "$name" "$sha" "$size" > dist/feed/feed.json
   ```

3. Serve the feed folder on the loopback address:

   ```sh
   python3 -m http.server 8765 --bind 127.0.0.1 --directory dist/feed &
   ```

4. Start a Marionette backend if it does not run. Then open the 0.0.1 app with the feed. Do not
   set `MARIONETTE_FIXTURES`: with fixtures (a parity run) the updater stays off.

   ```sh
   open -g -n --env MARIONETTE_UPDATE_FEED=http://127.0.0.1:8765/feed.json "dist/v1/Marionette Rune.app"
   ```

5. The banner shows "v0.0.2" with "Restart now". The stderr of the app (Console, or start the
   binary in `Contents/MacOS/` with the env set) shows `updater: on ... (TestAdHoc)` and
   `updater: test mode: accepting a valid ad-hoc signature`.
6. Press "Restart now". The banner shows the install text. The app quits and opens again in the
   background.
7. Check the result:

   ```sh
   /usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "dist/v1/Marionette Rune.app/Contents/Info.plist"   # 0.0.2
   codesign --verify --deep --strict "dist/v1/Marionette Rune.app" && echo ok
   pgrep -fl "dist/v1/Marionette Rune.app/Contents/MacOS/marionette"
   ls ~/Library/Caches/gg.puppetmaster.marionette-rune/Updates   # no stage folder
   ```

   The About page of Settings shows version 0.0.2.
8. Quit the app, stop the server (`kill %1`) and remove `dist/feed`.

A negative check: change one byte of the zip in `dist/feed` and open 0.0.1 again. The banner shows
the update, then a toast with "Update failed: the SHA-256 of the update is ...". The app does not
change.

## The feed host

A `ship` build of `desktop-package.yml` reads its feed from the releases of this repository:
`https://github.com/professorpalmer/marionette/releases/latest/download/feed-<system>.json`. GitHub
redirects it to its asset host over `https`, and the updater follows up to 5 `https` redirects. The
`url` in a feed is the bare file name, so it is in the same release. Each package job writes its feed
file beside the package. A `rune` build has no feed.

## Signing

The macOS app is signed with the Developer ID of the project and notarized by Apple
(`desktop-package.yml`). With a secret missing, the build is ad-hoc signed and updates only in test
mode. Linux and Windows packages have no signature, so Windows names the publisher as unknown.
