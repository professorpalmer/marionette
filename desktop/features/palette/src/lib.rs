//! The Cmd/Ctrl+K command palette (React `components/CommandPalette.tsx`,
//! `lib/commandPalette.ts`).
//!
//! An overlay slot of the app (`apps/desktop`, cargo feature `palette`). Its modal id is
//! `marionette_ui::modal::PALETTE`. The app opens it on Cmd/Ctrl+K and on
//! `Action::Command("search")` (the rail Search row), and closes it on a second Cmd/Ctrl+K.
//!
//! - Each open reads the session bank (`GET /api/sessions?all=1&limit=200`) and the workspace
//!   files (`GET /api/workspace/files`) again. A failed read leaves that section empty.
//! - A query starts the full text session search (`GET /api/sessions/search?q=..&limit=8`) 150 ms
//!   after the last edit. While it runs and nothing else matches, the list says "Searching
//!   sessions...".
//! - The model rows read the config of the composer (`GET /api/config?session_id=..`). A pick swaps
//!   the pilot (`GET /api/pilot`). The config is read again only after the swap reply comes, and
//!   until then the model rows are hidden (`modelsEnabled={!pilotSelectionDisabled}`). With no
//!   session, a pick goes to [`PENDING_MODEL`].
//! - Arrow Up and Arrow Down move the active row (they wrap), Enter runs it, a pointer over a row
//!   makes it active, a press runs it. Escape and a press outside close (the shared modal).

mod rank;

pub use rank::{Item, Section, Sources};

use marionette_ui::settings::{fade, font};
use marionette_ui::tokens::{colors, hex, rem, viewport};
use marionette_ui::{Action, BoardOp, ShellHost, modal, settings, shell};
use rune::{Color, El, Icon, Key, KeyEvent, TextEdit, Tx, col, el, icon, row, text};
use serde_json::{Value, json};

/// True when [`view`] draws the palette. The app opens the palette modal only then.
pub const BUILT: bool = true;

/// The config of the active session (the composer reads the same path).
const CONFIG: &str = "/api/config?session_id={session}";
/// `api.sessionsBank({ limit: SESSION_BANK_LIMIT })`.
pub const BANK: &str = "/api/sessions?all=1&limit=200";
/// `api.getWorkspaceFiles()`.
pub const FILES: &str = "/api/workspace/files";

/// The `GET` paths that this part reads. The bank and the files are read at each open.
pub const WANTS: &[&str] = &[CONFIG];

/// `FULL_TEXT_DELAY_MS`.
const FULL_TEXT_DELAY: f64 = 0.150;

/// The field of the query.
pub const QUERY: &str = modal::PALETTE_QUERY;
/// `shell.local`: true while the palette shows (the open edge of [`sync`]).
const SHOWN: &str = "palette.shown";
/// `shell.local`: the index of the active row.
const ACTIVE: &str = "palette.active";
/// `shell.local`: `{"q": <query>, "due": <clock>, "path": <search path or null>}`, the full text
/// search of the last query.
const SEARCH: &str = "palette.search";

/// `shell.local`: the model swap in flight (`pilotSetup.kind === "binding"`):
/// `{"session", "model", "path", "due"}`. `path` has the session in it. `due` is the clock at which
/// the palette reads the config even with no reply.
const BINDING: &str = "palette.binding";
/// `shell.local`: the number of the last swap. Each swap asks for its own path (`&swap=<n>`, a key
/// that the backend does not read), so a reply or error on that path belongs to that swap only.
/// A swap to the same model again or the same error again then ends the swap too.
const SWAPS: &str = "palette.swaps";
/// `shell.local`: the model picked with no active session (`handlePendingPilotModelChange`:
/// `pendingPilotSetup.model`). The app swaps to it when a session starts (a request to the app).
pub const PENDING_MODEL: &str = "pilot.pending_model";
/// `shell.local`: `pendingExpandMemory` of `lib/memoryDeepLink.ts`. The Advanced page takes it
/// when it opens and opens Agent memory under its row (a request to the `settings-advanced` owner).
pub const EXPAND_MEMORY: &str = "settings.expand_memory";
/// The longest wait for the swap reply before the config is read again.
const BINDING_WAIT: f64 = 30.0;

