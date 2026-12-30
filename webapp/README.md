# Marionette webapp (the old app)

The Electron app: main and preload (`electron/`) plus the React renderer (`src/`). Since v0.9.781 the
desktop app is the Rust app in [`desktop/`](../desktop/README.md), and this tree gets no new work. It
still builds the package for Intel Macs, and it is the app of a source install on ARM Linux and ARM Windows.

**Run (dev):** from repo root, `marionette dev` or `cd webapp && npm run electron:dev`.

**Build:** `npm run build` (renderer only) or `npm run dist` (packaged shell).

See the repo [README](../README.md) and [Architecture](../docs/design/architecture.md) for
the full system map.
