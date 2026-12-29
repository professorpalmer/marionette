//! The session context menu of the rail and the session fork dialog.
//!
//! React sources: `LeftRail.tsx` (`handleContextMenu`, the `MenuPanel` with Fork session, Stop,
//! Rename, Copy transcript ID, Export, Archive and Delete) and `SessionFork.tsx` (the dialog in
//! the shared `Modal`).
//!
//! The fork preview and the fork itself both post to `/api/session/fork`:
//! `{session_id, preview: true}` gives `{revision, boundaries}`, and
//! `{session_id, event_id, revision, request_id}` gives the child session.

use marionette_ui::modal::{self, Spec};
use marionette_ui::row_edits::{ARCHIVE, DELETE, RENAME as RENAME_PATH};
use marionette_ui::tokens::{self, colors, rem};
use marionette_ui::{Action, SessionInfo, ShellHost};
use rune::{Align, El, EscapeBand, Key, KeyEvent, OverlayTarget, Side, TextStyle, Tx, col, el, row, text};
use serde_json::{Value, json};

/// `shell.local` key: the key of the Yes or No item that has the focus (`data-highlighted`).
const HIGHLIGHT: &str = "rail.menu_highlight";

/// `shell.local` key: the open context menu `{id, title, x, y, archived, running, confirm}`.
pub const MENU: &str = "rail.menu";
/// `shell.local` key: the fork dialog state (React `ForkState`, plus the session).
pub const FORK: &str = "rail.fork";
/// The modal id of the fork dialog.
pub const MODAL: &str = "fork";
/// The fork route (preview and create).
pub const FORK_PATH: &str = "/api/session/fork";
/// `api.interruptSession`: `{session_id}`.
pub(crate) const INTERRUPT: &str = "/api/session/interrupt";
/// `shell.local` key: the id of the session whose title is in the rename field (React
/// `renamingId`).
pub const RENAME: &str = "rail.rename";
/// The rename field (React `renamingTitle`).
const RENAME_FIELD: &str = "rail.rename_title";
/// `shell.local` key: the rename post that waits for its reply, `{id, title}`.
const RENAME_POST: &str = "rail.rename_post";
/// The key of the rename field.
pub const RENAME_INPUT: &str = "rail-rename-input";
/// `shell.local` key: the export that waits for its payload, `{id, format, path}`.
const EXPORT: &str = "rail.export";

/// The same-window layer of the rail menu (as the header menus).
const MENUS: OverlayTarget = OverlayTarget::new("marionette.rail.menus");
/// The window layer of the fork dialog.
const DIALOG: OverlayTarget = OverlayTarget::new("marionette.rail.dialog");

/// The key of the title button of session row `id`: the context menu trigger, which gets the
/// focus back when the menu or the dialog closes (React `contextTrigger`).
pub fn trigger_key(id: &str) -> String {
    format!("session-open:{id}")
}

/// `text-sm` of the dialog: 0.875 rem on a 1.25 rem line, with the body letter spacing.
fn text_sm(weight: f32) -> TextStyle {
    tokens::ui(rem(0.875), weight).lh(rem(1.25)).tracking(marionette_ui::settings::body_tracking())
}

/// Text with no size class: the body size (`0.8125rem`) on its 1.5 line.
fn text_body() -> TextStyle {
    tokens::ui(tokens::body_size(), 400.0).lh(tokens::body_size() * 1.5).tracking(marionette_ui::settings::body_tracking())
}

/// `text-ui-12` of the menu.
fn menu_font(weight: f32) -> TextStyle {
    tokens::ui(12.0, weight).lh(18.0).tracking(marionette_ui::settings::body_tracking())
}

fn local<'a, S: ShellHost>(s: &'a S, k: &str) -> Option<&'a Value> {
    s.shell().local(k).filter(|v| !v.is_null())
}

fn set<S: ShellHost>(s: &mut S, k: &str, v: Value) {
    s.act(Action::Local(k.into(), v));
}

/// `El::data` of a rail row that has a context menu: the folder head or the session row.
#[derive(Clone)]
pub enum MenuTarget {
    Folder(String),
    Session(SessionInfo),
}

/// `El::data` of the two menu panels. A right-click on an open menu does nothing.
struct InMenu;

/// Opens the menu of the row under a right-click as the button goes down: Chromium fires
/// `contextmenu` on the press on macOS, and a Rune `on_secondary_press` waits for the release.
/// The menu backdrop is not modal, so this also runs while a menu is open. A right-click on
/// another row then moves the menu there, and a right-click on no row closes it.
pub fn on_menu_press<S: ShellHost>(rail: El) -> El {
    rail.on_any_press(|_: &mut S, button: rune::PointerButton, p: rune::PointerEvent, tx: &mut Tx| {
        if button != rune::PointerButton::Secondary {
            return;
        }
        let at = [p.window_x, p.window_y];
        tx.elements_at(at[0], at[1], move |s: &mut S, stack, tx| {
            for picked in &stack {
                if picked.data::<InMenu>().is_some() {
                    return;
                }
                match picked.data::<MenuTarget>() {
                    Some(MenuTarget::Folder(repo)) => return open_folder_menu(s, repo, at),
                    Some(MenuTarget::Session(x)) => {
                        tx.focus_when_shown(trigger_key(&x.id), false);
                        return open_menu(s, x, at);
                    }
                    None => {}
                }
            }
            if local(s, MENU).is_some() {
                close_menu(s, tx, false);
            }
            if local(s, FOLDER_MENU).is_some() {
                close_folder_menu(s);
            }
        });
    })
}

/// True while the menu of the session `id` is open: the release of the right-click that opened
/// it does not open it again at the release point.
pub fn menu_open_for<S: ShellHost>(s: &S, id: &str) -> bool {
    local(s, MENU).is_some_and(|m| m["id"] == id)
}

/// True while the menu of the folder `path` is open.
pub fn folder_menu_open_for<S: ShellHost>(s: &S, path: &str) -> bool {
    local(s, FOLDER_MENU).is_some_and(|m| m["path"] == path)
}

/// Opens the context menu of a session row at window point `(x, y)` (`handleContextMenu`).
pub fn open_menu<S: ShellHost>(s: &mut S, x: &SessionInfo, at: [f32; 2]) {
    let running = menu_running(&crate::status::runners(s.shell()), x);
    set(s, FOLDER_MENU, Value::Null);
    set(s, "rail.confirm", Value::Null);
    set(
        s,
        MENU,
        json!({
            "id": x.id, "title": x.title, "x": at[0], "y": at[1],
            "archived": x.raw["archived"].as_bool().unwrap_or(false),
            "running": running,
            "forked_from": x.raw["forked_from"],
            "confirm": false,
        }),
    );
}

/// `running: runners[s.id] === "running"`: the runner feed of every session. A row of the
/// Sessions tab has no `busy` flag, so the feed decides. The local turn of this app counts too.
pub fn menu_running(runners: &serde_json::Map<String, Value>, x: &SessionInfo) -> bool {
    x.busy || runners.get(&x.id).and_then(Value::as_str) == Some("running")
}

