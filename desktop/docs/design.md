# How the app is built

The parts that a change must respect. The code is the source of truth: when this page and the code
differ, correct this page.

## Streams, posts and engines

- **Stream**: `Action::Stream { tab, key, path }` and `Action::EndStream(key)`
  (`crates/marionette-ui/src/shell.rs`). The app runs each stream on its own thread
  (`apps/desktop/src/net.rs`, `stream`) and puts the frames, in order, in
  `Shell::streams[key].frames`. The owner takes them with `Shell::take_frames`. The app ends a
  stream when its owner asks, or when the card of `tab` closes (`Host::end_hidden_streams`).
  A stop flag ends the thread at the next frame. The terminal stream sends an observation frame
  each second, so its thread ends within a second. A generation number drops late frames of an
  ended stream.
- **Ordered posts**: `Action::PostOnly { path, body }`: no stored reply and no fetch after it. The
  terminal sends grid sizes with it. The posts of the terminal go out on a thread of their own
  (`apps/desktop/src/terminal_input.rs`), one key write at a time.
- **Terminal host**: `mn_terminal::TerminalHost` (`term`, `term_mut`, `term_shell_mut`) and the
  macro `mn_terminal::surface_host!`, which implements the OpenCode surface host traits for the app
  type. The Ghostty `StreamHandle` lives in `mn_terminal::Terminal`.
- **Web engine**: `crates/marionette-web` owns the one `BrowserHost` (`Web`, trait `WebHost`).
  `Web::surface` records the tabs that a view draws, and `Web::poll` sends them to the engine as
  the visible tabs. The profile folder is `~/.marionette-rune/web`, and a headless run uses its
  own folder in the temp folder. With no engine, `open_tab` gives none and `surface` draws an empty
  box.
- **Editor**: feature `mn-editor/web` (in `editor-full`) compiles `features/editor/src/web.rs`.
  Each hook in `views.rs` asks `web.rs` first.

## Settings overlay

- **Overlay state**: `marionette_ui::settings` (`crates/marionette-ui/src/settings.rs`).
  - `shell.local` keys: `OPEN` (bool), `PAGE` (page id, no value is `models`), `SEARCH_FOCUS`
    (bool), `SECTION_OPEN` (object, saved to storage `pmharness.settings.sectionOpen`), and
    `OPENED_BY` (`"key"` or `"pointer"`, read once for the first focus), and `POPOVER` (the id
    of an open page popover, set and cleared by the page).
  - The search text is the `ShellHost` field `SEARCH` (`rune::TextEdit`).
  - Functions: `is_open`, `current_page`, `open`, `open_by_pointer`, `focus_page(id)` and `close`.
- **Row parts**: the same module. `page`, `group`, `Row` (label, description, state, control,
  extra content), `button` with `ButtonKind::{Plain(parent text color), Primary, Quiet}`,
  `switch`, and `Collapse`. The buttons keep the default focus ring, because React gives them no
  focus style. The switch and the collapse head have a 1 px accent ring at offset 0.
  The sizes are rem values and the colors are tokens from `SettingsLayout.tsx`,
  `SettingsSwitch.tsx` and `SettingsCollapse.tsx`.
- **Overlay**: `mn_settings` (`features/settings`). `view(s, content)` is a full-window
  `modal_trap`. `on_key_capture` runs before the focused element: Cmd/Ctrl+Shift+J opens, and
  Escape closes a page popover (`POPOVER`) first, then clears a focused search, then closes. `sync(s, tx)` runs in the app poll: it gives the first
  focus to the close button and opens the first match of a changed search. `matches(query)` is the
  port of `matchSettingsPages`, with tests.
- **Page contract**: crate `features/settings-<id>` (`mn-settings-<id>`) exports `PAGE`, `WANTS`,
  `POLL_MS` and `view`. The app (`apps/desktop/src/main.rs`, `settings_pages`) adds each page to
  the panel fetch list as a `Panel` with `page: true`. `Host::shows` treats a page as shown while
  the overlay is open on it. The app fetches `WANTS` and the `wants_key(PAGE)` paths, and again
  after a `Post` that works. A page with its cargo feature off draws `settings::empty_page()`.
  Cargo features: `settings` and `settings-<id>`, all in `default`.
