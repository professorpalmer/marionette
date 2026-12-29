# The switch from the Electron app

This app takes the place of the Electron Marionette through the normal update button. The program is
the same as in "Marionette Rune". Only the package differs: `MARIONETTE_FLAVOR=ship`
(`tools/package/flavor.sh`) gives it the name "Marionette", the id `com.marionette.app` and the file
names that the Electron updater knows.

`tools/package/electron_feed.py` writes the update files of the Electron app.

| System | File | How the old app installs it |
| --- | --- | --- |
| Mac, Apple chip | `latest-mac.yml`, `Marionette-X.Y.Z-arm64-mac.zip` | Squirrel.Mac replaces the app. It must have the same id and the same Apple team. It then opens the app through `Squirrel.framework/Resources/ShipIt` of the new app (`mac_relaunch.c`). |
| Mac, Intel | `latest-mac.yml`, `Marionette-X.Y.Z-universal-mac.zip` | There is no Intel build of this app. The file is a last Electron build. |
| Windows | `latest.yml`, `Marionette-X.Y.Z-Setup.exe` | It starts the installer with `--updated --force-run`. The installer removes the old app, keeps its data, and starts the new one. |
| Linux | `latest-linux.yml`, `Marionette-X.Y.Z.AppImage` | It replaces the AppImage file and starts it. |

- The version must be higher than the last Electron version.
- Chats, keys and settings are in `~/.pmharness`. Both apps use that folder, so nothing moves.
- The backend is in `~/.marionette/release` for both apps.
- Layout and drafts of the Electron window do not come over (Chromium keeps them).

The test: `.github/workflows/desktop-switch.yml` installs the public Electron app on a fresh machine,
gives it a feed on that machine, and calls what its update button calls (`tools/switch/check.mjs`).
No user gets this app before a public release has these files.

## A public release

1. Bump Marionette to the version. Its release pull request builds the Electron app (Intel Macs).
2. Run `desktop-package` with that version and the flavor `ship`. That app finds its next version in
   the releases (`feed-*.json`).
3. `bash tools/switch/assemble.sh VERSION DIR INTEL_ZIP` checks the files and writes the update files.
4. The owner says yes. Then the files go into the release, and the download links of the website change.