fn close_menu<S: ShellHost>(s: &mut S, tx: &mut Tx, give_focus: bool) {
    let id = local(s, MENU).and_then(|m| m["id"].as_str()).map(str::to_owned);
    set(s, MENU, Value::Null);
    // `onContextOpenChange(false)` clears the delete question of the row too.
    set(s, "rail.confirm", Value::Null);
    set(s, HIGHLIGHT, Value::Null);
    if give_focus && let Some(id) = id {
        tx.focus_when_shown(trigger_key(&id), false);
    }
}

/// A random request id (React `crypto.randomUUID()`).
fn request_id(seed: u64) -> String {
    let nanos = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
    let h = format!("{:032x}", nanos ^ ((seed as u128) << 64) ^ 0x9e37_79b9_7f4a_7c15_f39c_c060_5bd1_e995);
    format!("{}-{}-4{}-a{}-{}", &h[0..8], &h[8..12], &h[13..16], &h[17..20], &h[20..32])
}

fn seq<S: ShellHost>(s: &mut S) -> u64 {
    let n = s.shell().local("rail.fork_seq").and_then(Value::as_u64).unwrap_or(0) + 1;
    set(s, "rail.fork_seq", json!(n));
    n
}

/// `preview()`: the loading state and the preview post.
fn preview<S: ShellHost>(s: &mut S) {
    let Some(mut f) = local(s, FORK).cloned() else { return };
    if s.shell().is_posting(FORK_PATH) {
        return;
    }
    let n = seq(s);
    f["kind"] = json!("loading");
    f["op"] = json!("preview");
    f["seq"] = json!(n);
    let id = f["id"].clone();
    set(s, "rail.fork_select", Value::Null);
    set(s, FORK, f);
    s.act(Action::ForgetPost(FORK_PATH.into()));
    s.act(Action::Post { path: FORK_PATH.into(), body: json!({"session_id": id, "preview": true}) });
}

/// `create()`: the creating state and the fork post.
fn create<S: ShellHost>(s: &mut S) {
    let Some(mut f) = local(s, FORK).cloned() else { return };
    if f["kind"] != "ready" || f["event_id"].as_i64().unwrap_or(0) == 0 || s.shell().is_posting(FORK_PATH) {
        return;
    }
    let n = seq(s);
    f["kind"] = json!("creating");
    f["op"] = json!("create");
    f["seq"] = json!(n);
    f["error"] = Value::Null;
    let body = json!({"session_id": f["id"], "event_id": f["event_id"], "revision": f["preview"]["revision"], "request_id": f["request_id"]});
    set(s, "rail.fork_select", Value::Null);
    set(s, FORK, f);
    s.act(Action::ForgetPost(FORK_PATH.into()));
    s.act(Action::Post { path: FORK_PATH.into(), body });
}

/// Opens the fork dialog for the session of the open menu and starts the preview.
fn open_fork<S: ShellHost>(s: &mut S) {
    let Some(m) = local(s, MENU).cloned() else { return };
    set(s, MENU, Value::Null);
    set(s, "rail.confirm", Value::Null);
    set(s, "rail.fork_select", Value::Null);
    let id = m["id"].as_str().unwrap_or("").to_owned();
    set(s, FORK, json!({"id": id, "title": m["title"], "forked_from": m["forked_from"], "kind": "closed"}));
    modal::open(s, MODAL, Some(&trigger_key(&id)));
    preview(s);
}

/// The elements that apply the replies of the fork post, the rename post and the export read,
/// each once (as `kit::settle` of the Advanced page).
pub fn settle<S: ShellHost>(s: &S) -> Vec<El> {
    [settle_fork(s), settle_rename(s), settle_export(s)].into_iter().flatten().collect()
}

/// The fork post. None while no reply waits.
fn settle_fork<S: ShellHost>(s: &S) -> Option<El> {
    let f = local(s, FORK)?.clone();
    if !matches!(f["kind"].as_str(), Some("loading" | "creating")) || s.shell().is_posting(FORK_PATH) {
        return None;
    }
    let reply = s.shell().posted(FORK_PATH)?.clone();
    let tag = f["seq"].as_u64().unwrap_or(0);
    Some(el().key(format!("rail-fork-settle-{tag}")).size(0.0, 0.0).on_mount(move |s: &mut S, tx: &mut Tx| {
        s.act(Action::ForgetPost(FORK_PATH.into()));
        let Some(mut now) = local(s, FORK).cloned() else { return };
        if now["seq"] != f["seq"] {
            return;
        }
        let message = |e: &str, fallback: &str| {
            let m = backend_error(e);
            if m.is_empty() { fallback.to_owned() } else { m }
        };
        match (f["op"].as_str(), &reply) {
            (Some("preview"), Ok(v)) => {
                let last = v["boundaries"].as_array().and_then(|b| b.last()).and_then(|b| b["event_id"].as_i64()).unwrap_or(0);
                now["kind"] = json!("ready");
                now["preview"] = v.clone();
                now["event_id"] = json!(last);
                now["request_id"] = json!(request_id(tag));
                now["error"] = Value::Null;
            }
            (Some("preview"), Err(e)) => {
                now["kind"] = json!("error");
                now["message"] = json!(message(e, "Could not load fork boundaries."));
            }
            (_, Ok(v)) => {
                now["kind"] = json!("created");
                now["child"] = v.clone();
                // React focuses "Create another fork" while the dialog is open.
                // `:focus-visible` after a key press.
                let ring = tx.focus_visible();
                tx.focus_when_shown("fork-another", ring);
                s.act(Action::Refresh(crate::BANK.into()));
            }
            (_, Err(e)) => {
                now["kind"] = json!("ready");
                now["error"] = json!(message(e, "Could not create fork."));
            }
        }
        set(s, FORK, now);
    }))
}

/// `beginSessionRename`: the row becomes the rename field with the title in it.
pub(crate) fn begin_rename<S: ShellHost>(s: &mut S, tx: &mut Tx, id: &str, title: &str) {
    *s.field_mut(RENAME_FIELD) = rune::TextEdit::new(if title.is_empty() { "Untitled" } else { title });
    set(s, RENAME, json!(id));
    tx.focus_when_shown(RENAME_INPUT, false);
}

/// `handleRenameSubmit`: an empty title only closes the field. Else the row shows the new title
/// at once and the rename posts.
fn submit_rename<S: ShellHost>(s: &mut S) {
    let Some(id) = local(s, RENAME).and_then(Value::as_str).map(str::to_owned) else { return };
    let title = s.field(RENAME_FIELD).map(|f| f.text.trim().to_owned()).unwrap_or_default();
    set(s, RENAME, Value::Null);
    if title.is_empty() {
        return;
    }
    set(s, RENAME_POST, json!({"id": id, "title": title}));
    s.act(Action::ForgetPost(RENAME_PATH.into()));
    s.act(Action::Post { path: RENAME_PATH.into(), body: json!({"session": id, "title": title}) });
}