- **App facts**: `Shell::facts` (`AppFacts`: `platform`, `version`, `notification_permission`).
- **Electron calls**: `Action::Post` to `/bridge/desktop/<call>`. The reply goes to
  `shell.posted(path)`. In this client `marionette_client::desktop_bridge` replies
  `{"ok": false, "error": "<call> is not available in this client"}`.

### Electron calls and their seams

| React call (`window.marionette...`) | Page | Seam |
| --- | --- | --- |
| `translucency.get` / `set` / `capabilities` | General (window) | `Post /bridge/desktop/translucency.get` (and `.set`, `.capabilities`) |
| `voice.status` / `requestMicrophone` / `openMicrophoneSettings` | General (voice) | `Post /bridge/desktop/voice.<call>` |
| `voice.start` / `write` / `stop` / `cancel` | General (voice) | `Post /bridge/desktop/voice.<call>` |
| `voice.onEvent` | General (voice) | The Rune seam is the array `shell.local["voice.events"]` (`mn_access::voice::EVENTS`), filled by `apps/desktop/src/speech.rs`. |
| `updates.check` / `openReleases` | About | `Post /bridge/desktop/updates.check` (and `.openReleases`) |
| `updates.onProgress` / `onAvailable` | Boot (`UpdateBanner`, `StatusBar`) | The banner reads the updater state (`apps/desktop/src/update.rs`) |
| `selfDev.get` / `set` | Advanced | `Post /bridge/desktop/selfDev.<call>` |
| `restart` | Advanced | `Post /bridge/desktop/restart` |
| `Notification.permission` | Notifications | App fact `Shell::facts.notification_permission` |
| `Notification.requestPermission` | Notifications | `Post /bridge/desktop/notification.requestPermission` |
| Platform and version | About, General | App facts `Shell::facts.platform` and `.version` |

Each one posts to the same
path, so a state fixture `POST /bridge/desktop/<call>` gives one reply to both sides.

## Dialogs, commands and keys

- **Shared modal**: `marionette_ui::modal` (`crates/marionette-ui/src/modal.rs`), the port of the
  React `Modal` (`components/ui/overlay.tsx`, Base UI Dialog).
  - `shell.local` key `OPEN` (`"modal.open"`): the id of the open modal. One modal is open at a
    time. Ids: `PALETTE`, `ONBOARDING`, `WIZARD`, `ACCESS` (and `probe` for the parity probe).
  - `RETURN` (`"modal.return"`): the element key that had the focus when the modal opened.
  - Functions: `current`, `is_open`, `is_open_id`, `open(s, id, opener)`, `open_from(s, tx, id)`
    (records `tx.focused()`), `close(s, by_key)`, `sync(s, tx)` (app poll: gives the focus back to
    the opener once, with the ring when a key closed it), `on_key_capture` (Escape closes).
  - `Spec { id, label, backdrop, place, outside_press }` with `Place::{Center, Top { top, side }}`.
    `Spec::new` gives a black 0.5 scrim, the center place and outside press on.
  - `view(spec, popup)` draws the scrim, the viewport and the popup. The popup gets role
    `dialog`, its label and `El::modal_tx`: Rune traps Tab in the popup, makes the page under it
    inert (no keys, no pointer), and closes it on an outside press.
  - The caller draws the popup frame (React gives the classes in each caller). `panel_colors()`
    gives the edge and panel colors.
- **Escape order**: the app key capture runs `modal::on_key_capture` first, then the Settings
  capture (only when no modal is open). So the innermost open thing closes first.
- **Overlay slots**: crates `mn-banners`, `mn-onboarding`, `mn-wizard`, `mn-palette`,
  `mn-access` (`features/<part>`), each behind a cargo feature in `default`. Each exports `WANTS`,
  `sync(s, tx) -> bool` and `view(s) -> Option<El>`. The app adds `WANTS` to its fetch list, runs
  `sync` in each poll, and draws the slots in this order: access (the first row of the window,
  above the rail and the main column, as React `App.tsx`), banners (top of the chat surface, above
  the header of the main column), then onboarding, wizard and palette (window layers above the
  timeline overlays, below Settings). A stub draws nothing. `mn_palette::BUILT` is false until the
  palette draws: until then Cmd/Ctrl+K and `search` do not open the palette modal.
