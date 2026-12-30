# Marionette desktop app

The native desktop app of Marionette, written in Rust and drawn on the GPU with
[Rune](https://github.com/anomalyco/rune). The Python backend in `harness/` does the work, and the app
starts it.

It is not released yet. The current Marionette download is the Electron app in [`webapp/`](../webapp/README.md).

```sh
cargo run -p marionette-desktop
```

The app connects to a backend that runs, or it starts one. [AGENTS.md](AGENTS.md) has the setup of a
build, and [docs/design.md](docs/design.md) says how the app is built.