/// The rename reply. An error shows `Could not rename the session: <error>` (the shell gives the
/// row its old title back).
fn settle_rename<S: ShellHost>(s: &S) -> Option<El> {
    let post = local(s, RENAME_POST)?.clone();
    if s.shell().is_posting(RENAME_PATH) {
        return None;
    }
    let reply = s.shell().posted(RENAME_PATH)?.clone();
    let id = post["id"].as_str().unwrap_or("").to_owned();
    Some(el().key(format!("rail-rename-settle-{id}")).size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| {
        s.act(Action::ForgetPost(RENAME_PATH.into()));
        set(s, RENAME_POST, Value::Null);
        if let Err(e) = &reply {
            let m = backend_error(e);
            s.act(Action::Notice(if m.is_empty() { "Could not rename the session".into() } else { format!("Could not rename the session: {m}") }));
        }
    }))
}

/// The rename field in place of the row of session `x` while it is renamed: `w-full bg-bg
/// border border-accent rounded px-2 py-1 text-ui-12 text-txt focus:outline-none`, with the
/// focus. Enter or a blur saves. Escape closes it.
pub fn rename_row<S: ShellHost>(s: &S, x: &SessionInfo) -> Option<El> {
    if local(s, RENAME).and_then(Value::as_str) != Some(x.id.as_str()) {
        return None;
    }
    let c = colors();
    let edit = s.field(RENAME_FIELD).cloned().unwrap_or_default();
    let field = rune::text_input(&edit, menu_font(400.0))
        .key(RENAME_INPUT)
        .label("Rename session")
        .color(c.txt)
        .caret(c.txt, c.accent.alpha(0.3))
        .single_line()
        .w_full()
        .min_w(0.0)
        .px(rem(0.5))
        .py(rem(0.25))
        .radius(rem(0.25))
        .fill(c.bg)
        .border(1.0, c.accent)
        .border_layout()
        .on_edit(|s: &mut S| s.field_mut(RENAME_FIELD))
        .on_submit(|s: &mut S, _tx: &mut Tx| submit_rename(s))
        .on_focus_change(|s: &mut S, focused: bool, _tx: &mut Tx| {
            if !focused {
                submit_rename(s);
            }
        });
    // Escape closes the field and posts nothing, as React. Rune runs `on_escape` before the blur
    // of the field, and the empty title makes that blur post nothing.
    let row = el().key(format!("session:{}", x.id)).w_full().child(field).on_escape(|s: &mut S, _tx: &mut Tx| {
        *s.field_mut(RENAME_FIELD) = rune::TextEdit::new("");
        set(s, RENAME, Value::Null);
    });
    Some(row)
}

/// `handleExport`: reads the export payload at the React path. The export records the reply
/// count of the path (`Shell::get_seq`) and waits for the next reply, so a reply equal to an
/// earlier one (the same payload, the same error) still settles the export.
fn start_export<S: ShellHost>(s: &mut S, id: &str, format: &str) {
    let path = format!("/api/sessions/export?session={}&format=json", encode(id));
    let seq = s.shell().get_seq(&path);
    set(s, EXPORT, json!({"id": id, "format": format, "path": path, "seq": seq}));
    s.act(Action::Refresh(path));
}

/// Percent-encoding of a query value (`encodeURIComponent`).
fn encode(v: &str) -> String {
    const KEEP: &[u8] = b"-_.!~*'()";
    v.bytes().map(|b| if b.is_ascii_alphanumeric() || KEEP.contains(&b) { (b as char).to_string() } else { format!("%{b:02X}") }).collect()
}

/// The export payload: a save dialog with the React file name, then the file. The notice is
/// `Exported MD · <id>`, or the error.
fn settle_export<S: ShellHost>(s: &S) -> Option<El> {
    let e = local(s, EXPORT)?.clone();
    let path = e["path"].as_str()?.to_owned();
    if s.shell().get_seq(&path) <= e["seq"].as_u64().unwrap_or(0) {
        return None;
    }
    let reply: Result<Value, String> = match (s.shell().get_error(&path), s.shell().get(&path)) {
        (Some(err), _) => Err(err.to_owned()),
        (None, Some(v)) => Ok(v.clone()),
        _ => return None,
    };
    Some(el().key(format!("rail-export-settle-{path}")).size(0.0, 0.0).on_mount(move |s: &mut S, tx: &mut Tx| {
        set(s, EXPORT, Value::Null);
        let sid = e["id"].as_str().unwrap_or("").to_owned();
        let format = e["format"].as_str().unwrap_or("md").to_owned();
        let payload = match reply.clone() {
            Ok(v) => v,
            Err(err) => {
                let m = backend_error(&err);
                s.act(Action::Notice(if m.is_empty() { "Export failed".into() } else { m }));
                return;
            }
        };
        let (name, body) = export_file(&payload, &sid, &format);
        let id = transcript_id(&payload, &sid);
        let options = rune::FileDialogOptions { title: "Export session".into(), file_name: Some(name), ..Default::default() };
        tx.save_file(options, move |s: &mut S, answer, _tx: &mut Tx| match answer {
            Ok(Some(to)) => s.act(Action::Notice(match std::fs::write(&to, body.as_bytes()) {
                Ok(()) => format!("Exported {} \u{b7} {id}", format.to_uppercase()),
                Err(err) => format!("Export failed: {err}"),
            })),
            Ok(None) => {}
            Err(err) => s.act(Action::Notice(format!("Export failed: {err}"))),
        });
    }))
}

/// `transcriptIdOf`.
fn transcript_id(p: &Value, fallback: &str) -> String {
    [&p["transcript_id"], &p["session_id"]]
        .into_iter()
        .filter_map(Value::as_str)
        .find(|v| !v.is_empty())
        .unwrap_or(fallback)
        .trim()
        .to_owned()
}

/// `sanitizeExportFilenamePart`.
fn file_part(v: &str) -> String {
    let mut out = String::new();
    for ch in v.chars() {
        let ch = if ch.is_ascii_alphanumeric() || ch == '-' || ch == '_' { ch } else { '_' };
        if !(ch == '_' && out.ends_with('_')) {
            out.push(ch);
        }
    }
    let out = out.trim_matches(|c| c == '_' || c == '-').to_owned();
    if out.is_empty() { "session".into() } else { out }
}