- **Composer keys** (`marionette_ui::shell`): `FOCUS_COMPOSER` (bool, the app focuses
  `mn_composer::FIELD_KEY` and clears it), `CONTEXT_DETAILS` (bool, toggled by
  `context-details`), `DICTATE` (count, plus one for each `dictate`). The composer part reads the
  last two.
- **Rail toggle**: `BoardOp::ToggleRail` flips `board.left_open`, which is stored as
  `pmharness.leftOpen`. The app hides the rail and its resize edge when it is false.
- **Folder dialog**: Electron call `pickFolder` (`/bridge/desktop/pickFolder`). This client asks
  macOS `osascript` (`choose folder`) and replies the path, or null on cancel. With
  `MARIONETTE_FIXTURES` set it never opens a dialog and replies null. `snap.

### Commands (`Action::Command`)

| Name | Route |
| --- | --- |
| `toggle-rail` | `BoardOp::ToggleRail` |
| `toggle-panel` | `BoardOp::Toggle` |
| `search` | `modal::open(PALETTE)` when the palette is built, else the notice "not built yet" |
| `plugins` | `settings::focus_page("plugins")` |
| `prefill:<text>` | The composer field gets the text with the caret at the end, and the focus. It never sends. |
| `open-folder` | `POST /bridge/desktop/pickFolder`, then `POST /api/workspace/open {path}`. Works: open `active_session` and fetch the sessions. Fails: notice "Could not open the folder." |
| `context-details` | Toggles `CONTEXT_DETAILS` (the composer draws it) |
| `dictate` | Adds one to `DICTATE` (the composer starts or stops dictation) |
| other names | Notice "<name> is not built yet" |

### Hotkeys (`apps/desktop/src/keys.rs`, `main.rs` `on_hotkey`)

The port of the `App.tsx` keydown list. A chord is Cmd or Ctrl (`metaKey || ctrlKey`).

| Chord | Action | Guard |
| --- | --- | --- |
| Cmd+K | Opens the palette, a second Cmd+K closes it | No Alt or Shift. Skipped in the editor (`editor-center` keeps Cmd+K for the inline edit). Needs `mn_palette::BUILT`. |
| Cmd+B | `toggle-rail` | No Shift |
| Cmd+J | Toggles the right board | No Shift |
| Cmd+L, Cmd+I | Focuses the composer | Cmd+L is skipped when the terminal has a selection |
| Cmd+N, Cmd+R | New session | No Shift |
| Cmd+` | Opens the Terminal card | Shift is allowed |
| Cmd+W | Closes the focused board card, else the active editor tab, else the window | No Alt or Shift. Runs after the focused element (the Browser card closes its own tab first). |
| Cmd+Shift+J | Settings | The Settings capture owns it |

Ctrl+B, J, L, I, N and R go to the shell when a terminal has the focus. Ctrl+K stays the palette.

