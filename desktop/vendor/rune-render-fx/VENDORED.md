# rune-render-fx (vendored)

Source: `crates/rune-render-fx` of https://github.com/anomalyco/rune at rev
`ec7aade8c856af229a291162ddd38b85c564b8e7` (the rev that the app pins). `src` is the copy of
upstream with its tests. In `Cargo.toml` the workspace keys are spelled out.

The root `Cargo.toml` replaces the git crate with this copy through
`[patch."https://github.com/anomalyco/rune"]`.

## The change

`src/layers/scan/reuse.rs` has the fix of upstream commit `c6028c44` (issue 13902), and
`reuse_tests.rs` and `slab.rs` have its test. Run `cargo test --lib` in this folder. Without the
fix, the first and the last row of a table in a chat can go blank after the chat moved, and come back later.

## Remove this copy

Delete this folder and the `[patch]` line when the app pins a Rune rev with that commit.
