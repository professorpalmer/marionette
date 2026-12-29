# Marionette desktop app: rules for agents

This folder is the native desktop app of Marionette, in Rust. It draws with
[Rune](https://github.com/anomalyco/rune) and reuses parts of
[OpenCode](https://github.com/anomalyco/opencode/tree/dev/packages/desktop) (`session-view`, `opencode-kit`).
It replaces the Electron app in `webapp/`. The rules of the root [AGENTS.md](../AGENTS.md) also apply.

## The backend

- The Python backend (`harness/`) is the source of truth. The app talks to it over HTTP routes and SSE streams.
- The app installs the backend of its own commit (`apps/desktop/build.rs`, `src/setup.rs`), so a change can
  touch both sides in one commit.
- Read the route handler before you write a feature.

## Layout

| Path | What it is |
| --- | --- |
| `crates/marionette-client` | Blocking HTTP and SSE client (`Backend::get`, `post`, `stream`). |
| `crates/marionette-wire` | Pure translation from backend rows and SSE frames to the OpenCode transcript model. No I/O. |
| `crates/marionette-ui` | Shared base: `tokens` (colors, sizes, fonts copied from the React app), `theme` (paints the OpenCode parts), `shell` (`Shell`, `ShellHost`, `Action`). |
| `crates/command-title` | What a tool row says. A command shows the note that the model wrote with it (`description` of `run_command`), or the start of the command. |
| `crates/marionette-web` | The one Chromium (CEF) engine of the app (`Web`, `WebHost`). The Browser card and the editor previews draw pages through it. |
| `crates/session-view-next` | The OpenCode timeline, vendored, to reshape into the Marionette timeline. |
| `features/<area>` | One crate for each UI area: `rail`, `header`, `statusbar`, `panelbar`, `composer`, `board`, `editor`, and the board panels `state`, `jobs`, `economics`, `history`, `worktrees`, `review`, `files`, `git`, `terminal`, `processes`, `browser`. |
| `apps/desktop` | The host: app state, backend worker thread, one slot for each area. |
| `native`, `vendor` | The macOS and Windows helpers, and the vendored terminal crate. |
| `tools/package` | The installers and their checks. |
| `tools/switch` | The update from the Electron app to this app. |
| `docs` | [How the app is built](docs/design.md), [auto-update](docs/updates.md), [the switch](docs/switch.md). |

## Feature crates

- A feature crate owns its files only: `features/<area>/**`. Do not edit another area, `apps/desktop`, or `crates/marionette-ui`.
- A view is generic over `marionette_ui::ShellHost`. It reads `s.shell()` (sessions, active session, cached GET responses in `shell.get`, local UI state in `shell.local`) and asks for changes with `s.act(Action::...)` in an `on_press` handler.
- Backend data comes from `GET` paths that the crate lists in `pub const WANTS`. The app fetches them for the active session and puts the JSON in `shell.get`. Read the route handler in `harness/` to find the path and fields.
- Take colors, sizes, radii and fonts from `marionette_ui::tokens`. If a token is missing, define a `const` in your crate.
- The feature crate does not depend on `apps/desktop` or on another feature crate.

## Board panels

- A panel crate exports `TAB`, `WANTS`, `POLL_MS`, `IDLE_POLL_MS` and `view`. The app draws `view` in the card of `TAB`.
- While the card is open, the app fetches each `WANTS` path when the card opens, after each `Action::Post` that works, and every `POLL_MS` while a session runs a turn, else every `IDLE_POLL_MS` (0: no timer). When a turn starts, a panel with a slower idle poll fetches at once.
- A path that depends on a click (a diff by id) goes through `Action::Refresh(path)`. The reply lands in `shell.get` under that path.
- A panel whose path depends on a selection (a scope, a period) puts the paths in `shell.local[wants_key(TAB)]` (a JSON array) with `Action::Local`. The app fetches them with `WANTS`, and at once when they change. Do not list every possible path in `WANTS`.
- A panel that needs a live stream (the terminal PTY) asks for it with `Action::Stream { tab, key, path }` and takes the frames, in order, with `Shell::take_frames(key)` in its `sync`. The app ends the stream when the card of `tab` closes. `Action::PostOnly` posts in order with no stored reply and no fetch after it.
- To open a job in the Jobs card, set `shell::OPEN_JOB` to the job id with `Action::Local` and open the `swarm` card. The Jobs panel reads that key.
- The app draws text with `FontSmoothing::Off`, as React's `-webkit-font-smoothing: antialiased`. Use the React weights and tracking as they are. Do not make the text lighter with the `wght` axis.
- A failed `GET` is in `shell.get_error(path)` until a later one succeeds. The reply of `Action::Post` is in `shell.posted(path)` (`Ok` JSON or the error text), and `shell.is_posting(path)` is true while it is in flight. `Action::ForgetPost(path)` clears the reply.
- `MARIONETTE_FIXTURES` names a JSON file with canned replies (`marionette_client::fixture`): `"GET /api/x"`, `"POST /api/x"` or a bare path to a reply. `{"__status": 409, ...}` is an HTTP error, `{"__pending": true}` never answers, and `{"__sse": [frame, ...]}` is a stream.
- Fixture paths and names are neutral (`/Users/dev/work`). They never hold a real user name, host name, key or token.

## Settings pages

- The overlay is `features/settings` (`mn-settings`). Its state is in `marionette_ui::settings`:
  `open`, `open_by_pointer`, `focus_page(id)`, `close`, `is_open`, `current_page`.
- A page crate is `features/settings-<id>` (`mn-settings-<id>`). It exports `PAGE` (the nav id),
  `WANTS`, `POLL_MS` and `view`. The app fetches `WANTS` while the page shows, as for a board panel.
- Build a page from the row parts of `marionette_ui::settings`: `page`, `group`, `Row`, `button`,
  `switch`, `Collapse`.
- A page popover (a select menu, a confirm) sets `settings::POPOVER` to its id with `Action::Local`
  when it opens, and clears it when it closes. The overlay key handler runs before any element, so
  Escape closes that popover first, then clears the search, then closes the overlay. Do not use a
  Rune `escape_band` for a page popover: Escape then closes the whole overlay.
- A call to the desktop is an `Action::Post` to `/bridge/desktop/<call>`. A value of the app is in
  `Shell::facts`. The list of calls is in `docs/design.md`.

## Overlay parts

- The parts `banners`, `onboarding`, `wizard`, `palette` and `access` are slots of the app
  (`features/<part>`, cargo features in `default`). Each exports `WANTS`, `sync` and `view`.
  `view` returns `None` to draw nothing.
- A dialog uses `marionette_ui::modal`: open it with `modal::open_from(s, tx, id)` from the
  control that opens it, draw it with `modal::view(Spec, popup)`, close it with
  `modal::close(s, by_key)`. The modal gives the focus back to the opener. Do not draw a scrim
  or a focus trap of your own.
- The commands and hotkeys are in `docs/design.md`.

## Checks (each change)

```sh
cargo test -p <crate>
python3 tools/package/check_package.py --exe <binary> --backend .. --out <folder> --steps cards,turn
```

The second one starts the backend of this checkout with a stub model, opens a web page and sends a
prompt, with no window. Look at the pictures that it writes. A change of the UI is done when it looks
right and works, not when it compiles.

A picture of the app with no window (`--features rune/tooling`):

```sh
marionette --session ID --snap out.png --async --realtime --at 5 --size 1280x820 --scale 2 [--script steps.json]
```

- `--async` runs the real worker thread. Without it, a send or a post from the script goes nowhere.
- `--realtime` is for a live backend. Without it, the clock of the picture runs faster than the replies.
- Use a scratch `HOME` and a throwaway session.

## Builds

- `.cargo/config.toml` sets `GHOSTTY_VT_LIB` to `.local/libghostty-vt.a`. Get that file from the newest
  `desktop-parts` run (artifact `libghostty-vt-<target>`), so cargo does not run Zig:
  `gh run download <run> -n libghostty-vt-aarch64-apple-darwin -D .local`, then move the library into `.local`.
- For a debug run with web pages, set `OPENCODE_BROWSER_ENGINE_APP` to the engine app of the same run
  (artifact `browser-engine-macos-arm64`). The engine does not start from inside another app.
- The `rune` rev in `Cargo.toml` must be the one that the pinned OpenCode commit uses. At a move, also
  change `OPENCODE_REV` in `.github/workflows/desktop-parts.yml`, and compare the feature list with the
  `default` list of Rune and with the desktop app of OpenCode.
- Two checkouts must not share one target folder: cargo gives their crates the same hash.
- Do not run `cargo build --release` with fat LTO.

## Style

- Simplified Technical English in comments, commits and docs.
- No emojis. JSON, not YAML.