/// `sessionExportFilename` and the file text: `JSON.stringify(payload, null, 2)` or
/// `formatSessionExportMarkdown`.
fn export_file(p: &Value, fallback: &str, format: &str) -> (String, String) {
    let id = transcript_id(p, fallback);
    let title = p["title"].as_str().filter(|t| !t.is_empty());
    let id_part = file_part(&id);
    let title_part = file_part(title.unwrap_or("session"));
    let ext = if format == "json" { "json" } else { "md" };
    let name = if title_part.eq_ignore_ascii_case(&id_part) { format!("{id_part}.{ext}") } else { format!("{title_part}-{id_part}.{ext}") };
    if format == "json" {
        return (name, serde_json::to_string_pretty(p).unwrap_or_default());
    }
    let stamp = |v: &Value| match v.as_f64().filter(|t| t.is_finite()) {
        Some(t) => {
            let l = rune::time::LocalTime::at((t * 1000.0) as i64);
            format!("{}-{:02}-{:02} {:02}:{:02}:{:02}", l.year, l.month, l.day, l.hour, l.minute, l.second)
        }
        None => "Unknown".into(),
    };
    let relpath = p["transcript_relpath"].as_str().map(str::trim).filter(|r| !r.is_empty()).map(str::to_owned).unwrap_or_else(|| format!("transcripts/{id_part}.json"));
    let mut lines = vec![
        format!("# {}", title.unwrap_or("Unknown Session")),
        String::new(),
        format!("**Transcript ID:** {id}  "),
        format!("**Session ID:** {id}  "),
        format!("**On disk:** `{relpath}`  "),
        format!("**Created:** {}  ", stamp(&p["created"])),
        format!("**Exported:** {}", stamp(&p["exported_at"])),
        String::new(),
    ];
    for m in p["messages"].as_array().into_iter().flatten() {
        let mut role = m["role"].as_str().unwrap_or("").chars();
        let role: String = role.next().map(|c| c.to_uppercase().chain(role).collect()).unwrap_or_default();
        let content = match &m["content"] {
            Value::String(t) => t.clone(),
            Value::Null => String::new(),
            v => v.to_string(),
        };
        lines.extend([format!("## {role}"), String::new(), content, String::new()]);
    }
    (name, lines.join("\n"))
}

/// The backend `error` field at the end of a client error text (`"<path>: HTTP 409: <error>"`).
/// React shows `err.message`, which is that field.
pub fn backend_error(e: &str) -> String {
    match e.rfind(": HTTP ") {
        Some(i) => {
            let rest = &e[i + 7..];
            rest.find(": ").map(|j| rest[j + 2..].trim().to_owned()).unwrap_or_else(|| rest.trim().to_owned())
        }
        None => e.trim().to_owned(),
    }
}

/// `MENU_ITEM_CLASS`: `w-full text-left px-3 py-1.5 hover:bg-panel2 text-txt`.
fn item<S: ShellHost>(key: &str, label: &str, ink: rune::Color, weight: f32, on: impl Fn(&mut S, &mut Tx) + 'static) -> El {
    let c = colors();
    row()
        .key(key.to_owned())
        .role("menuitem")
        .label(label.to_owned())
        .focusable(true)
        .press_on_return()
        .w_full()
        .px(rem(0.75))
        .py(rem(0.375))
        .min_h(rem(0.75) + 18.0)
        .items_center()
        .cursor(rune::Cursor::Pointer)
        .hover(c.panel2)
        .on_press(on)
        .child(text(label.to_owned()).key(format!("{key}-text")).font(menu_font(weight)).color(ink).single_line())
}

/// The Yes or No item of a menu question: `font-bold` or plain, underlined while it has the
/// focus (`data-[highlighted]:underline`).
fn confirm_item<S: ShellHost>(key: &'static str, label: &str, ink: rune::Color, weight: f32, lit: &str) -> El {
    let mut e = text(label.to_owned())
        .key(key.to_owned())
        .role("menuitem")
        .label(label.to_owned())
        .focusable(true)
        .press_on_return()
        .cursor(rune::Cursor::Pointer)
        .font(menu_font(weight))
        .color(ink)
        .single_line()
        .on_focus_change(move |s: &mut S, on: bool, _tx: &mut Tx| {
            let now = local(s, HIGHLIGHT).and_then(Value::as_str) == Some(key);
            if on && !now {
                set(s, HIGHLIGHT, json!(key));
            } else if !on && now {
                set(s, HIGHLIGHT, Value::Null);
            }
        });
    if lit == key {
        e = e.spans(vec![rune::Span { underline: Some(ink), ..rune::Span::new(0, label.len()) }]);
    }
    e
}

/// The item with the focus. `confirmNoRef.current?.focus()`: "No" (`no`) has it when the
/// question opens, until another item takes it.
fn lit_item<S: ShellHost>(s: &S, no: &str) -> String {
    local(s, HIGHLIGHT).and_then(Value::as_str).unwrap_or(no).to_owned()
}

fn separator(key: &str) -> El {
    el().key(key.to_owned()).w_full().h(1.0).my(rem(0.25)).fill(colors().edge)
}

/// The context menu while it is open: a zero size anchor at the press point, the scrim and the
/// menu.
pub fn menu<S: ShellHost>(s: &S) -> Option<El> {
    let m = local(s, MENU)?.clone();
    let c = colors();
    let id = m["id"].as_str().unwrap_or("").to_owned();
    let title = m["title"].as_str().unwrap_or("").to_owned();
    let (x, y) = (m["x"].as_f64().unwrap_or(0.0) as f32, m["y"].as_f64().unwrap_or(0.0) as f32);
    let running = m["running"].as_bool().unwrap_or(false);
    let archived = m["archived"].as_bool().unwrap_or(false);
    let anchor = el().key("rail-menu-anchor").absolute(x, y).size(0.0, 0.0);
    let mut items = vec![item::<S>("rail-menu-fork", "Fork session", c.txt, 400.0, |s, _tx| open_fork(s))];
    if running {
        let sid = id.clone();
        items.push(item::<S>("rail-menu-stop", "Stop", c.txt, 400.0, move |s, tx| {
            // `api.interruptSession(id)`.
            s.act(Action::Post { path: INTERRUPT.into(), body: json!({"session_id": sid}) });
            close_menu(s, tx, false);
        }));
        items.push(separator("rail-menu-sep-0"));
    }
    let (sid, stitle) = (id.clone(), title.clone());
    items.push(item::<S>("rail-menu-rename", "Rename", c.txt, 400.0, move |s, tx| {
        close_menu(s, tx, false);
        begin_rename(s, tx, &sid, &stitle);
    }));
    items.push(separator("rail-menu-sep-1"));
    let sid = id.clone();
    items.push(item::<S>("rail-menu-copy", "Copy transcript ID", c.txt, 400.0, move |s, tx| {
        close_menu(s, tx, true);
        let id = sid.clone();
        tx.copy_then(sid.clone(), move |s: &mut S, res, _tx: &mut Tx| {
            s.act(Action::Notice(if res.is_ok() { format!("Copied transcript ID {id}") } else { "Could not copy transcript ID".into() }));
        });
    }));
    for (k, label) in [("md", "Export as Markdown"), ("json", "Export as JSON")] {
        let sid = id.clone();
        items.push(item::<S>(&format!("rail-menu-export-{k}"), label, c.txt, 400.0, move |s, tx| {
            close_menu(s, tx, true);
            start_export(s, &sid, k);
        }));
    }
    items.push(separator("rail-menu-sep-2"));
    let sid = id.clone();
    items.push(item::<S>("rail-menu-archive", if archived { "Unarchive" } else { "Archive" }, c.txt, 400.0, move |s, tx| {
        close_menu(s, tx, false);
        s.act(Action::Post { path: ARCHIVE.into(), body: json!({"session": sid, "archived": !archived}) });
    }));
    items.push(separator("rail-menu-sep-3"));
    if m["confirm"].as_bool().unwrap_or(false) {
        let sid = id.clone();
        let lit = lit_item(s, "rail-menu-no");
        let small = |key: &'static str, label: &str, ink: rune::Color, weight: f32| confirm_item::<S>(key, label, ink, weight, &lit);
        let yes = small("rail-menu-yes", "Yes", c.risk, 700.0).on_press(move |s: &mut S, tx: &mut Tx| {
            close_menu(s, tx, false);
            s.act(Action::Post { path: DELETE.into(), body: json!({"id": sid}) });
        });
        let no = small("rail-menu-no", "No", c.muted, 400.0).autofocus().on_press(|s: &mut S, _tx: &mut Tx| {
            if let Some(mut m) = local(s, MENU).cloned() {
                m["confirm"] = json!(false);
                set(s, MENU, m);
            }
            set(s, "rail.confirm", Value::Null);
        });
        items.push(
            row()
                .key("rail-menu-confirm")
                .w_full()
                .px(rem(0.75))
                .py(rem(0.375))
                .items_center()
                .justify_between()
                .gap(rem(0.5))
                .fill(c.panel2.alpha(0.5))
                .child(text(if running { "Stop and delete?" } else { "Delete?" }).key("rail-menu-ask").font(menu_font(500.0)).color(c.muted).single_line())
                .child(row().key("rail-menu-yes-no").gap(rem(0.5)).child(yes).child(no)),
        );
    } else {
        items.push(item::<S>("rail-menu-delete", "Delete", c.risk, 500.0, |s, _tx| {
            if let Some(mut m) = local(s, MENU).cloned() {
                // `setConfirmDeleteId`: the row behind the menu asks too.
                if let Some(id) = m["id"].as_str() {
                    set(s, "rail.confirm", json!(id));
                }
                set(s, HIGHLIGHT, Value::Null);
                m["confirm"] = json!(true);
                set(s, MENU, m);
            }
        }));
    }
    let panel = col()
        .key("rail-menu")
        .role("menu")
        .data(InMenu)
        .label(format!("{title} actions"))
        .min_w(150.0)
        .py(rem(0.25))
        .fill(c.panel)
        .border(1.0, c.edge)
        .border_layout()
        .radius(rem(0.25))
        // `shadow-lg`: 0 10px 15px -3px and 0 4px 6px -4px at black 0.1.
        .shadow(10.0, 15.0, rune::Color::BLACK.alpha(0.1))
        .children(items)
        .escape_band(EscapeBand::POPOVER)
        .on_escape(|s: &mut S, tx: &mut Tx| {
            tx.instant();
            close_menu(s, tx, true);
        })
        .anchored_fit("rail-menu-anchor", Side::Bottom, Align::Start, 0.0);
    let scrim = el()
        .key("rail-menu-scrim")
        .anchored_backdrop("rail-menu-anchor")
        .w_full()
        .h_full()
        .focusable(false)
        .hover_passes_below()
        .press_focuses_below()
        .a11y_hidden()
        .on_press(|s: &mut S, tx: &mut Tx| {
            tx.instant();
            close_menu(s, tx, false);
        });
    Some(at_window("rail-menu-host", anchor, scrim, panel))
}