While Settings or a modal is open, Cmd+B, Cmd+J, Cmd+N, Cmd+R and Cmd+` still change the page
under it, as the React `window` listener does under a Base UI dialog. Cmd+L and Cmd+I do nothing
there (the React focus trap keeps the focus in the dialog). Cmd+K only closes an open palette.
Cmd+W does nothing over an overlay.

### Engine limits

- Rune has one built-in modal layer for each window. A second modal over a first one is not
  tested. The wave 8 parts open one at a time (`OPEN` holds one id).
- Rune draws the scrim as a fill over the window. It has no backdrop blur. React Modal callers use
  no blur.
- The binary reads its fixtures only from env (`MARIONETTE_FIXTURES`). A run without them reaches
  the backend.

## Backend start

A window attaches to a live backend first: `MARIONETTE_URL` and `MARIONETTE_TOKEN`, else the
marker `backend.json` and the `token` file, checked with an authenticated `GET /api/config`.
When no backend answers, the app starts one (`apps/desktop/src/launch.rs`, Electron
`_startBackendOnce`):

- The checkout is `MARIONETTE_CHECKOUT` or `HARNESS_CHECKOUT`, else `~/.marionette/release`, the
  checkout that the Electron app installs. The interpreter is `PMHARNESS_PYTHON`, else the
  `.venv` of the checkout.
- The command is `python -m harness.cli gui --port <free port>` in its own process group. The
  environment is the login shell variables under the app variables, a new token,
  `HARNESS_STATE_DIR`, `MARIONETTE_APP_ROOT`, `PUPPETMASTER_MODELS_PATH`
  (`~/.pmharness/marionette-models.json`) and `HARNESS_PARENT_PID`. `HARNESS_REPO` goes, so the
  backend opens the last project from its state.
- The output goes to `~/.marionette-rune/logs/backend.log`. A start that fails shows the last
  lines of that log in the window.
- The window close stops the process group (SIGTERM, then SIGKILL after 5 s). A crash of the app
  stops it too: the backend watches `HARNESS_PARENT_PID`.
- One owner at a time. The backend keeps a lease on its state folder, so a second start on the
  same state stops at once. The Electron app does not take over a backend that this app started
  (no identity fields in the marker): it asks the user to stop it through its owner. This app
  attaches to a backend that Electron started.
- A headless run and a run with `MARIONETTE_URL` never start a backend.
- The state folder is the Electron rule (`resolveHarnessStateDir`): `HARNESS_STATE_DIR`, else
  `~/.pmharness/state` when it is a folder, else `~/.pmharness`.

- The secrets of the Electron vault go into the backend environment, as Electron does (see
  "Electron safe storage" below).

### First-run setup

With no checkout that can start a backend, the app makes one before the start
(`apps/desktop/src/setup.rs`, Electron `bootstrap.cjs` `runBootstrap`). The chat pane shows
"Setting up Marionette", the step and a bar, as the Electron setup window does.

1. Clone `professorpalmer/marionette` at the commit of this build (`setup::REVISION`)
   into the checkout folder (`~/.marionette/release`, the Electron slot, or
   `MARIONETTE_CHECKOUT`). `MARIONETTE_REPO_URL`, `MARIONETTE_BRANCH` and `MARIONETTE_REVISION`
   override the target, as in Electron.
2. Get uv when it is not on `PATH`: the pinned release (0.12.16) with `curl` (https only),
   checked against its SHA-256, into `~/.local/bin`.
3. `uv python install`, `uv venv .venv`, `uv pip install -e .`. The checkout pins
   `puppetmaster-ai` in `pyproject.toml`. `MARIONETTE_PUPPETMASTER_SPEC` adds a spec, as in
   Electron.

Rules:

- `build.rs` sets `setup::REVISION`: the app and its backend come from one commit.
- A setup that stops half way leaves `.git/marionette-rune-setup.pending`. The checkout is not
  ready while that marker is there, so the next launch runs the Python steps again.
- A checkout that exists keeps its revision: the setup only builds a missing venv in it.
- A checkout with local changes, another origin, or a folder that is not empty stops the setup
  with a message. The setup does not change files that it did not write.
- No renderer build and no Electron receipt. The Electron app later finds no receipt and
  finishes its own install in the same checkout.
- A user interpreter (`PMHARNESS_PYTHON`) gets no setup.
- On Windows with no git on `PATH`, the setup gets MinGit 2.55.0 (checked against its SHA-256)
  into `%LOCALAPPDATA%\marionette\tools\git`, as Electron does. Each backend start puts its
  `cmd` folder and `~/.local/bin` on the backend `PATH` (Electron `reinjectPortableTools`).
- No portable Node: this app builds no renderer.
- `.github/workflows/desktop.yml` runs the first-run test on each system. Its `PATH` has no uv, and
  on Windows no git.

The storage key `parity.setup` (`{"message", "pct"}`) shows the setup screen in a
headless run.

## Encrypted sessions

The backend encrypts new sessions with a master key that the desktop app gives it
(`harness/seal.py`, Electron `seal-keys.cjs`). Electron keeps two wrapped copies of the key in
`<state>/seal/`: `master.os` under the Electron safe storage key in the OS key store, and
`master.recovery.json` under the recovery code (scrypt, then AES-256-GCM). The code is
`crates/marionette-client/src/seal.rs`.

- This app reads and writes `master.os` with the Electron safe storage key (see "Electron safe
  storage" below), so both apps share one key. On macOS and Windows `seal.status` gives
  `protection: "os"`, and `keyAvailable` when `master.os` opens and its key id matches.
- `seal.enable` is the Electron `enable`: the first call makes the key, the recovery record (scrypt
  2^15) and `master.os`, then `config.json`, and gives the recovery code. A later call reads the
  key from `master.os`. When the backend does not take the key, a new key is removed and an old
  one is switched off again.
- `seal.recover` unwraps the key with the code, checks its key id, stores it in `master.os` where
  an OS key store exists, and sends `POST /api/seal/unlock`.
- The key goes on stdin to a backend that this app starts, and with `POST /api/seal/unlock` to
  each backend that it connects to (Electron `unlockAdoptedBackend`). That read runs off the UI
  thread, because the Keychain can show a prompt.
- On Linux with no key of the Electron app in a keyring the protection is `"none"` (see below), so
  the page shows "Not available", and a switch only when encryption is on, to turn it off. A
  recovery code unlocks the key for the life of the process only.
- A switch or a select that is disabled while it saves keeps the focus on its park
  (`features/settings-general` `parking`): no ring, no Tab stop, as React leaves no element
  focused. Space on the park pages the content (Shift+Space back), as Chromium sends Space to the
  scroll box. The content scroller is `marionette_ui::scroll::focusable_scroller`.

## Electron safe storage

The vault and `master.os` are Electron `safeStorage` values (Chromium `os_crypt`). The code is
`crates/marionette-client/src/safe_storage.rs` and `vault.rs`.

- macOS: the password of the Keychain item "Marionette Safe Storage" / "Marionette Key" (the item
  that Electron made). A value is `v10` + AES-128-CBC with the key PBKDF2-HMAC-SHA1(password,
  "saltysalt", 1003 rounds), IV of 16 spaces. When no item exists, the first write makes one,
  as Chromium does.
- Windows: the 32-byte key in `%APPDATA%\Marionette\Local State` (`os_crypt.encrypted_key`,
  DPAPI of the user). A value is `v10` + a 12-byte nonce + AES-256-GCM. This app does not make a
  `Local State`.
- Linux: a `v11` value has the password that the Electron app keeps in the Secret Service (read with
  `libsecret-1.so.0`) or in KWallet (read with `kwallet-query`), AES-128-CBC as on macOS with 1 round.
  This app never makes that password. Without it the protection is `"none"`, and only a `v10` value
  (`basic_text`, a fixed password) opens.
- The key is read one time, at the first value that needs it. Nothing reads it when the state
  has no vault value of agent "default" and no seal setup, so a user who has neither sees no
  Keychain prompt. A parity run (`MARIONETTE_FIXTURES`) never reads it.
- The first read in a new build of this app shows the macOS prompt "wants to use your
  confidential information stored in Marionette Safe Storage". "Always Allow" keeps the answer
  for that build. A signed build with one identity keeps it across updates.
- At each backend start the secrets of vault agent "default" go into the backend environment,
  with the Electron names (`envBindingsFor`: `TWINE_PASSWORD`, `PYPI_TOKEN`,
  `WIKI_OWNER_TOKEN`, `SLACK_BOT_TOKEN`, `<CONNECTOR>_<FIELD>`).

## Agent browser bridge

The backend drives the Browser card, as with Electron (`browser-bridge.cjs`,
`browser-controller.cjs`). The code is `apps/desktop/src/agent_browser.rs`. The backend does not
change.

- When the app connects to a backend, it starts a loopback HTTP server and sends
  `POST /api/browser/controller {port, token}`. A headless run does not.
- The server takes only `POST /browser` with the bearer token, the loopback `Host` of its port, no
  `Origin`, and a body of 64 KiB or less. A request with no reply in 15 s gets 408.
- The UI thread runs one action at a time on the engine tab of the active card tab, through typed
  CDP calls. The reply texts are the Electron texts.
- When the Browser card is closed, the action opens it and waits for its tab
  (`browser:openForSession`). The card shows its tabs to the bridge with `mn_browser::agent_tabs`
  and `agent_activate` (`setBrowserContext`, `onActivateBrowserTab`).
- Screenshots go to `~/.marionette-rune/browser-shots`. The eight newest stay.
- A page read (`get_text`, the viewport size) runs `Runtime.callFunctionOn` on the document node.
  In typed mode the engine refuses `Runtime.evaluate` with no context id that it checked.

Differences from Electron:

- A snapshot is the accessibility tree of the engine (`browser_pane::tools::snapshot`). Electron
  walks the DOM in an isolated world. A ref names a backend DOM node.
- A snapshot prints the value of a form field when the engine check passes
  (`tools::field_value`, `DESCRIBE_FIELD_JS` on each field, at most 40 fields). Passwords, file
  fields, masked fields, one-character code cells, secret `autocomplete` tokens and fields with a
  secret word in a label stay `<hidden>`. A field whose check fails stays `<hidden>` too.
  Electron prints no field value.
- The action `computer` goes to the computer controller (`computer.rs`), not to the engine. It
  does not wait for a browser action, as in Electron. The backend lists the `computer_use` tool
  when a bridge is registered, as with Electron.
- A request for a session that is not the active session opens the Browser card and waits until
  the user shows that session, as Electron does (`browser:openForSession`). A switch to a third
  session, or away from a session that was on screen, ends it with "Browser opening cancelled.". The 15 s limit of the server still applies.
- A job past its 15 s limit ends before the next request comes in. Before, a request that came
  directly after a 408 got "Another browser action is in progress".
- Test runs: a headless run starts the bridge only with `MARIONETTE_AGENT_BRIDGE=<file>`. The app
  writes `{port, token}` to that file (owner only), so a script can send actions.

## Native helpers

The app uses the native macOS helpers of the Electron app (`native/*.swift`, see
`native/VENDORED.md`). The code is `apps/desktop/src/native.rs`.

- A development run compiles a helper at its first use, off the UI thread, into
  `~/.marionette-rune/native/<name>-<hash>/<name>`. The hash is the SHA-256 of the source and the
  CPU (Electron `compileDevelopmentMacHelper`).
- The compile runs `xcrun swiftc` with each toolchain in turn: the default, each SDK of the
  Command Line Tools and of `Xcode.app`, then each `/Applications/Xcode*.app` with its own
  `DEVELOPER_DIR` (Electron `sdkCandidates`). The speech helper needs the macOS 26 SDK.
- The bundle: `tools/package/mac.sh` runs `marionette --build-native-helpers Contents/MacOS`
  (universal builds, arm64 and x86_64, `-target ...-macos13.0`, 14.0 for `speech-macos`, then `lipo`). `sign.sh` signs
  each helper with the hardened runtime and the identifier
  `gg.puppetmaster.marionette-rune.<name>`. The helpers are plain executables, so
  they start inside the bundle. The browser engine does not (`apps/desktop/src/bundle.rs`).

### Dictation (speech helper)

`apps/desktop/src/speech.rs` is the port of `speech-bridge.cjs`. The dictation steps are in
`features/access/src/voice.rs` (React `dictationEngine.ts` `startMacos`, `useDictation.ts`).

There are two helpers with one protocol. `speech-macos` runs on Apple silicon with macOS 26.
`speech-local` (`apps/speech`, transcribe.cpp) runs on each other computer. It is beside the app, it
needs a processor with AVX2 (or an Apple chip), and it needs a model file of 335 MB in
`~/.pmharness/models/speech`. The app downloads that file on the first press of the
mic, or from Settings > General (`apps/desktop/src/speech_model.rs`: a file of its own, a SHA-256 check,
then the name). The state is in `shell.local["voice.model"]`; the mic button and the settings show it.

- `voice.status`, `voice.requestMicrophone` and `voice.start` are posts that the app answers on a
  thread (the pattern of `update.rs`). `voice.write`, `voice.stop`, `voice.cancel` and
  `voice.download` are `Action::PostOnly` in order, with no reply. The body of `voice.write` is
  `{"args": [id, "<base64 PCM>"]}`. A parity run (`MARIONETTE_FIXTURES`) does not
  intercept: the fixtures, or the "not available" reply, answer.
- `status`: `available` when the helper is there and has its model. `model: "missing"` means that only
  the download is left to do. `microphone` is the permission state (`AVCaptureDevice
  authorizationStatusForMediaType:`).
- `requestMicrophone`: `granted`, `denied` and `restricted` answer at once. Only
  `not-determined` asks the OS (`requestAccessForMediaType:completionHandler:`), so macOS shows its
  prompt. The app never answers a prompt.
- `start`: the locale pattern of Electron, one helper session at a time, the id
  `voice-<time>-<random>`. `write` drops an empty chunk, a chunk over 64 KB, and a chunk with an
  odd length. `stop` closes the helper input. `cancel` kills the helper.
- Events: each JSON line of the helper, with the session id, and an `exit` event at its end
  (`code`, `signal`, the last 2000 characters of `stderr`). `speech::sync` adds them to the array
  `shell.local["voice.events"]` in each poll, and the dictation steps take the array. An array,
  not one value, because several events can come between two polls.
- The steps: the microphone (`mic::Capture`) opens before `voice.start`, and its PCM waits in the
  capture until the helper runs. While it listens, each poll sends the new PCM in chunks of 64 KB
  or less. `partial` and `final` write the text into the message box. A stop (the mic button,
  Enter, Escape) sends the last PCM and `voice.stop`, then waits for `done` (20 s at most). When
  `ready` did not come by then, the helper still downloads the speech model: the stop gives an error
  and does not end the helper. An `error` event, or an `exit` with a code other than 0 before
  `done`, ends with that message and sends `voice.cancel`. The window close kills each helper.

- The microphone loss event (React `mic_lost`): `Capture::lost` is true when, after
  the first buffer, the input queue stops running (`kAudioQueueProperty_IsRunning`) or sends no
  buffer for 2 s. Before the first buffer the macOS permission prompt can be up, so a gap then
  is no loss. Both dictation paths then stop with "The microphone was disconnected. Dictation
  stopped."

### Computer control (computer helper)

`apps/desktop/src/computer.rs` is the port of `computer-controller.cjs` and `native-computer.cjs`.

- The action `computer` of the agent browser bridge goes to the controller on a thread of its
  own. One request runs at a time. The operations are `status`, `apps`, `snapshot`, `click`,
  `type`, `keypress` and `scroll`, with the payload checks and error texts of Electron.
- The control belongs to one session. The active session takes it, and a browser action of
  another session takes it too. A computer request of a session that is not active is refused,
  because the dialog and the strip are for the chat on screen (Electron lets it take the
  control). A change of session revokes each grant.
- Each app needs an approval for each session and app instance. The dialog is
  `rune::MessageDialog` with the Electron texts ("Allow computer control?"). Deny is the default
  and the cancel answer. A headless run shows no dialog and denies.
- A revoke, a session change, the strip's stop (`/bridge/desktop/revokeComputerAccess`) and the
  window close end the request in flight ("Computer context changed. Take a fresh snapshot.")
  and stop the helper.
- The state `{sessionId, apps, pending}` goes to `shell.local["computer.state"]`.
- Screenshots go to `~/.marionette-rune/native-computer/tmp` (mode 0700). The app keeps the 8
  newest.
- In a parity run (`MARIONETTE_FIXTURES` set) the controller does not run, and the strip reads
  its stored state.

Differences from Electron:

- Electron also revokes when its page loads again or its renderer stops. This client has no page
  load, so only a session change, the stop and the window close revoke.

The focus check reads `kAXFrontmostAttribute` of the app through Accessibility on each call. Do not use
`NSWorkspace.frontmostApplication` there: the helper has no run loop, so that value never changes.

## Mono (Cmd/Ctrl+Shift+M)

One agent on a blank screen (`features/mono`). The message box and the talk are in the center. The
cards of the board are floating panels: a drag on the header moves one, and a drag on an edge or a
corner stretches it. `room.rs` makes room: the thing in the hand stays, and each other one goes to
the nearest free place and gets smaller when there is none. A swarm that starts opens its panel.
The shortcut goes back to the normal window. The places are not saved yet.