/// The element key of the query field (the initial focus).
pub const INPUT_KEY: &str = "palette-input";
/// The scrolling list.
const LIST_KEY: &str = "palette-list";

// Lucide icons (24 unit view), with the stroke width of the React call.
macro_rules! lucide {
    ($id:ident, $name:literal, $stroke:literal, $body:literal) => {
        static $id: Icon = Icon {
            name: $name,
            view: 24.0,
            body: concat!(
                r#"<g fill="none" stroke="currentColor" stroke-width=""#,
                $stroke,
                r#"" stroke-linecap="round" stroke-linejoin="round">"#,
                $body,
                "</g>"
            ),
        };
    };
}

lucide!(SQUARE_TERMINAL, "mn-palette-square-terminal", "1.5", r#"<path d="m7 11 2-2-2-2"/><path d="M11 13h4"/><rect width="18" height="18" x="3" y="3" rx="2" ry="2"/>"#);
lucide!(MESSAGE_SQUARE, "mn-palette-message-square", "1.5", r#"<path d="M22 17a2 2 0 0 1-2 2H6.828a2 2 0 0 0-1.414.586l-2.202 2.202A.71.71 0 0 1 2 21.286V5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2z"/>"#);
lucide!(FILE_TEXT, "mn-palette-file-text", "1.5", r#"<path d="M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z"/><path d="M14 2v5a1 1 0 0 0 1 1h5"/><path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/>"#);
lucide!(CPU, "mn-palette-cpu", "1.5", r#"<path d="M12 20v2"/><path d="M12 2v2"/><path d="M17 20v2"/><path d="M17 2v2"/><path d="M2 12h2"/><path d="M2 17h2"/><path d="M2 7h2"/><path d="M20 12h2"/><path d="M20 17h2"/><path d="M20 7h2"/><path d="M7 20v2"/><path d="M7 2v2"/><rect x="4" y="4" width="16" height="16" rx="2"/><rect x="8" y="8" width="8" height="8" rx="1"/>"#);
lucide!(CHECK, "mn-palette-check", "2", r#"<path d="M20 6 9 17l-5-5"/>"#);

fn is_open(shell: &marionette_ui::Shell) -> bool {
    modal::is_open_id(shell, modal::PALETTE)
}

fn query<S: ShellHost>(s: &S) -> String {
    s.field(QUERY).map(|e| e.text.clone()).unwrap_or_default()
}

fn active(shell: &marionette_ui::Shell) -> usize {
    shell.local(ACTIVE).and_then(Value::as_u64).unwrap_or(0) as usize
}

fn is_mac(shell: &marionette_ui::Shell) -> bool {
    shell.facts.platform == "darwin"
}

/// The full text search state of the current query: the path that was asked for, if any.
fn search_path_asked(shell: &marionette_ui::Shell, q: &str) -> Option<String> {
    let st = shell.local(SEARCH)?;
    (st["q"].as_str() == Some(q)).then(|| st["path"].as_str().map(str::to_owned)).flatten()
}

/// `searching`: a query whose full text search has no reply yet.
fn searching(shell: &marionette_ui::Shell, q: &str) -> bool {
    if q.trim().is_empty() {
        return false;
    }
    match search_path_asked(shell, q) {
        None => true,
        Some(p) => shell.get(&p).is_none() && shell.get_error(&p).is_none(),
    }
}

/// The sources of the current query.
fn sources(shell: &marionette_ui::Shell, q: &str) -> Sources {
    let config = shell.get(CONFIG);
    let driver = config.and_then(|c| c["driver"].as_str()).unwrap_or_default().to_owned();
    let mut models: Vec<String> =
        config.and_then(|c| c["models"].as_array()).map(|a| a.iter().filter_map(Value::as_str).map(str::to_owned).collect()).unwrap_or_default();
    if models.is_empty() && !driver.is_empty() {
        models.push(driver.clone());
    }
    let hits = if q.trim().is_empty() { Vec::new() } else { rank::hit_rows(search_path_asked(shell, q).and_then(|p| shell.get(&p))) };
    Sources {
        sessions: rank::bank_rows(shell.get(BANK)),
        hits,
        current_session: shell.active.clone(),
        // The shell keeps the last list after an error, and that list can be of another project.
        files: rank::file_rows(shell.get(FILES).filter(|_| shell.get_error(FILES).is_none())),
        models,
        model_labels: config.and_then(|c| c["model_labels"].as_object()).cloned().unwrap_or_default(),
        current_model: driver,
        // `modelsEnabled={!pilotSelectionDisabled}`: off only while a swap for this session runs.
        models_enabled: !binding_for(shell, shell.active.as_deref()),
        now: shell.now,
    }
}

/// True while a model swap for `session` runs.
fn binding_for(shell: &marionette_ui::Shell, session: Option<&str>) -> bool {
    shell.local(BINDING).is_some_and(|b| !b.is_null() && b["session"].as_str() == session)
}

/// `requestSessionPilot`: `api.swapPilot(model, session)` first. The config is read again only
/// after the swap reply comes (see [`settle_swap`]).
fn start_swap<S: ShellHost>(s: &mut S, session: &str, model: &str, tx: &mut Tx) {
    let n = s.shell().local(SWAPS).and_then(Value::as_u64).unwrap_or(0) + 1;
    let path = format!("/api/pilot?model={}&session_id={}&swap={n}", encode(model), encode(session));
    let binding = json!({"session": session, "model": model, "path": path, "due": tx.clock() + BINDING_WAIT});
    s.act(Action::Local(SWAPS.into(), json!(n)));
    s.act(Action::Local(BINDING.into(), binding));
    s.act(Action::Refresh(path));
    tx.wake_at(tx.clock() + BINDING_WAIT);
}

/// Ends the swap in flight when its reply (or error) comes, or at its `due` clock. Then the config
/// is read again (`harness-config-changed` after `requestSessionPilot`), and its reply is the
/// current model. The palette is closed in the short time before that reply, so it does not keep
/// the `acknowledged` driver of React.
fn settle_swap<S: ShellHost>(s: &mut S, tx: &mut Tx) -> bool {
    let mut changed = false;
    if let Some(b) = s.shell().local(BINDING).filter(|b| !b.is_null()).cloned() {
        let path = b["path"].as_str().unwrap_or_default();
        let shell = s.shell();
        let answered = shell.get(path).is_some() || shell.get_error(path).is_some();
        let late = tx.clock() >= b["due"].as_f64().unwrap_or(0.0);
        if answered || late {
            s.act(Action::Local(BINDING.into(), Value::Null));
            if b["session"].as_str() == s.shell().active.as_deref() {
                s.act(Action::Refresh(CONFIG.into()));
            }
            changed = true;
        }
    }
    changed
}

/// The sections of the current query.
pub fn sections<S: ShellHost>(s: &S) -> Vec<Section> {
    let q = query(s);
    rank::sections(&q, &sources(s.shell(), &q))
}

fn items<S: ShellHost>(s: &S) -> Vec<Item> {
    sections(s).into_iter().flat_map(|sec| sec.items).collect()
}

/// Runs in each poll of the app. On the open edge it clears the query, reads the bank and the
/// files, and focuses the field. After an edit it resets the active row and, 150 ms later, starts
/// the full text search.
pub fn sync<S: ShellHost>(s: &mut S, tx: &mut Tx) -> bool {
    let settled = settle_swap(s, tx);
    let open = is_open(s.shell());
    let shown = s.shell().local(SHOWN).and_then(Value::as_bool).unwrap_or(false);
    if open != shown {
        s.act(Action::Local(SHOWN.into(), json!(open)));
        if open {
            *s.field_mut(QUERY) = TextEdit::new("");
            s.act(Action::Local(ACTIVE.into(), json!(0)));
            s.act(Action::Local(SEARCH.into(), json!({"q": "", "due": 0.0, "path": null})));
            s.act(Action::Refresh(BANK.into()));
            s.act(Action::Refresh(FILES.into()));
            tx.focus_when_shown(INPUT_KEY, false);
        }
        return true;
    }
    if !open {
        return settled;
    }
    let mut changed = settled;
    let q = query(s);
    let st = s.shell().local(SEARCH).cloned().unwrap_or(Value::Null);
    if st["q"].as_str() != Some(q.as_str()) {
        // `onChange`: the first row is active again, and the search waits 150 ms.
        let due = tx.clock() + FULL_TEXT_DELAY;
        s.act(Action::Local(ACTIVE.into(), json!(0)));
        s.act(Action::Local(SEARCH.into(), json!({"q": q, "due": due, "path": null})));
        if !q.trim().is_empty() {
            tx.wake_at(due);
        }
        changed = true;
    } else if st["path"].is_null() && !q.trim().is_empty() {
        let due = st["due"].as_f64().unwrap_or(0.0);
        if tx.clock() >= due {
            if let Some(path) = rank::search_path(&q) {
                s.act(Action::Local(SEARCH.into(), json!({"q": q, "due": due, "path": path})));
                s.act(Action::Refresh(path));
                changed = true;
            }
        } else {
            tx.wake_at(due);
        }
    }
    // Keep the active row inside the list (`Math.min(i, items.length - 1)`).
    let n = items(s).len();
    let at = active(s.shell());
    if n > 0 && at >= n {
        s.act(Action::Local(ACTIVE.into(), json!(n - 1)));
        changed = true;
    }
    changed
}

fn row_key(index: usize) -> String {
    format!("palette-row-{index}")
}

/// Moves the active row by `step` (it wraps) and shows it.
fn step<S: ShellHost>(s: &mut S, tx: &mut Tx, step: isize) {
    let n = items(s).len() as isize;
    let next = if n == 0 { 0 } else { (active(s.shell()) as isize + step).rem_euclid(n) };
    s.act(Action::Local(ACTIVE.into(), json!(next)));
    tx.scroll_into_view_in(LIST_KEY, row_key(next as usize));
}

/// `runSelected`: runs the row, then closes the palette and clears the query.
fn run<S: ShellHost>(s: &mut S, item: &Item, by_key: bool, tx: &mut Tx) {
    match item {
        Item::Command(c) => run_command(s, c.id),
        Item::Session { id, .. } => s.act(Action::OpenSession(id.clone())),
        Item::File { path, .. } => s.act(Action::Local(shell::OPEN_FILE.into(), json!({"path": path, "trusted": true}))),
        Item::Model { model, current, .. } => {
            // `onPickModel`: with a session, `requestSessionPilot` (the swap, then the config).
            // With no session, `handlePendingPilotModelChange` (the model waits for a session).
            match s.shell().active.clone() {
                Some(session) if !current && !binding_for(s.shell(), Some(&session)) => start_swap(s, &session, model, tx),
                Some(_) => {}
                None => s.act(Action::Local(PENDING_MODEL.into(), json!(model))),
            }
        }
    }
    modal::close(s, by_key);
    *s.field_mut(QUERY) = TextEdit::new("");
}

/// `runCommandPaletteAction`.
fn run_command<S: ShellHost>(s: &mut S, id: &str) {
    match id {
        "new-session" => s.act(Action::NewSession),
        "focus-composer" => s.act(Action::Local(shell::FOCUS_COMPOSER.into(), json!(true))),
        "open-swarm" => s.act(Action::Board(BoardOp::Open("swarm".into()))),
        "open-settings" => settings::open(s),
        "open-terminal" => s.act(Action::Board(BoardOp::Open("terminal".into()))),
        "open-state" => s.act(Action::Board(BoardOp::Open("state".into()))),
        // `harness-focus-tab` "mcp" (`RightPane.tsx`): the State card opens and shows its MCP
        // section (`harness-expand-mcp`).
        "open-mcp" => {
            s.act(Action::Local(shell::REVEAL_STATE.into(), json!("mcp")));
            s.act(Action::Board(BoardOp::Open("state".into())));
        }
        "open-files" => s.act(Action::Board(BoardOp::Open("files".into()))),
        "toggle-right-dock" => s.act(Action::Command("toggle-panel".into())),
        "toggle-left-rail" => s.act(Action::Command("toggle-rail".into())),
        "open-memory" => {
            // `expandAgentMemory()`: the latch that the Advanced page takes when it opens.
            s.act(Action::Local(EXPAND_MEMORY.into(), json!(true)));
            settings::focus_page(s, "advanced");
        }
        // `harness-clear-transcript`, `harness-compact-session` and `harness-open-model-picker`:
        // app routes with the same names as the palette ids.
        other => s.act(Action::Command(other.into())),
    }
}

/// `encodeURIComponent`.
fn encode(s: &str) -> String {
    let mut out = String::new();
    for b in s.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'!' | b'~' | b'*' | b'\'' | b'(' | b')' => out.push(b as char),
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

/// `onPaletteKey` (`onKeyDownCapture`): the arrows move, Enter runs the active row.
fn on_key<S: ShellHost>(s: &mut S, ev: &KeyEvent, tx: &mut Tx) -> bool {
    // An input method takes the arrows and Enter while it composes.
    if ev.mods != Default::default() || s.field(QUERY).is_some_and(|e| e.is_composing()) {
        return false;
    }
    match ev.key {
        Key::Down => step(s, tx, 1),
        Key::Up => step(s, tx, -1),
        Key::Enter => {
            let list = items(s);
            let Some(item) = list.get(active(s.shell())).cloned() else { return false };
            run(s, &item, true, tx);
        }
        _ => return false,
    }
    tx.instant();
    true
}

// ---- The view ----

/// `text-ui-12.5`: the row text.
const ROW_SIZE: f32 = 12.5;

/// The selection color of a field (as the Settings search).
fn selection() -> Color {
    hex("#3e5c8b")
}

/// The query row: `border-b border-edge/50 px-3 py-2`, the input `text-ui-13 text-txt
/// placeholder:text-faint`.
fn input<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let edit = s.field(QUERY).cloned().unwrap_or_default();
    let label = "Search sessions, files, commands and models";
    let field = rune::text_input(&edit, font(13.0, 400.0))
        .key(INPUT_KEY)
        .label(label)
        .single_line()
        .color(c.txt)
        .placeholder(label, c.faint)
        .caret(c.txt, selection())
        .on_edit(|s: &mut S| s.field_mut(QUERY))
        .w_full()
        .no_focus_ring();
    el().key("palette-input-row").w_full().px(rem(0.75)).py(rem(0.5)).border_sides([0.0, 0.0, 1.0, 0.0], c.edge.alpha(0.5)).border_layout().child(field)
}

/// The kind icon: 14 px, `text-faint`.
fn kind_icon(item: &Item) -> &'static Icon {
    match item {
        Item::Command(_) => &SQUARE_TERMINAL,
        Item::Session { .. } => &MESSAGE_SQUARE,
        Item::File { .. } => &FILE_TEXT,
        Item::Model { .. } => &CPU,
    }
}

/// `ShortcutCaps`: the key caps of a command, or "Current" with a check for the current model.
fn caps(item: &Item, mac: bool, index: usize) -> Option<El> {
    let c = colors();
    match item {
        Item::Model { current: true, .. } => Some(
            row()
                .key(format!("palette-current-{index}"))
                .shrink_by(0.0)
                .items_center()
                .gap(rem(0.25))
                .child(icon(&CHECK, 12.0).color(c.faint))
                .child(text("Current").font(font(11.0, 400.0)).color(c.faint).single_line()),
        ),
        Item::Command(cmd) if !cmd.shortcut.is_empty() => {
            let keys = rank::shortcut_caps(cmd.shortcut, mac).into_iter().enumerate().map(|(i, cap)| {
                // `rounded border border-edge/60 px-1.5 py-0.5 text-ui-11 leading-none text-faint`.
                el().key(format!("palette-cap-{index}-{i}"))
                    .px(rem(0.375))
                    .py(rem(0.125))
                    .radius(rem(0.25))
                    .border(1.0, c.edge.alpha(0.6))
                    .border_layout()
                    .a11y_hidden()
                    .child(text(cap).font(font(11.0, 400.0).lh(11.0)).color(c.faint).single_line())
            });
            Some(
                row()
                    .key(format!("palette-caps-{index}"))
                    .shrink_by(0.0)
                    .items_center()
                    .gap(rem(0.125))
                    .label(rank::shortcut_text(cmd.shortcut, mac))
                    .children(keys),
            )
        }
        _ => None,
    }
}

/// One row: `flex items-center gap-2.5 px-3 py-1.5 text-ui-12.5`. Active: `bg-panel2 text-txt`.
/// Else `text-muted hover:bg-panel2/50`.
fn item_row<S: ShellHost>(item: &Item, index: usize, is_active: bool, mac: bool) -> El {
    let c = colors();
    let label = text(item.label().to_owned())
        .key(format!("palette-label-{index}"))
        .font(font(ROW_SIZE, 400.0))
        .color(if is_active { c.txt } else { c.muted })
        .single_line()
        .truncate()
        .min_w(0.0)
        .shrink_by(0.01);
    let detail = Some(item.detail()).filter(|d| !d.is_empty()).map(|d| {
        // `ml-2 text-ui-11 text-faint`, on the baseline of the label.
        text(d.to_owned())
            .key(format!("palette-detail-{index}"))
            .font(font(11.0, 400.0))
            .color(c.faint)
            .single_line()
            .truncate()
            .min_w(0.0)
            .ml(rem(0.5))
            .mt(1.0)
    });
    let body = row().key(format!("palette-text-{index}")).grow(1.0).min_w(0.0).items_center().clip_x().child(label).children(detail);
    let run_item = item.clone();
    let r = row()
        .key(row_key(index))
        .role("option")
        .label(item.label().to_owned())
        .a11y_selected(is_active)
        .focusable(true)
        .w_full()
        .items_center()
        .gap(rem(0.625))
        .px(rem(0.75))
        .py(rem(0.375))
        .cursor(rune::Cursor::Default)
        .focus_ring(2.0, -2.0, c.accent)
        .on_hover_change(move |s: &mut S, inside: bool, _tx: &mut Tx| {
            if inside && active(s.shell()) != index {
                s.act(Action::Local(ACTIVE.into(), json!(index)));
            }
        })
        .on_press(move |s: &mut S, tx: &mut Tx| {
            run(s, &run_item, false, tx);
            tx.instant();
        })
        .child(icon(kind_icon(item), 14.0).color(c.faint).shrink_by(0.0))
        .child(body)
        .children(caps(item, mac, index));
    if is_active { r.fill(c.panel2) } else { r.hover(c.panel2.alpha(0.5)).hover_motion(fade(), fade()) }
}

/// A section title: `px-3 pb-1 pt-2 text-ui-11 font-medium text-faint`.
fn section_title(section: &Section) -> El {
    el().key(format!("palette-section-{}", section.id))
        .w_full()
        .px(rem(0.75))
        .pt(rem(0.5))
        .pb(rem(0.25))
        .child(text(section.title).font(font(11.0, 500.0)).color(colors().faint).single_line())
}

/// The heights of the list parts, for `max-h-96` (the list is as tall as its rows, up to 24 rem).
fn section_title_h() -> f32 {
    rem(0.75) + 11.0 * 1.5
}
fn row_h() -> f32 {
    rem(0.75) + ROW_SIZE * 1.5
}

/// The results list: `max-h-96 overflow-y-auto py-1`.
fn list<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let shell = s.shell();
    let q = query(s);
    let secs = rank::sections(&q, &sources(shell, &q));
    let at = active(shell);
    let mac = is_mac(shell);
    let mut body = col().key("palette-list-body").w_full().py(rem(0.25));
    let mut height = rem(0.5);
    // The backend lists a part of the files of a large project (`truncated`).
    let files_cut = !q.trim().is_empty() && shell.get_error(FILES).is_none() && shell.get(FILES).is_some_and(|v| v["truncated"] == true);
    if secs.iter().all(|x| x.items.is_empty()) {
        let msg = if searching(shell, &q) { "Searching sessions..." } else { "No matches" };
        body = body.child(
            el().key("palette-empty")
                .role("status")
                .w_full()
                .px(rem(0.75))
                .py(rem(0.625))
                .child(text(msg).font(font(12.0, 400.0)).color(c.muted).single_line()),
        );
        height += rem(1.25) + 18.0;
    } else {
        let mut index = 0;
        for sec in &secs {
            body = body.child(section_title(sec));
            height += section_title_h();
            for item in &sec.items {
                body = body.child(item_row::<S>(item, index, index == at, mac));
                height += row_h();
                index += 1;
            }
        }
    }
    if files_cut {
        body = body.child(
            el().key("palette-files-cut")
                .w_full()
                .px(rem(0.75))
                .py(rem(0.375))
                .child(text("The project is large. Some files are not in this search.").font(font(11.0, 400.0)).color(c.faint).single_line().truncate()),
        );
        height += rem(0.75) + 11.0 * 1.5;
    }
    let shown = height.min(rem(24.0));
    el().key("palette-list-box")
        .role("listbox")
        .label("Results")
        .w_full()
        .h(shown)
        .child(marionette_ui::scroll::scroller::<S>(LIST_KEY, body))
}

/// The hint row: `flex items-center gap-3 border-t border-edge/50 px-3 py-1.5 text-ui-11
/// text-faint`.
fn footer(mac: bool) -> El {
    let c = colors();
    let t = |k: &str, s: String| text(s).key(format!("palette-hint-{k}")).font(font(11.0, 400.0)).color(c.faint).single_line();
    let modk = rank::shortcut_caps(&["mod"], mac).remove(0);
    row()
        .key("palette-footer")
        .w_full()
        .items_center()
        .gap(rem(0.75))
        .px(rem(0.75))
        .py(rem(0.375))
        .border_sides([1.0, 0.0, 0.0, 0.0], c.edge.alpha(0.5))
        .border_layout()
        .child(t("move", "\u{2191}\u{2193} to move".into()))
        .child(t("open", "Enter to open".into()))
        .child(t("close", "Esc to close".into()))
        .child(el().grow(1.0))
        .child(t("toggle", format!("{modk}K toggles")))
}

/// The slot: the palette modal while it is open.
pub fn view<S: ShellHost>(s: &S) -> Option<El> {
    if !is_open(s.shell()) {
        return None;
    }
    let (edge, panel) = modal::panel_colors();
    // `w-full max-w-xl rounded-lg border border-edge bg-panel shadow-2xl overflow-hidden`.
    let popup = col()
        .key("palette")
        .w_full()
        .max_w(rem(36.0))
        .radius(marionette_ui::tokens::RADIUS_LG)
        .border(1.0, edge)
        .border_layout()
        .fill(panel)
        .shadow(25.0, 50.0, Color::BLACK.alpha(0.25))
        .clip_rounded(marionette_ui::tokens::RADIUS_LG)
        .on_key_preview(on_key::<S>)
        .child(input(s))
        .child(list(s))
        .child(footer(is_mac(s.shell())));
    // `bg-black/55`, `pt-[18vh] px-4`.
    let spec = modal::Spec::new(modal::PALETTE, "Command palette")
        .backdrop(Some(0.55))
        .place(modal::Place::Top { top: viewport().1 * 0.18, side: rem(1.0) });
    Some(modal::view::<S>(&spec, popup))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A host that applies `Local` and records the other actions.
    #[derive(Default)]
    struct Fake {
        shell: marionette_ui::Shell,
        field: TextEdit,
        acts: Vec<Action>,
    }

    impl ShellHost for Fake {
        fn shell(&self) -> &marionette_ui::Shell {
            &self.shell
        }
        fn act(&mut self, action: Action) {
            match action {
                Action::Local(k, v) => {
                    self.shell.local.insert(k, v);
                }
                other => self.acts.push(other),
            }
        }
        fn field(&self, _: &str) -> Option<&TextEdit> {
            Some(&self.field)
        }
        fn field_mut(&mut self, _: &str) -> &mut TextEdit {
            &mut self.field
        }
    }

    fn commands(s: &Fake) -> Vec<String> {
        s.acts.iter().filter_map(|a| if let Action::Command(c) = a { Some(c.clone()) } else { None }).collect()
    }

    fn opened(s: &Fake) -> Vec<String> {
        s.acts.iter().filter_map(|a| if let Action::Board(BoardOp::Open(t)) = a { Some(t.clone()) } else { None }).collect()
    }

    /// A failed read of the files shows no file, not the files of the project before.
    #[test]
    fn a_failed_file_read_shows_no_files() {
        let mut s = Fake::default();
        s.shell.store_get(FILES.into(), Ok(json!({"files": ["src/main.rs"]})));
        assert_eq!(sources(&s.shell, "").files.len(), 1);
        s.shell.store_get(FILES.into(), Err("no workspace".into()));
        assert!(sources(&s.shell, "").files.is_empty());
    }

    /// The Escape of an input method ends its text and leaves the palette open.
    #[test]
    fn escape_in_a_composition_keeps_the_palette_open() {
        let mut s = Fake::default();
        modal::open(&mut s, modal::PALETTE, None);
        let mut rt = rune::Runtime::new(s, |s: &Fake, _: &mut rune::Cx<Fake>| view(s).unwrap_or_else(el), (900.0, 700.0), rune::Env::new(true, 1.0));
        rt.frame(0.0);
        rt.update(|_, tx| tx.focus_when_shown(INPUT_KEY, true));
        rt.frame(0.5);
        rt.ime(rune::Ime::Enabled);
        for (text, open) in [("ab", true), ("", false)] {
            rt.ime(rune::Ime::Preedit(text.into(), None, Vec::new()));
            rt.frame(1.0);
            assert_eq!(rt.state.field.is_composing(), open);
            // As the app: its own handler first, then the view.
            let esc = KeyEvent { key: Key::Escape, mods: Default::default() };
            let mut took = false;
            rt.update(|s, tx| took = modal::on_key_capture(s, &esc, tx));
            if !took {
                rt.key(esc);
            }
            assert_eq!(is_open(&rt.state.shell), open);
        }
    }

    /// The three app routes take the palette ids as their names, and the palette closes.
    #[test]
    fn app_commands_go_to_the_app_routes_and_close() {
        for id in ["compact-now", "clear-transcript", "switch-model"] {
            let mut s = Fake::default();
            modal::open(&mut s, modal::PALETTE, None);
            assert!(is_open(&s.shell));
            let cmd = rank::COMMANDS.iter().find(|c| c.id == id).copied().unwrap();
            run(&mut s, &Item::Command(cmd), true, &mut Tx::default());
            assert_eq!(commands(&s), vec![id.to_owned()]);
            assert!(!is_open(&s.shell), "{id} left the palette open");
        }
    }

    /// Open MCP opens the State card and asks it to show the MCP section. Open State does not.
    #[test]
    fn open_mcp_reveals_the_mcp_section() {
        let mut s = Fake::default();
        run_command(&mut s, "open-mcp");
        assert_eq!(s.shell.local(shell::REVEAL_STATE), Some(&json!("mcp")));
        assert_eq!(opened(&s), vec!["state".to_owned()]);
        let mut s = Fake::default();
        run_command(&mut s, "open-state");
        assert!(s.shell.local(shell::REVEAL_STATE).is_none());
        assert_eq!(opened(&s), vec!["state".to_owned()]);
    }
}