/// The anchor, the scrim and the menu in the window layer: the press point is a window point, and
/// the rail does not start at the window origin while the computer access strip shows.
fn at_window(key: &'static str, anchor: El, scrim: El, panel: El) -> El {
    el().key(key).size(0.0, 0.0).absolute(0.0, 0.0).portal(MENUS, anchor).portal(MENUS, scrim).portal(MENUS, panel)
}

/// `shell.local` key: the open folder menu `{path, x, y, confirm}` (React `projectContextMenu`
/// and `confirmForgetPath`).
pub const FOLDER_MENU: &str = "rail.folder_menu";
/// `api.forgetWorkspace(path)`: `{path}` gives `{ok, recents, cleared_active, repo}`.
pub const FORGET: &str = "/api/workspace/forget";
/// `shell.local` key: the folder that the forget post in flight removes.
pub const FORGETTING: &str = "rail.forgetting";

/// Opens the menu of folder row `path` at window point `(x, y)` (`handleProjectContextMenu`).
/// Home has no menu: it is a pin, not a recent folder.
pub fn open_folder_menu<S: ShellHost>(s: &mut S, path: &str, at: [f32; 2]) {
    set(s, MENU, Value::Null);
    set(s, "rail.confirm", Value::Null);
    set(s, HIGHLIGHT, Value::Null);
    set(s, FOLDER_MENU, json!({"path": path, "x": at[0], "y": at[1], "confirm": false}));
}

fn close_folder_menu<S: ShellHost>(s: &mut S) {
    set(s, FOLDER_MENU, Value::Null);
    set(s, HIGHLIGHT, Value::Null);
}

/// The folder menu while it is open: "Remove from list", then "Remove?" with Yes and No. Yes
/// posts the forget. The app follows the reply (`handleForgetProject`).
pub fn folder_menu<S: ShellHost>(s: &S) -> Option<El> {
    let m = local(s, FOLDER_MENU)?.clone();
    let c = colors();
    let path = m["path"].as_str().unwrap_or("").to_owned();
    let (x, y) = (m["x"].as_f64().unwrap_or(0.0) as f32, m["y"].as_f64().unwrap_or(0.0) as f32);
    let anchor = el().key("rail-fmenu-anchor").absolute(x, y).size(0.0, 0.0);
    let body = if m["confirm"].as_bool().unwrap_or(false) {
        let lit = lit_item(s, "rail-fmenu-no");
        let yes = confirm_item::<S>("rail-fmenu-yes", "Yes", c.accent, 700.0, &lit).on_press(move |s: &mut S, _tx: &mut Tx| {
            close_folder_menu(s);
            // `setExpandedProjects`: the folder forgets its open state.
            if let Some(mut open) = s.shell().local(crate::OPEN).and_then(Value::as_object).cloned() {
                open.retain(|k, _| !crate::same_path(k, &path));
                set(s, crate::OPEN, Value::Object(open));
            }
            set(s, FORGETTING, json!(path));
            s.act(Action::ForgetPost(FORGET.into()));
            s.act(Action::Post { path: FORGET.into(), body: json!({"path": path}) });
        });
        let no = confirm_item::<S>("rail-fmenu-no", "No", c.muted, 400.0, &lit).autofocus().on_press(|s: &mut S, _tx: &mut Tx| {
            if let Some(mut m) = local(s, FOLDER_MENU).cloned() {
                m["confirm"] = json!(false);
                set(s, FOLDER_MENU, m);
            }
        });
        row()
            .key("rail-fmenu-confirm")
            .w_full()
            .px(rem(0.75))
            .py(rem(0.375))
            .items_center()
            .justify_between()
            .gap(rem(0.5))
            .fill(c.panel2.alpha(0.5))
            .child(text("Remove?").key("rail-fmenu-ask").font(menu_font(500.0)).color(c.muted).single_line())
            .child(row().key("rail-fmenu-yes-no").gap(rem(0.5)).child(yes).child(no))
    } else {
        item::<S>("rail-fmenu-remove", "Remove from list", c.txt, 400.0, |s, _tx| {
            if let Some(mut m) = local(s, FOLDER_MENU).cloned() {
                set(s, HIGHLIGHT, Value::Null);
                m["confirm"] = json!(true);
                set(s, FOLDER_MENU, m);
            }
        })
    };
    let panel = col()
        .key("rail-fmenu")
        .role("menu")
        .data(InMenu)
        .label("Project actions")
        .min_w(150.0)
        .py(rem(0.25))
        .fill(c.panel)
        .border(1.0, c.edge)
        .border_layout()
        .radius(rem(0.25))
        .shadow(10.0, 15.0, rune::Color::BLACK.alpha(0.1))
        .child(body)
        .escape_band(EscapeBand::POPOVER)
        .on_escape(|s: &mut S, tx: &mut Tx| {
            tx.instant();
            close_folder_menu(s);
        })
        .anchored_fit("rail-fmenu-anchor", Side::Bottom, Align::Start, 0.0);
    let scrim = el()
        .key("rail-fmenu-scrim")
        .anchored_backdrop("rail-fmenu-anchor")
        .w_full()
        .h_full()
        .focusable(false)
        .hover_passes_below()
        .press_focuses_below()
        .a11y_hidden()
        .on_press(|s: &mut S, tx: &mut Tx| {
            tx.instant();
            close_folder_menu(s);
        });
    Some(at_window("rail-fmenu-host", anchor, scrim, panel))
}

