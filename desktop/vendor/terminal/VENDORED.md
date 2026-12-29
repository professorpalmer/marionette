# terminal (vendored)

Source: `packages/desktop/crates/terminal` of https://github.com/anomalyco/opencode at rev
`b3f7f1684bdbf8eb208a9ca1099277e8aaa7855e` (the rev that the app pins). OpenCode moved its Rune
client there from `anomalyco/opencode-rune` (archived) on 2026-12-13. The copy has `src`, `build_support`, `build.rs`
and `build_support.rs`. `Cargo.toml` is written again: the workspace keys of upstream are spelled
out.

The root `Cargo.toml` replaces the git crate with this copy through
`[patch."https://github.com/anomalyco/opencode"]`, so
`opencode-feature-terminal-surface` and `mn-terminal` use it too.

## Marionette change

Marionette runs its terminal in stream mode (`TerminalSession::spawn_stream`). The PTY is in the
Marionette backend, and `features/terminal` sends the input to it over HTTP. Upstream uses stream
mode only for stories, so in upstream the stream worker drops the bytes that the terminal
encodes. Upstream removed the hooks in opencode-rune #3226. This copy has them again, as at rev
`11c2b78b`:

- `StreamHandle::take_written`: keys, mouse, paste, and the replies of the terminal to the
  queries of the program (`take_pty_writes` after output).
- `StreamHandle::take_resizes`: the grid sizes (columns, rows) that the terminal fitted.

The change is in `src/pty.rs` (`StreamHandle`, `spawn_stream`) and `src/pty_worker.rs`
(`run_stream_worker`). The two queues use the crate's own `Lock` (upstream dropped `parking_lot`).
Each changed place has a comment that starts with "Marionette".

These changes correct faults of upstream:

- `src/pty_worker.rs`: a resize also sends the size report that the program asked for (mode 2048).
- `src/input.rs` (`encode_mouse`): a mouse report that is not UTF-8 is dropped.
- `src/render_extract.rs` (`snapshot`): output empties the row cache. A row below the view had its old text.
- `build.rs`: relative folders in the environment become full paths. A changed library or source
  tree of an override starts the build script again.

## Update

1. Copy `packages/desktop/crates/terminal` of the new rev over this folder. Keep `Cargo.toml` and this file.
2. Apply the change again. `git log -p -- vendor/terminal/src` shows it.
3. Update the revs in `Cargo.toml` and in this file.
