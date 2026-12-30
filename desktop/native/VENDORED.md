# Native helpers

Copies of the helpers of the Electron app (`webapp/electron/native`), byte for byte. While both apps
exist, change the two files together.

`apps/desktop/src/native.rs` compiles the macOS ones (`include_str!`): at the first use in a
development run, and as universal builds for the bundle (`marionette --build-native-helpers <folder>`,
called by `tools/package/mac.sh`).

- `speech-macos.swift`: dictation (`apps/desktop/src/speech.rs`).
- `computer-macos.swift`: computer control (`apps/desktop/src/computer.rs`).
- `computer-windows.ps1`: computer control on Windows. The app writes it to
  `~/.marionette-rune/native/` and runs it with PowerShell.