/// The `SessionFork.tsx` button: `min-h-8 px-2 rounded text-sm text-txt hover:bg-panel2
/// focus-visible:outline-accent disabled:opacity-50`.
fn button<S: ShellHost>(key: &str, label: &str, disabled: bool, on: impl Fn(&mut S, &mut Tx) + 'static) -> El {
    let c = colors();
    let b = row()
        .key(key.to_owned())
        .role("button")
        .label(label.to_owned())
        .min_h(rem(2.0))
        .px(rem(0.5))
        .items_center()
        .radius(rem(0.25))
        .child(text(label.to_owned()).key(format!("{key}-text")).font(text_sm(400.0)).color(c.txt).single_line());
    if disabled {
        return b.opacity(0.5).disabled(true);
    }
    b.focusable(true).press_on_return().cursor(rune::Cursor::Pointer).hover(c.panel2).focus_ring(2.0, -2.0, c.accent).on_press(on)
}

/// The boundary select: `w-full min-h-8 rounded bg-panel text-txt border border-edge`. A press
/// or Enter opens the list of the boundaries under it.
fn select<S: ShellHost>(f: &Value, open: bool, disabled: bool) -> El {
    let c = colors();
    let label_of = |b: &Value| {
        let l = b["label"].as_str().filter(|l| !l.is_empty()).unwrap_or("Message");
        format!("{}: {} - {l}", b["event_id"], b["role"].as_str().unwrap_or(""))
    };
    let boundaries = f["preview"]["boundaries"].as_array().cloned().unwrap_or_default();
    let shown = boundaries.iter().find(|b| b["event_id"] == f["event_id"]).map(label_of).unwrap_or_default();
    let toggle = |s: &mut S| {
        let now = s.shell().local("rail.fork_select").and_then(Value::as_bool).unwrap_or(false);
        set(s, "rail.fork_select", json!(!now));
    };
    let mut head = row()
        .key("fork-select")
        .role("combobox")
        .label("Fork after saved message")
        .w_full()
        .min_h(rem(2.0))
        .items_center()
        .pl(4.0)
        // Chromium draws the arrow 8 px wide and 4.5 px high, with its right end 4.5 px inside
        // the border (measured on the reference at 2x). The icon path fills 14/24 of its box.
        .pr(0.65)
        .radius(rem(0.25))
        .fill(c.panel)
        .border(1.0, c.edge)
        .border_layout()
        .child(text(shown).key("fork-select-value").font(text_body()).color(c.txt).single_line().truncate().grow(1.0).shrink().min_w(0.0))
        .child(rune::icon(&CHEVRON, 13.7).key("fork-select-arrow").color(c.txt));
    if disabled {
        return head.opacity(0.5).disabled(true);
    }
    head = head.focusable(true).focus_ring(2.0, -2.0, c.accent).on_press(move |s: &mut S, _tx: &mut Tx| toggle(s));
    let mut out = el().key("fork-select-box").w_full().child(head);
    if open {
        let items: Vec<El> = boundaries
            .iter()
            .map(|b| {
                let id = b["event_id"].clone();
                row()
                    .key(format!("fork-option-{id}"))
                    .role("option")
                    .label(label_of(b))
                    .w_full()
                    .px(4.0)
                    .py(2.0)
                    .hover(c.accent.alpha(0.25))
                    .child(text(label_of(b)).font(text_body()).color(c.txt).single_line())
                    .on_press(move |s: &mut S, _tx: &mut Tx| {
                        if let Some(mut f) = local(s, FORK).cloned() {
                            f["event_id"] = id.clone();
                            f["kind"] = json!("ready");
                            f["request_id"] = json!(request_id(id.as_u64().unwrap_or(0)));
                            set(s, FORK, f);
                        }
                        set(s, "rail.fork_select", json!(false));
                    })
            })
            .collect();
        // The popup sits in the middle of the window, so a quarter of the height stays inside it.
        let rows = col().key("fork-select-scroll").w_full().max_h(tokens::viewport().1 * 0.25).scroll(rune::ScrollSpec::default()).children(items);
        out = out.child(col().key("fork-select-list").role("listbox").w_full().py(2.0).radius(rem(0.25)).fill(c.panel2).border(1.0, c.edge).border_layout().child(rows).absolute(0.0, rem(2.0) + 2.0).paint_order(10));
    }
    out
}

