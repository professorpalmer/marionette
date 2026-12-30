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
| Linux | `latest-linux.yml`, `Marionette-X.Y.Z.AppImage` | It replaces the AppImage file and starts it. The new app needs glibc 2.35. On an older system `tools/package/AppRun` gets the last Electron version one time and starts that, with its updater off. |

- The version must be higher than the last Electron version.
- Chats, keys and settings are in `~/.pmharness`. Both apps use that folder, so nothing moves.
- The backend is in `~/.marionette/release` for both apps.
- Layout and drafts of the Electron window do not come over (Chromium keeps them). The same is true
  for the switches "Desktop notification" and "Sound" of Settings > Notifications, and for the engine,
  the language and the send phrase of the Voice group in Settings > General: they start again with
  their default.

The test: `.github/workflows/desktop-switch.yml` installs the public Electron app on a fresh machine,
gives it a feed on that machine, and calls what its update button calls (`tools/switch/check.mjs`).
No user gets this app before a public release has these files.

## A public release

`.github/workflows/release.yml` makes the packages of the release pull request: this app with the
flavor `ship`, and the Electron app for Intel Macs. `tools/switch/assemble.sh` checks them and writes
the update files, and the one-line installers run against them. The tag publishes the same files
(`docs/develop/releasing.md`).

The notes of the first public release with this app must have this sentence: "This update resets your
notification, sound and voice settings. Set them again in Settings." The workflow does not add it.