static CHEVRON: rune::Icon = rune::Icon {
    name: "rail-fork-select-arrow",
    view: 24.0,
    body: r#"<path d="m6 9 6 6 6-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// The window key handler before the one of the modal: Escape closes only the open list of the
/// fork dialog. Returns true when it took the key.
pub fn on_key_capture<S: ShellHost>(s: &mut S, ev: &KeyEvent, tx: &mut Tx) -> bool {
    let open = modal::is_open_id(s.shell(), MODAL) && local(s, "rail.fork_select").and_then(Value::as_bool) == Some(true);
    if !open || ev.key != Key::Escape || ev.mods != Default::default() {
        return false;
    }
    set(s, "rail.fork_select", Value::Null);
    tx.instant();
    true
}

fn close_dialog<S: ShellHost>(s: &mut S, tx: &mut Tx) {
    // The focus that goes back shows its ring when keys drive (`:focus-visible`): the ring shows
    // already, or a key pressed the control that closes.
    modal::close(s, tx.focus_visible() || tx.by_keys());
    set(s, "rail.fork_select", Value::Null);
    tx.instant();
}

/// The fork dialog over the window, while it is open.
pub fn dialog<S: ShellHost>(s: &S, sessions: &[SessionInfo], bank: &[Value]) -> Option<El> {
    if !modal::is_open_id(s.shell(), MODAL) {
        return None;
    }
    let f = local(s, FORK)?.clone();
    let c = colors();
    let id = f["id"].as_str().unwrap_or("").to_owned();
    let title = f["title"].as_str().unwrap_or("").to_owned();
    let kind = f["kind"].as_str().unwrap_or("closed").to_owned();

    // The rail sessions and the bank rows (`sessions` + `bankSessions`), by id.
    let mut rows: Vec<(String, String, Value)> = sessions.iter().map(|x| (x.id.clone(), x.title.clone(), x.raw["forked_from"].clone())).collect();
    for b in bank {
        let bid = b["id"].as_str().unwrap_or("").to_owned();
        if !bid.is_empty() && !rows.iter().any(|r| r.0 == bid) {
            rows.push((bid, b["title"].as_str().unwrap_or("").to_owned(), b["forked_from"].clone()));
        }
    }
    let mut content: Vec<El> = Vec::new();
    let origin = &f["forked_from"];
    if let Some(parent_id) = origin["parent_id"].as_str() {
        let at = origin["at_event_id"].clone();
        let mut line = row().key("fork-origin").w_full().flex_wrap().items_center().child(text("Forked from ").key("fork-origin-lead").font(text_sm(400.0)).color(c.muted).single_line());
        match rows.iter().find(|r| r.0 == parent_id) {
            Some((pid, ptitle, _)) => {
                let pid = pid.clone();
                line = line.child(button::<S>("fork-parent", ptitle, false, move |s, tx| {
                    close_dialog(s, tx);
                    s.act(Action::OpenSession(pid.clone()));
                }));
            }
            None => line = line.child(text(format!("{parent_id} (not in this list)")).key("fork-parent-missing").font(text_sm(400.0)).color(c.muted).single_line()),
        }
        content.push(line.child(text(format!(" at saved message {at}")).key("fork-origin-at").font(text_sm(400.0)).color(c.muted).single_line()));
    }
    let mut children: Vec<(String, String)> = rows.iter().filter(|r| r.2["parent_id"].as_str() == Some(id.as_str())).map(|r| (r.0.clone(), r.1.clone())).collect();
    if kind == "created" {
        let child = &f["child"];
        let cid = child["id"].as_str().unwrap_or("").to_owned();
        if !children.iter().any(|r| r.0 == cid) {
            children.push((cid, child["title"].as_str().unwrap_or("").to_owned()));
        }
    }
    if !children.is_empty() {
        let buttons: Vec<El> = children
            .into_iter()
            .map(|(cid, ctitle)| {
                button::<S>(&format!("fork-child-{cid}"), &format!("Open {ctitle}"), false, move |s, tx| {
                    close_dialog(s, tx);
                    s.act(Action::OpenSession(cid.clone()));
                })
            })
            .collect();
        content.push(row().key("fork-children").role("group").label("Child sessions").w_full().flex_wrap().gap(rem(0.5)).children(buttons));
    }
    let status = |key: &str, t: &str| text(t.to_owned()).key(key.to_owned()).role("status").font(text_sm(400.0)).color(c.muted).wrap();
    let alert = |key: &str, t: &str| text(t.to_owned()).key(key.to_owned()).role("alert").font(text_body()).color(c.txt).wrap();
    match kind.as_str() {
        "closed" => content.push(button::<S>("fork-start", "Fork session", false, |s, _tx| preview(s))),
        "loading" => content.push(status("fork-loading", "Loading saved boundaries...")),
        "error" => {
            content.push(alert("fork-error", f["message"].as_str().unwrap_or("")));
            content.push(row().key("fork-retry-row").child(button::<S>("fork-retry", "Retry loading boundaries", false, |s, tx| {
                // The button leaves while the boundaries load, so the focus goes to the popup.
                let ring = tx.focus_visible();
                tx.focus_when_shown("fork-popup", ring);
                preview(s);
            })));
        }
        "ready" | "creating" => {
            let creating = kind == "creating";
            content.push(text("Copies saved history through this message. Unsaved running work is excluded. Files in the workspace remain shared.").key("fork-help").font(text_sm(400.0)).color(c.muted).wrap());
            let empty = f["preview"]["boundaries"].as_array().is_none_or(Vec::is_empty);
            let mut line = row().key("fork-actions").w_full().flex_wrap().items_center();
            if empty {
                content.push(text("No saved boundary is available yet.").key("fork-empty").role("status").font(text_body()).color(c.txt).wrap());
            } else {
                content.push(text("Fork after saved message").key("fork-select-label").font(text_sm(400.0)).color(c.txt).single_line());
                let open = s.shell().local("rail.fork_select").and_then(Value::as_bool).unwrap_or(false);
                content.push(select::<S>(&f, open, creating));
                line = line.child(button::<S>("fork-create", if creating { "Creating fork..." } else { "Create fork" }, creating, |s, _tx| create(s)));
            }
            line = line
                .child(button::<S>("fork-refresh", "Refresh boundaries", creating, |s, _tx| preview(s)))
                .child(button::<S>("fork-cancel", "Cancel", creating, |s, tx| close_dialog(s, tx)));
            if creating {
                line = line.child(status("fork-saving", "Saving child session..."));
            }
            content.push(line);
            if kind == "ready"
                && let Some(e) = f["error"].as_str()
            {
                content.push(alert("fork-create-error", e));
            }
        }
        "created" => {
            content.push(text("Fork created.").key("fork-created").role("status").font(text_body()).color(c.txt).wrap());
            content.push(row().key("fork-another-row").child(button::<S>("fork-another", "Create another fork", false, |s, _tx| preview(s))));
        }
        _ => {}
    }
    let section = col()
        .key("fork-section")
        .role("region")
        .label(format!("Fork {title}"))
        .w_full()
        .gap(rem(0.5))
        .padding(rem(0.5))
        .radius(rem(0.25))
        .border(1.0, c.edge)
        .border_layout()
        .children(content);
    let header = row()
        .key("fork-header")
        .w_full()
        .items_center()
        .justify_between()
        .gap(rem(0.5))
        .mb(rem(0.75))
        .child(text(format!("Fork {title}")).key("fork-title").role("heading").font(text_sm(600.0)).color(c.txt).truncate().shrink().min_w(0.0))
        .child(button::<S>("fork-close", "Close", false, |s, tx| close_dialog(s, tx)).label(format!("Close Fork {title}")).autofocus());
    let (window_w, window_h) = tokens::viewport();
    let (edge, fill) = modal::panel_colors();
    let popup = col()
        .key("fork-popup")
        .w(480.0_f32.min(window_w - 32.0))
        .max_h(window_h - 32.0)
        .radius(rem(0.75))
        .fill(fill)
        .border(1.0, edge)
        .border_layout()
        .padding(rem(1.0))
        // Base UI's popup has `tabIndex=-1`: it takes the focus when the focused control leaves
        // (Retry), with the `focus-visible` outline of `index.css` (2 px, offset -2 px).
        .focusable(true)
        .tab_index(-1)
        .focus_ring(2.0, -2.0, c.accent)
        .child(header)
        .child(section);
    // The rail comes before the main column in the tree: without a paint order the main column
    // paints over the backdrop.
    let layer = modal::view::<S>(&Spec::new(MODAL, &format!("Fork {title}")), popup).paint_order(1000);
    Some(el().key("rail-fork-host").size(0.0, 0.0).absolute(0.0, 0.0).portal(DIALOG, layer))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn backend_error_takes_the_error_field() {
        assert_eq!(backend_error("/api/session/fork: HTTP 409: Session is busy."), "Session is busy.");
        assert_eq!(backend_error("connection refused"), "connection refused");
    }

    /// `sessionExportFilename` and `formatSessionExportMarkdown`.
    #[test]
    fn export_file_matches_react() {
        let p = json!({"transcript_id": "abc123", "title": "Login form, try 2!", "messages": [{"role": "user", "content": "hi"}, {"role": "assistant", "content": [{"type": "text"}]}]});
        let (name, md) = export_file(&p, "x", "md");
        assert_eq!(name, "Login_form_try_2-abc123.md");
        assert!(md.starts_with("# Login form, try 2!\n\n**Transcript ID:** abc123  \n"));
        assert!(md.ends_with("**On disk:** `transcripts/abc123.json`  \n**Created:** Unknown  \n**Exported:** Unknown\n\n## User\n\nhi\n\n## Assistant\n\n[{\"type\":\"text\"}]\n"));
        let (name, text) = export_file(&json!({"session_id": "abc123", "title": "abc123"}), "x", "json");
        assert_eq!(name, "abc123.json");
        assert_eq!(text, "{\n  \"session_id\": \"abc123\",\n  \"title\": \"abc123\"\n}");
        assert_eq!(encode("a b/c"), "a%20b%2Fc");
    }

    use marionette_ui::Shell;
    use rune::{Env, Runtime, TextEdit};

    #[derive(Default)]
    struct Fake {
        shell: Shell,
        field: TextEdit,
    }

    impl ShellHost for Fake {
        fn shell(&self) -> &Shell {
            &self.shell
        }
        fn act(&mut self, action: Action) {
            if let Action::Local(k, v) = action {
                self.shell.local.insert(k, v);
            }
        }
        fn field(&self, _: &str) -> Option<&TextEdit> {
            None
        }
        fn field_mut(&mut self, _: &str) -> &mut TextEdit {
            &mut self.field
        }
    }

    /// Two folder heads in a rail that holds the menu press observer and the folder menu.
    fn rail(s: &Fake, _: &mut rune::Cx<Fake>) -> El {
        let head = |path: &str| el().key(format!("head:{path}")).w(200.0).h(30.0).data(MenuTarget::Folder(path.into()));
        on_menu_press::<Fake>(col().key("rail").size(400.0, 300.0).gap(10.0).child(head("/a")).child(head("/b"))).children(folder_menu(s))
    }

    fn open_path(rt: &Runtime<Fake>) -> Option<String> {
        local(&rt.state, FOLDER_MENU).and_then(|m| m["path"].as_str()).map(str::to_owned)
    }

    /// The menu opens as the right button goes down, a right-click on another folder moves it
    /// there, and a right-click on no folder closes it.
    #[test]
    fn a_right_click_opens_moves_and_closes_the_folder_menu() {
        let mut rt = Runtime::new(Fake::default(), rail, (400.0, 300.0), Env::new(true, 1.0));
        let mut now = 0.0;
        // A frame at the same clock time does not lay out again.
        let mut frame = |rt: &mut Runtime<Fake>| {
            now += 0.1;
            rt.frame(now);
        };
        frame(&mut rt);
        let (ax, ay) = rt.find("head:/a").unwrap();
        let (bx, by) = rt.find("head:/b").unwrap();
        rt.secondary_down(ax, ay);
        frame(&mut rt);
        assert_eq!(open_path(&rt).as_deref(), Some("/a"), "opens on the press");
        rt.secondary_up(ax, ay);
        frame(&mut rt);
        assert_eq!(open_path(&rt).as_deref(), Some("/a"));
        rt.secondary_down(bx, by);
        frame(&mut rt);
        rt.secondary_up(bx, by);
        frame(&mut rt);
        assert_eq!(open_path(&rt).as_deref(), Some("/b"), "moves to the other folder");
        // A right-click on the open menu keeps it.
        let (mx, my) = rt.find("rail-fmenu").unwrap();
        rt.secondary_down(mx, my);
        frame(&mut rt);
        rt.secondary_up(mx, my);
        frame(&mut rt);
        assert_eq!(open_path(&rt).as_deref(), Some("/b"));
        rt.secondary_down(390.0, 290.0);
        frame(&mut rt);
        rt.secondary_up(390.0, 290.0);
        frame(&mut rt);
        assert_eq!(open_path(&rt), None, "closes on no folder");
    }

    /// The strip over the rail moves the rail down, and the menu still opens at the pointer.
    #[test]
    fn the_menu_opens_at_the_pointer_under_a_strip() {
        fn root(s: &Fake, cx: &mut rune::Cx<Fake>) -> El {
            let strip = s.shell.local("strip").and_then(Value::as_f64).unwrap_or(0.0) as f32;
            col().size(400.0, 400.0).child(el().key("strip").w(400.0).h(strip)).child(rail(s, cx))
        }
        let gap = |strip: f64| {
            let mut s = Fake::default();
            s.shell.local.insert("strip".into(), json!(strip));
            let mut rt = Runtime::new(s, root, (400.0, 400.0), Env::new(true, 1.0));
            rt.frame(0.1);
            let (x, y) = rt.find("head:/a").unwrap();
            rt.secondary_down(x, y);
            rt.frame(0.2);
            rt.secondary_up(x, y);
            rt.frame(0.3);
            rt.find("rail-fmenu").unwrap().1 - y
        };
        assert_eq!(gap(40.0), gap(0.0));
    }

    /// The fork dialog takes the place of the menu and its delete question, and Escape closes the
    /// open list first.
    #[test]
    fn the_fork_dialog_opens_clean_and_escape_closes_its_list() {
        let mut s = Fake::default();
        set(&mut s, MENU, json!({"id": "a", "title": "A"}));
        set(&mut s, "rail.confirm", json!("a"));
        set(&mut s, "rail.fork_select", json!(true));
        open_fork(&mut s);
        assert!(local(&s, "rail.confirm").is_none());
        assert!(local(&s, "rail.fork_select").is_none());
        let escape = KeyEvent { key: Key::Escape, mods: Default::default() };
        assert!(!on_key_capture(&mut s, &escape, &mut Tx::default()), "the modal takes Escape");
        set(&mut s, "rail.fork_select", json!(true));
        assert!(on_key_capture(&mut s, &escape, &mut Tx::default()));
        assert!(local(&s, "rail.fork_select").is_none());
        // Each step that takes the list off the screen shuts it.
        for step in [preview::<Fake>, create::<Fake>] {
            set(&mut s, FORK, json!({"id": "a", "kind": "ready", "event_id": 1}));
            set(&mut s, "rail.fork_select", json!(true));
            step(&mut s);
            assert!(!on_key_capture(&mut s, &escape, &mut Tx::default()));
        }
    }

    #[test]
    fn request_ids_have_the_uuid_shape() {
        let r = request_id(7);
        assert_eq!(r.len(), 36);
        assert_eq!(r.matches('-').count(), 4);
    }
}
