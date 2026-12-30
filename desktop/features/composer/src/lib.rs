//! The Marionette composer: the message field and its toolbar (Auto, Plan, model picker,
//! pilot reasoning, context ring, dictate, Send). Owner change: the worker reasoning picker
//! (`SwarmReasoningPicker`) is not in the toolbar; it stays in Settings > Safety. React source: `ComposerDock*.tsx`,
//! `PilotPicker.tsx`, `SwarmReasoningPicker.tsx` and the `.composer-*` classes of `index.css`.
//!
//! Sizes come from the computed styles of the React app. Sizes that React gives in rem scale with the window width.

use marionette_ui::tokens::{self, colors};
use marionette_ui::{Action, ShellHost};
use rune::tok::TextStyle;
use rune::{Color, El, Icon, KeyEvent, Shadow, Spring, TextEdit, Tx, col, el, icon, row, text};
use serde_json::{Value, json};
use std::collections::HashMap;
use std::sync::{Mutex, OnceLock};

mod activity;
pub mod attach;
mod clock;
pub mod compact;
pub use compact::{COMPACT_STATE, CompactRow, compact_row};
mod context_panel;
mod dictation;
pub mod dock;
mod edit_bar;
pub mod edit_flow;
pub mod pending_send;
pub mod mention;
pub mod queue;
pub mod quote_stack;
pub mod slash;
pub mod tools;

/// The session config (pilot `driver`, models, labels, worker effort; `api.ts:1781`), the
/// context use (`total` of `limit`; `api.ts:2521-2528`) and the model catalog (`CATALOG`).
const CONFIG: &str = "/api/config?session_id={session}";
pub const CONTEXT: &str = "/api/context/usage?session_id={session}";
/// The unsent drafts of the encrypted chats.
pub const SEALED_DRAFTS: &str = "/api/session/drafts";
pub const WANTS: &[&str] = &[CONFIG, CONTEXT, CATALOG, slash::COMMANDS, SEALED_DRAFTS];

/// What the composer needs from the app on top of the shell.
pub trait ComposerHost: ShellHost {
    fn edit(&self) -> &TextEdit;
    fn edit_mut(&mut self) -> &mut TextEdit;
    /// A turn runs in the active session.
    fn busy(&self) -> bool;
    /// Sends the field text as a new turn and clears the field.
    fn send(&mut self, tx: &mut Tx);
    /// Stops the running turn.
    fn stop(&mut self, tx: &mut Tx);
    /// Sends the field text into the running turn (`api.steerSession`). `interrupt`: stop the
    /// turn, then run the text next (`delivery_mode: "interrupt"`). The field clears when the
    /// backend takes it.
    fn steer(&mut self, _interrupt: bool, _tx: &mut Tx) {}
    /// Saves the field text to the prompt queue (`handleQueueAdd`). The field clears when the
    /// backend takes it.
    fn queue_add(&mut self, _tx: &mut Tx) {}
    /// A change of the prompt queue: remove, clear, reorder, or edit (copy to the field, then
    /// remove).
    fn queue_op(&mut self, _op: queue::Op, _tx: &mut Tx) {}
    /// The last queue error (`queueWriteError || queueLoadError`), if any.
    fn queue_error(&self) -> Option<String> {
        None
    }
    /// The images and files on the composer (uploaded, with their saved paths).
    fn images(&self) -> &[attach::Pasted] {
        &[]
    }
    /// Uploads an image, or a file when `document` (a paste or a drop). It shows in the tray when
    /// the upload is done.
    fn attach(&mut self, _name: String, _mime: &'static str, _bytes: std::sync::Arc<[u8]>, _document: bool, _tx: &mut Tx) {}
    /// Reads dropped or pasted files, then gives them to [`attach::finish_read`]. `run` blocks on
    /// the disk: a host with a worker thread runs it there and calls `finish_read` on the UI
    /// thread when it ends. The default runs both at once.
    fn read_files(&mut self, job: attach::ReadJob, tx: &mut Tx)
    where
        Self: Sized,
    {
        let done = job.run();
        attach::finish_read(self, done, tx);
    }
    /// Shows an upload error under the tray.
    fn upload_failed(&mut self, _error: String, _tx: &mut Tx) {}
    fn remove_image(&mut self, _index: usize) {}
    fn clear_images(&mut self) {}
    /// A press on an image tile of the tray (`onPreviewImage(path)`: the image lightbox of the
    /// saved `path`).
    fn preview_image(&mut self, _path: &str, _tx: &mut Tx) {}
    /// The last upload error, if any.
    fn upload_error(&self) -> Option<String> {
        None
    }
    /// The quote items of the composer, with the reply of the open row as it is typed.
    fn quotes(&self) -> Vec<marionette_wire::quoted::QuoteItem> {
        Vec::new()
    }
    /// The row whose reply field is open.
    fn open_quote(&self) -> Option<usize> {
        None
    }
    /// Opens the reply of a row, or closes the open one. The open reply goes to the store.
    fn set_open_quote(&mut self, _index: Option<usize>) {}
    /// The item at the index leaves the composer.
    fn remove_quote(&mut self, _index: usize) {}
    /// The state of "Edit message" (React `editingIndex`, `canRevertEdit`, `editBusy`,
    /// `editNotice`). The edit bar shows it.
    fn edit_flow(&self) -> &edit_flow::EditState {
        &edit_flow::IDLE
    }
    /// A press in the edit bar (Cancel, Revert?, Dismiss) or Escape in the field. The host steps
    /// the edit flow and runs its effects.
    fn edit_event(&mut self, _event: edit_flow::Event, _tx: &mut Tx) {}
    /// The Routines pane of the session tools panel (React `SchedulesPane`, which this client
    /// draws in the Advanced settings page). None: the panel names that page.
    fn routines_pane(&self) -> Option<El> {
        None
    }
    /// The jobs of the activity rail (React `metadataJobs(metadata)`, the `swarmLiveJobs` of
    /// `ComposerDock`). The rail draws only the rows without `metadata_only: true`.
    ///
    /// The default is empty on purpose: React draws no rail today. `metadataJobs` marks every
    /// row `metadata_only: true` (`lib/jobMetadataContext.tsx:155`, `:206`), the rail drops
    /// those rows (`ComposerActivityRail.tsx:21`), and an agent command session never makes a
    /// row alone (`composerStatusStackData.ts:201-222`). A list built here from `/api/jobs`
    /// would show a rail that React does not show.
    fn activity_jobs(&self) -> Vec<Value> {
        Vec::new()
    }
    /// Adds a local slash exchange to the active session (React `setItems([...p, user,
    /// assistant])`): the typed command as a user row, then the reply as an assistant row when
    /// there is one. The default has no user row, so it adds the reply only.
    fn local_exchange(&mut self, _user: &str, reply: Option<String>) {
        if let Some(r) = reply {
            self.act(Action::Say(r));
        }
    }
}

// Sizes (base.spec.json). React gives most sizes in rem, and the rem follows the window
// width (`tokens::root_font()`), so these are functions. Sizes that React gives in px stay
// numbers.

/// Dock padding: `0.125rem 1.5rem 0.75rem`.
fn dock_pt() -> f32 { tokens::rem(0.125) }
/// `px-6`, and `px-3` (0.75 rem) when the chat column is 520 px or less
/// (`@container (max-width: 520px) .composer-dock-shell`).
fn dock_px(pane: f32) -> f32 {
    if pane <= 520.0 { tokens::rem(0.75) } else { tokens::rem(1.5) }
}
fn dock_pb() -> f32 { tokens::rem(0.75) }
/// Card: `max-w-3xl` (48rem), `rounded-2xl` (1rem).
fn card_max_w() -> f32 { tokens::rem(48.0) }
fn card_radius() -> f32 { tokens::rem(1.0) }
/// Text field: `padding: 0.625rem 0.75rem 0.25rem`.
fn field_pt() -> f32 { tokens::rem(0.625) }
fn field_px() -> f32 { tokens::rem(0.75) }
fn field_pb() -> f32 { tokens::rem(0.25) }
/// The field grows with its lines up to this height, then scrolls (`max-h-[200px]`).
const FIELD_MAX_H: f32 = 200.0;
/// Space between the field and the toolbar: the line box gap under the inline textarea
/// (4.4, 5.3 and 5.5 px at 1024, 1280 and 1680 wide).
fn toolbar_mt() -> f32 { tokens::rem(0.345) }
/// Toolbar: `padding: 0 0.75rem 0.5rem`, gap 0.375rem.
fn toolbar_px() -> f32 { tokens::rem(0.75) }
fn toolbar_pb() -> f32 { tokens::rem(0.5) }
fn gap() -> f32 { tokens::rem(0.375) }
/// A Rune border is drawn inside the box and adds no layout size. A CSS border adds 1 px on
/// each side, so a bordered control adds this to its side padding.
const BORDER: f32 = 1.0;
/// The gap inside a button, between icon and label (`gap-1`).
fn inner_gap() -> f32 { tokens::rem(0.25) }
/// `px-2` and `px-2.5`.
fn px2() -> f32 { tokens::rem(0.5) }
fn px25() -> f32 { tokens::rem(0.625) }
/// Toolbar control heights (px in React): pills and pickers 22, mic and Send 20.
const CONTROL_H: f32 = 22.0;
const ACTION_H: f32 = 20.0;
/// `rounded-md` (0.375rem).
fn small_radius() -> f32 { tokens::rem(0.375) }

/// Type (base.spec.json `fontSize` / `fontWeight` / `lineHeight`). The field is
/// `text-[0.8125rem]` with line height 1.5 and the body letter spacing (0.005em), weight 400
/// and `text-txt`. The toolbar sizes are px in React.
fn field_type() -> TextStyle {
    let size = tokens::rem(0.8125);
    tokens::ui(size, 400.0).lh(size * 1.5).tracking(size * 0.005)
}
/// The letter spacing that every element gets from the body: `0.005em` of `0.8125rem`.
fn body(style: TextStyle) -> TextStyle {
    if style.tracking != 0.0 { style } else { style.tracking(tokens::rem(0.8125) * 0.005) }
}
const PILL_TYPE: TextStyle = tokens::ui(10.5, 500.0).lh(15.75);
const PICKER_TYPE: TextStyle = tokens::ui(11.0, 400.0).lh(16.5);
const CONTEXT_TYPE: TextStyle = tokens::mono(10.5, 400.0).lh(15.75);
const SEND_TYPE: TextStyle = tokens::ui(10.5, 600.0).lh(15.75);

/// The placeholder of the React textarea.
const PLACEHOLDER: &str = "Message the pilot...";
const PLACEHOLDER_AUTO: &str = "Give the pilot an objective...";

fn auto_mode<S: ShellHost>(s: &S) -> bool {
    s.shell().local(marionette_ui::shell::TURN_MODE).and_then(Value::as_str) == Some(marionette_ui::shell::MODE_AUTO)
}

/// The key of the field, for `tx.focus`.
pub const FIELD_KEY: &str = "composer-field";

// Icons: the lucide SVG source from ref-spec.json, at its 24 unit view box.

static ZAP: Icon = Icon {
    name: "lucide-zap",
    view: 24.0,
    body: r#"<path d="M4 14a1 1 0 0 1-.78-1.63l9.9-10.2a.5.5 0 0 1 .86.46l-1.92 6.02A1 1 0 0 0 13 10h7a1 1 0 0 1 .78 1.63l-9.9 10.2a.5.5 0 0 1-.86-.46l1.92-6.02A1 1 0 0 0 11 14z" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
static LIST_CHECKS: Icon = Icon {
    name: "lucide-list-checks",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M13 5h8"/><path d="M13 12h8"/><path d="M13 19h8"/><path d="m3 17 2 2 4-4"/><path d="m3 7 2 2 4-4"/></g>"#,
};
static CHEVRON_DOWN: Icon = Icon {
    name: "lucide-chevron-down",
    view: 24.0,
    body: r#"<path d="m6 9 6 6 6-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
static MIC: Icon = Icon {
    name: "lucide-mic",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19v3"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><rect x="9" y="2" width="6" height="13" rx="3"/></g>"#,
};
static SEND: Icon = Icon {
    name: "lucide-send",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14.536 21.686a.5.5 0 0 0 .937-.024l6.5-19a.496.496 0 0 0-.635-.635l-19 6.5a.5.5 0 0 0-.024.937l7.93 3.18a2 2 0 0 1 1.112 1.11z"/><path d="m21.854 2.147-10.94 10.939"/></g>"#,
};
static TERMINAL_SQUARE: Icon = Icon {
    name: "lucide-square-terminal",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m7 11 2-2-2-2"/><path d="M11 13h4"/><rect width="18" height="18" x="3" y="3" rx="2" ry="2"/></g>"#,
};
static SKIP_FORWARD: Icon = Icon {
    name: "lucide-skip-forward",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="5 4 15 12 5 20 5 4"/><line x1="19" x2="19" y1="5" y2="19"/></g>"#,
};
static SQUARE: Icon = Icon {
    name: "lucide-square",
    view: 24.0,
    body: r#"<rect x="5" y="5" width="14" height="14" rx="2" fill="currentColor"/>"#,
};

/// The check of "Keep thinking blocks": `Check size={9} strokeWidth={3}`.
static CHECK_BOLD: Icon = Icon {
    name: "lucide-check-bold",
    view: 24.0,
    body: r#"<path d="M20 6 9 17l-5-5" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
static SEARCH: Icon = Icon {
    name: "lucide-search",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m21 21-4.34-4.34"/><circle cx="11" cy="11" r="8"/></g>"#,
};
static CHECK: Icon = Icon {
    name: "lucide-check",
    view: 24.0,
    body: r#"<path d="M20 6 9 17l-5-5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

static BRAIN: Icon = Icon {
    name: "lucide-brain",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 18V5"/><path d="M15 13a4.17 4.17 0 0 1-3-4 4.17 4.17 0 0 1-3 4"/><path d="M17.598 6.5A3 3 0 1 0 12 5a3 3 0 1 0-5.598 1.5"/><path d="M17.997 5.125a4 4 0 0 1 2.526 5.77"/><path d="M18 18a4 4 0 0 0 2-7.464"/><path d="M19.967 17.483A4 4 0 1 1 12 18a4 4 0 1 1-7.967-.517"/><path d="M6 18a4 4 0 0 1-2-7.464"/><path d="M6.003 5.125a4 4 0 0 0-2.526 5.77"/></g>"#,
};
static KEY_ROUND: Icon = Icon {
    name: "lucide-key-round",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2.586 17.414A2 2 0 0 0 2 18.828V21a1 1 0 0 0 1 1h3a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h1a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h.172a2 2 0 0 0 1.414-.586l.814-.814a6.5 6.5 0 1 0-4-4z"/><circle cx="16.5" cy="7.5" r=".5" fill="currentColor"/></g>"#,
};

/// The pilot setup that waits for a session (React `pendingPilotSetup`, App.tsx): the model spec
/// and the reasoning level, each a JSON string. The app binds them when it makes the session.
pub const PENDING_MODEL: &str = "pilot.pending_model";
pub const PENDING_REASONING: &str = "pilot.pending_reasoning";

/// The model swap in flight (React `swap`: `setCurrent(m)` before `api.swapPilot`):
/// `{"spec", "session", "path", "seq"}`. While the reply count of `path` is `seq`, the picker
/// shows `spec`. The app reads the config again when the reply lands (`PILOT_SWAP`), and
/// [`swap_landed`] adds `config_seq`: the picker keeps `spec` until a config read names it.
const SWAP: &str = "pilot.swap";

/// The path prefix of the pilot swap read (`api.swapPilot`).
pub const PILOT_SWAP: &str = "/api/pilot?";

/// The session cache read of the pilot reasoning menu (`getSessionCache`), for "Keep thinking
/// blocks".
const SESSION_CACHE: &str = "/api/session/cache?session_id={session}";
const SESSION_CACHE_POST: &str = "/api/session/cache";

/// Local UI state keys: the hovered control, the open menu (`"model"` or `"effort"`), the
/// filter text of the model menu and the highlighted row of the open menu.
const HOVER_KEY: &str = "composer.hover";
const MENU_KEY: &str = "composer.menu";
const QUERY_KEY: &str = "composer.query";
const ACTIVE_KEY: &str = "composer.active";

/// The widths that the React container queries read (`index.css`): the chat column
/// (`.chat-column`) for the dock padding, and the card (`.composer-dock`) for the labels.
#[derive(Clone, Copy, Debug)]
struct Fit {
    pane: f32,
    card: f32,
}

impl Fit {
    /// From the last layout of the dock, which fills the chat column. Before the first layout:
    /// the widest look.
    fn read() -> Self {
        let pane = rune::memo::window_layout_with("composer", |r| (r[2] * 4.0).round() as i32).map_or(f32::INFINITY, |w| w as f32 / 4.0);
        Fit { pane, card: (pane - 2.0 * dock_px(pane)).min(card_max_w()) }
    }
    /// Auto and Plan show their words (`.composer-mode-label`, hidden at 600 px or less).
    fn mode_words(self) -> bool {
        self.card > 600.0
    }
    /// The context percent shows (`.composer-context-label`, hidden at 480 px or less).
    fn context_words(self) -> bool {
        self.card > 480.0
    }
    /// The Send word shows (`.composer-toolbar-send-label`, hidden at 420 px or less).
    fn send_words(self) -> bool {
        self.card > 420.0
    }
    /// `.pilot-picker-trigger-label` `max-width`.
    fn model_label_max(self) -> f32 {
        let rem = match self.card {
            w if w <= 360.0 => 5.25,
            w if w <= 420.0 => 6.5,
            w if w <= 480.0 => 7.5,
            w if w <= 560.0 => 8.0,
            _ => 10.625,
        };
        tokens::rem(rem)
    }
}

/// The pilot reasoning value: `truncate max-w-[90px]`.
const REASONING_VALUE_MAX: f32 = 90.0;

/// The composer dock at the bottom of the chat column.
pub fn view<S: ComposerHost>(s: &S) -> El {
    let data = Data::read(s);
    let fit = Fit::read();
    let card = col()
        .key("composer-card")
        .role("form")
        .w_full()
        .max_w(card_max_w())
        // The CSS border adds 1 px on each side. A Rune border adds no layout size.
        .padding(BORDER)
        .radius(card_radius())
        .fill(colors().panel2.alpha(0.8))
        // `border-edge` (computed rgb(44, 48, 54)).
        .border(1.0, colors().edge)
        // `shadow-lg shadow-black/20`: `0 10px 15px -3px`, `0 4px 6px -4px`.
        .box_shadow(Shadow { y: 10.0, blur: 15.0, spread: -3.0, color: Color::BLACK.alpha(0.2), ..Shadow::default() })
        .box_shadow(Shadow { y: 4.0, blur: 6.0, spread: -4.0, color: Color::BLACK.alpha(0.2), ..Shadow::default() })
        // A press on the empty part of the card puts the caret at the end of the text.
        .preserve_focus_on_press(true)
        .press_on_down()
        .on_press(|s: &mut S, tx: &mut Tx| {
            if !s.edit().focused {
                let end = s.edit().text.len();
                let e = s.edit_mut();
                e.set_selection(end, end);
                e.focused = true;
            }
            tx.focus(FIELD_KEY, false);        })
        // `handleComposerDrop`: a file or folder dropped on the card attaches or is mentioned.
        .on_drop_files(|s: &mut S, paths: &[std::path::PathBuf], tx: &mut Tx| {
            attach::attach_files(s, paths, tx);
        })
        .children(edit_bar::view(s))
        .children(context_panel::is_open(s).then(|| context_panel::view(s, data.usage.as_ref(), fit)))
        .children(attach::tray(s))
        .children(quote_stack::view(s))
        .child(field(s))
        .children(dictation::error_line(s).map(|e| e.mt(toolbar_mt())))
        .child(toolbar(s, &data, fit));
    let menu = match open_menu(s) {
        Some(Menu::Model) if data.picker && !data.needs_model => Some(model_menu(s, &data)),
        Some(Menu::Reasoning) if data.show_reasoning && data.picker && !data.needs_model => Some(reasoning_menu(s, &data)),
        _ => None,
    };
    let dock = col()
        .key("composer")
        .w_full()
        .pt(dock_pt())
        .px(dock_px(fit.pane))
        .pb(dock_pb())
        .center()
        // The dictation keys (`useDictation`). The key layer gives the shortcut and its release on
        // the whole window, as the React `window` listeners: it runs first when the focus is
        // outside the composer. No other area has a key layer; an open composer menu is a later
        // layer and runs the shortcut itself. Inside the composer, the preview runs first.
        .key_layer(dictation::on_shortcut::<S>)
        .key_layer_up(dictation::on_key_up::<S>)
        .on_key_preview(on_key_preview::<S>)
        .on_key_up(dictation::on_key_up::<S>)
        // `ComposerActivityRail`, `QueueRecoveryNotice`, then the queue (`ComposerDock.tsx:500`).
        .children(dock::view(s, card_max_w(), above_card(s)))
        .children(queue::notice(s, card_max_w()))
        .child(card)
        .children(slash::replies(s))
        .children(mention::terminal_hook(s))
        .children(mention::reopen_hook(s))
        .children(model_picker_hook(s))
        .children(save_hooks(s))
        .children(tools::view(s));
    // The slash menu and the mention list (`slashMatches`, `mentionSearch !== null`). They show
    // with no other menu open.
    let dock = match (menu.is_none(), mention::current(s)) {
        (true, mention::Trigger::Slash(q)) => dock.child(slash::refresh_hook::<S>(&q)).child(slash::view(s, &q)),
        (true, mention::Trigger::Mention { query, at }) => dock.children(mention::hooks(s, &query)).child(mention::view(s, &query, at)),
        _ => dock,
    };
    match menu {
        // The scrim closes the menu on a press outside it. It is mounted before the menu, so
        // the menu draws and takes presses above it.
        Some((trigger, surface)) => dock.child(scrim::<S>(trigger)).child(surface),
        None => dock,
    }
}

/// The activity rail, then the recovery notice and the queue.
fn above_card<S: ComposerHost>(s: &S) -> Option<El> {
    match (activity::view(s), queue::view(s)) {
        (None, q) => q,
        (Some(a), None) => Some(a),
        (Some(a), Some(q)) => Some(col().key("composer-above").w_full().child(a).child(q)),
    }
}

/// The keys that the composer takes before the focused element: the dictation keys, then
/// Escape of an open edit.
fn on_key_preview<S: ComposerHost>(s: &mut S, key: &KeyEvent, tx: &mut Tx) -> bool {
    dictation::on_key(s, key, tx) || suggest_key(s, key, tx) || edit_bar::on_escape(s, key, tx) || modified_enter(s, key, tx)
}

/// The keys of an open slash menu or mention list (`handleKeyDown`): Escape closes it, the
/// arrows move and Enter picks while it has rows.
fn suggest_key<S: ComposerHost>(s: &mut S, key: &KeyEvent, tx: &mut Tx) -> bool {
    if !s.edit().focused || open_menu(s).is_some() {
        return false;
    }
    let trigger = mention::current(s);
    if trigger == mention::Trigger::None {
        return false;
    }
    // React reads `e.key` only: a modifier does not change these keys.
    if key.key == rune::Key::Escape {
        let text = s.edit().text.clone();
        mention::dismiss(s, &text);
        tx.instant();
        return true;
    }
    match trigger {
        mention::Trigger::Slash(q) => slash::on_key(s, &q, key, tx),
        mention::Trigger::Mention { query, at } => mention::on_key(s, &query, at, key, tx),
        mention::Trigger::None => false,
    }
}

/// `OPEN_MODEL_PICKER` (`harness-open-model-picker`, `/model`): opens the model menu when the
/// picker shows, and clears the key.
fn model_picker_hook<S: ComposerHost>(s: &S) -> Option<El> {
    s.shell().local(marionette_ui::shell::OPEN_MODEL_PICKER).filter(|v| !v.is_null() && **v != json!(false))?;
    Some(el().key("composer-open-model-picker").size(0.0, 0.0).a11y_hidden().on_mount(|s: &mut S, _: &mut Tx| {
        s.act(Action::Local(marionette_ui::shell::OPEN_MODEL_PICKER.into(), Value::Null));
        let data = Data::read(s);
        if data.picker && !data.needs_model {
            s.act(Action::Local(MENU_KEY.into(), Value::String(Menu::Model.key().into())));
            s.act(Action::Local(ACTIVE_KEY.into(), json!(0)));
        }
    }))
}

/// A save of the reasoning level or of thinking retention that waits for its reply:
/// `{"reasoning": true, "retain": true}`.
const SAVES: &str = "composer.pilot_saves";
/// The notice of a failed save (React `showToast`).
const REASONING_FAILED: &str = "Reasoning setting failed -- try again";
const RETAIN_FAILED: &str = "Could not update thinking retention. Finish the turn and try again.";

fn mark_save<S: ShellHost>(s: &mut S, which: &str) {
    let mut v = s.shell().local(SAVES).filter(|v| v.is_object()).cloned().unwrap_or_else(|| json!({}));
    v[which] = json!(true);
    s.act(Action::Local(SAVES.into(), v));
}

/// The reply of a save: a failure shows a notice (`PilotPicker.tsx` lines 186-217); a reasoning
/// save that works tells the app that the config changed (`harness-config-changed`).
fn save_hooks<S: ComposerHost>(s: &S) -> Vec<El> {
    let shell = s.shell();
    let Some(v) = shell.local(SAVES) else { return Vec::new() };
    [("reasoning", PREFERENCES), ("retain", SESSION_CACHE_POST)]
        .into_iter()
        .filter(|(k, path)| v[*k] == true && !shell.is_posting(path) && shell.posted(path).is_some())
        .map(|(k, path)| {
            el().key(format!("composer-save-{k}")).size(0.0, 0.0).a11y_hidden().on_mount(move |s: &mut S, _: &mut Tx| {
                let mut v = s.shell().local(SAVES).cloned().unwrap_or_else(|| json!({}));
                v[k] = json!(false);
                s.act(Action::Local(SAVES.into(), v));
                let ok = s.shell().posted(path).is_some_and(Result::is_ok);
                match (k, ok) {
                    ("reasoning", true) => s.act(Action::Command("config-changed".into())),
                    ("reasoning", false) => s.act(Action::Notice(REASONING_FAILED.into())),
                    (_, false) => s.act(Action::Notice(RETAIN_FAILED.into())),
                    _ => {}
                }
            })
        })
        .collect()
}

/// `composerEnterAction` for Enter with Cmd, Ctrl or Alt in the field. While a turn runs:
/// Cmd/Ctrl+Enter queues the text, Alt+Enter interrupts the turn with it. With no turn, it
/// sends, as plain Enter does.
fn modified_enter<S: ComposerHost>(s: &mut S, key: &KeyEvent, tx: &mut Tx) -> bool {
    let m = key.mods;
    if key.key != rune::Key::Enter || m.shift || !(m.cmd || m.ctrl || m.alt) || !s.edit().focused {
        return false;
    }
    if tx.key_repeat() || dictation::active(s) {
        return true;
    }
    let busy = s.busy() || compact::compacting(s.shell());
    if !busy {
        if !slash::run(s, tx) {
            send_or_pick(s, tx);
        }
    } else if m.cmd || m.ctrl {
        // `handleQueueAdd` reads no slash command.
        if has_input(s) {
            s.queue_add(tx);
        }
    } else if !slash::run(s, tx) && has_input(s) {
        s.steer(true, tx);
    }
    true
}

/// The message field. Enter sends, Shift+Enter adds a line (Rune `text_input`).
fn field<S: ComposerHost>(s: &S) -> El {
    let style = field_type();
    let input = rune::text_input(s.edit(), style)
        .key(FIELD_KEY)
        .label("Message")
        .w_full()
        .pt(field_pt())
        .px(field_px())
        .pb(field_pb())
        .color(colors().txt)
        .placeholder(if auto_mode(s) { PLACEHOLDER_AUTO } else { PLACEHOLDER }, colors().faint)
        .caret(colors().txt, colors().accent.alpha(0.3))
        // The box is read-only while dictation runs (`readOnly={dictation.active}`).
        .read_only(dictation::active(s))
        .on_edit(S::edit_mut)
        // `spellCheck` of the textarea (on by default in Chromium).
        .spellcheck(true)
        .on_input_paste(attach::paste::<S>)
        .on_submit(|s: &mut S, tx: &mut Tx| {
            if tx.key_repeat() || dictation::active(s) {
                return;
            }
            submit(s, tx);
        });
    col()
        .key("composer-field-box")
        .w_full()
        .max_h(FIELD_MAX_H)
        .scroll(rune::ScrollSpec::default())
        .child(input)
        .children(dictation::apply_hook(s))
}

fn toolbar<S: ComposerHost>(s: &S, d: &Data, fit: Fit) -> El {
    let c = colors();
    // `.composer-toolbar-actions` (`flex: 1 1 auto`, `min-width: 0`): the pickers give up width
    // before the send group does.
    let mut left = row()
        .key("composer-left")
        .shrink()
        .gap(gap())
        .center_y()
        .child(pill::<S>(s, "auto", "Autopilot", &ZAP, fit.mode_words().then_some("Auto"), d.auto, c.warn, "toggle-autopilot"))
        .child(pill::<S>(s, "plan", "Plan mode", &LIST_CHECKS, fit.mode_words().then_some("Plan"), d.plan, c.accent, "toggle-plan-mode"));
    if d.needs_model {
        // `emptySessionContext(config).needsModel`: no key, plan or local model.
        left = left.child(connect::<S>(s));
    } else {
        // `PilotPicker` draws nothing with no picker config. Its two pills share one slot
        // (`pilot-picker-controls`, `gap-1`).
        // Owner change: the reasoning pill shows only the level ("High", not "Reasoning: High").
        if d.picker {
            let pilot = row()
                .key("composer-pilot")
                .shrink()
                .gap(tokens::rem(0.25))
                .center_y()
                .child(picker::<S>(s, Menu::Model, "Pilot model", &d.model_label, fit.model_label_max()))
                .children(d.show_reasoning.then(|| {
                    picker::<S>(s, Menu::Reasoning, "Pilot reasoning", effort_label(&d.reasoning), REASONING_VALUE_MAX)
                }));
            left = left.child(pilot);
        }
    }
    let left = left.children(processes::<S>(s)).child(context::<S>(s, d.context.as_ref(), fit.context_words()));
    let draft = has_input(s);
    let busy = s.busy() || compact::compacting(s.shell());
    // `.composer-toolbar-send[data-crowded]`: a running turn with a draft shows Queue,
    // Interrupt, Steer and Stop, so at 760 px or less the cluster shows icons only.
    let words = fit.send_words() && !(busy && draft && fit.card <= 760.0);
    let right = row()
        .key("composer-right")
        .gap(gap())
        .center_y()
        .children(draft.then(|| queue_button::<S>(s, words)))
        .children((busy && draft).then(|| interrupt::<S>(s, words)))
        .child(dictation::mic(s, words))
        .children((busy && draft).then(|| steer::<S>(s, words)))
        .child(send(s, d, words));
    // The line box gap stays directly under the textarea: with a dictation error, it goes above
    // the error line (`dictation::error_line`) and not here.
    let gap_above = if dictation::shows_error(s) { 0.0 } else { toolbar_mt() };
    row()
        .key("composer-toolbar")
        .w_full()
        .mt(gap_above)
        .px(toolbar_px())
        .pb(toolbar_pb())
        .gap(gap())
        .center_y()
        .child(left)
        .child(el().grow(1.0))
        .child(right)
}

/// Color changes take `duration-fast`. Rune springs have no Bezier curve, so the curve of
/// `tokens::EASE` is not applied: the spring settles in the same time.
fn fast() -> Spring {
    Spring::new(tokens::DURATION_FAST, 0.0)
}

fn hovered<S: ShellHost>(s: &S, key: &str) -> bool {
    s.shell().local(HOVER_KEY).and_then(Value::as_str) == Some(key)
}

/// Records the hovered control in local UI state, so text and border colors can follow it.
fn track_hover<S: ShellHost>(b: El, key: &'static str) -> El {
    b.on_hover_change(move |s: &mut S, inside: bool, _: &mut Tx| {
        let now = s.shell().local(HOVER_KEY).and_then(Value::as_str) == Some(key);
        if inside && !now {
            s.act(Action::Local(HOVER_KEY.into(), Value::String(key.into())));
        } else if !inside && now {
            s.act(Action::Local(HOVER_KEY.into(), Value::Null));
        }
    })
}

/// Auto and Plan (`ModeToggle`): a round pill, `border-edge/50`, `text-faint`; on hover
/// `text-muted` and `border-edge2`; when on, the tone at 15% fill and 40% border.
#[allow(clippy::too_many_arguments)]
fn pill<S: ComposerHost>(
    s: &S,
    key: &'static str,
    label: &'static str,
    glyph: &'static Icon,
    word: Option<&'static str>,
    on: bool,
    tone: Color,
    command: &'static str,
) -> El {
    let c = colors();
    let hot = hovered(s, key);
    let (ink, edge, fill) = match (on, hot) {
        (true, _) => (tone, tone.alpha(0.4), tone.alpha(0.15)),
        (false, true) => (c.muted, c.edge2, Color::TRANSPARENT),
        (false, false) => (c.faint, c.edge.alpha(0.5), Color::TRANSPARENT),
    };
    let b = row()
        .key(key)
        .role("button")
        .label(label)
        .h(CONTROL_H)
        .px(gap() + BORDER)
        .gap(inner_gap())
        .center_y()
        .radius(CONTROL_H / 2.0)
        .border(1.0, edge)
        .fill(fill)
        .motion(fast())
        .cursor(rune::Cursor::Pointer)
        .focusable(true)
        .focus_ring(1.0, 1.0, c.accent.alpha(0.6))
        .child(icon(glyph, 11.0).color(ink))
        .children(word.map(|w| text(w).font(body(PILL_TYPE)).color(ink)))
        .on_press(move |s: &mut S, _: &mut Tx| s.act(Action::Command(command.into())));
    track_hover::<S>(b, key)
}

/// The two menus of the toolbar.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Menu {
    /// `PilotPicker`: a popover with a filter field and the model rows.
    Model,
    /// The `PilotPicker` reasoning menu: the pilot reasoning levels.
    Reasoning,
}

impl Menu {
    fn key(self) -> &'static str {
        match self {
            Menu::Model => "model",
            Menu::Reasoning => "reasoning",
        }
    }
}

fn open_menu<S: ShellHost>(s: &S) -> Option<Menu> {
    match s.shell().local(MENU_KEY).and_then(Value::as_str) {
        Some("model") => Some(Menu::Model),
        Some("reasoning") => Some(Menu::Reasoning),
        _ => None,
    }
}

/// The pilot default that the backend builds in (`harness/config.py`: `qwen3-coder-30b`, and
/// `qwen/qwen3-coder-30b-a3b-instruct` on OpenRouter). The owner does not run it and the product
/// does not ship it, so this client never offers it, and with it as the driver the pill asks for
/// a pick (a decision of the owner, 2026-12-14; React shows it).
fn hidden_model(spec: &str) -> bool {
    spec.rsplit([':', '/']).next().is_some_and(|m| m.starts_with("qwen3-coder-30b"))
}

/// React `send` (plain Enter, and the end of a dictation): a slash command runs first. While a turn
/// runs the input steers it (`composerEnterAction`), else it starts a turn.
fn submit<S: ComposerHost>(s: &mut S, tx: &mut Tx) {
    if slash::run(s, tx) {
        return;
    }
    if s.busy() || compact::compacting(s.shell()) {
        if has_input(s) {
            s.steer(false, tx);
        }
    } else {
        send_or_pick(s, tx);
    }
}

/// Send, or with no model picked open the model list: a send then runs no model that the user
/// did not pick.
fn send_or_pick<S: ComposerHost>(s: &mut S, tx: &mut Tx) {
    let d = Data::read(s);
    if d.picker && !d.needs_model && d.current.is_empty() {
        close_menu(s);
        s.act(Action::Local(MENU_KEY.into(), Value::String(Menu::Model.key().into())));
        s.act(Action::Local(ACTIVE_KEY.into(), Value::from(0u64)));
        return;
    }
    s.send(tx);
}

/// The composer has input to send: typed text or a quote item (`input.trim() || quotes.length`).
fn has_input<S: ComposerHost>(s: &S) -> bool {
    !s.edit().text.trim().is_empty() || !s.quotes().is_empty() || !s.images().is_empty()
}

/// The active session. An empty id is no session (React `!sessionId`).
fn session_of<S: ShellHost>(s: &S) -> Option<String> {
    s.shell().active.clone().filter(|a| !a.is_empty())
}

/// A pending pilot field (a JSON string), when there is no session.
fn pending<S: ShellHost>(s: &S, key: &str) -> Option<String> {
    s.shell().local(key).and_then(Value::as_str).filter(|v| !v.is_empty()).map(str::to_owned)
}

fn close_menu<S: ShellHost>(s: &mut S) {
    s.act(Action::Local(MENU_KEY.into(), Value::Null));
    s.act(Action::Local(QUERY_KEY.into(), Value::Null));
    s.act(Action::Local(ACTIVE_KEY.into(), Value::Null));
}

fn active_row<S: ShellHost>(s: &S) -> usize {
    s.shell().local(ACTIVE_KEY).and_then(Value::as_u64).unwrap_or(0) as usize
}

fn set_active<S: ShellHost>(s: &mut S, i: usize) {
    if active_row(s) != i || s.shell().local(ACTIVE_KEY).is_none() {
        s.act(Action::Local(ACTIVE_KEY.into(), Value::from(i as u64)));
    }
}

fn query<S: ShellHost>(s: &S) -> &str {
    s.shell().local(QUERY_KEY).and_then(Value::as_str).unwrap_or("")
}

/// The model and reasoning pickers: `border-edge/40`, `rounded-md`, `text-muted` 11 px, a
/// chevron at 60%; on hover `bg-panel2` and `text-txt`.
fn picker<S: ComposerHost>(s: &S, menu: Menu, label: &'static str, value: &str, value_max: f32) -> El {
    let c = colors();
    let key = menu.key();
    // The pointer stays on the trigger while its menu is open, so the trigger keeps its hover
    // look. The scrim over it hides the hover from Rune.
    let hot = hovered(s, key) || open_menu(s) == Some(menu);
    let ink = if hot { c.txt } else { c.muted };
    let b = row()
        .key(key)
        .role("button")
        .label(format!("{label}: {value}"))
        // `.pilot-model-slot` and `.pilot-picker-slot` (`flex: 0 1 auto`, `min-width: 0`): a
        // narrow toolbar cuts the value with an ellipsis, so the send group stays in the card.
        .shrink()
        .h(CONTROL_H)
        .px(px2() + BORDER)
        .gap(inner_gap())
        .center_y()
        .radius(small_radius())
        .border(1.0, c.edge.alpha(0.4))
        .fill(if hot { c.panel2 } else { Color::TRANSPARENT })
        .motion(fast())
        .cursor(rune::Cursor::Pointer)
        .focusable(true)
        .focus_ring(1.0, 1.0, c.accent.alpha(0.6))
        .child(text(value.to_owned()).font(body(PICKER_TYPE)).color(ink).nowrap().truncate().max_w(value_max).min_w(0.0).shrink())
        .child(icon(&CHEVRON_DOWN, 11.0).color(ink).opacity(0.6))
        .on_press(move |s: &mut S, _: &mut Tx| {
            if open_menu(s) == Some(menu) {
                close_menu(s);
                return;
            }
            close_menu(s);
            s.act(Action::Local(MENU_KEY.into(), Value::String(menu.key().into())));
            // The keyboard starts on the current choice (`onOpenChangeComplete` focus).
            let d = Data::read(s);
            let start = match menu {
                Menu::Model => 0,
                Menu::Reasoning => LEVELS.iter().position(|(v, _)| *v == d.reasoning).unwrap_or(0),
            };
            s.act(Action::Local(ACTIVE_KEY.into(), Value::from(start as u64)));
            // "Keep thinking blocks" waits for the session cache (`getSessionCache`).
            if menu == Menu::Reasoning && d.session.is_some() && d.reasoning != "none" {
                s.act(Action::Refresh(SESSION_CACHE.into()));
            }
        });
    track_hover::<S>(b, key)
}

/// The context ring and its label (`ContextRing.tsx`): `bg-panel2/40`, `border-edge/30`, mono
/// 10.5 px; on hover `text-muted` and `bg-panel2/80`. With no usable reply the ring is
/// `text-faint` and has no label.
fn context<S: ComposerHost>(s: &S, facts: Option<&RingFacts>, words: bool) -> El {
    let c = colors();
    let open = context_panel::is_open(s);
    let hot = hovered(s, "context") && !open;
    let tone = match facts.map(|f| f.tone) {
        None => c.faint,
        Some(Tone::Normal) => c.accent,
        Some(Tone::Warn) => c.warn,
        Some(Tone::Risk) => c.risk,
    };
    let b = row()
        .key("context")
        .role("button")
        .label(facts.map_or_else(|| "Context window usage".to_owned(), |f| format!("Context window usage {}", f.label)))
        .help(facts.map_or_else(|| NO_RING_DATA.to_owned(), |f| f.tooltip.clone()))
        .h(CONTROL_H)
        .px(gap() + BORDER)
        .gap(inner_gap())
        .center_y()
        .radius(small_radius())
        .border(1.0, if open { c.accent.alpha(0.2) } else { c.edge.alpha(0.3) })
        .fill(if open { c.accent.alpha(0.15) } else if hot { c.panel2.alpha(0.8) } else { c.panel2.alpha(0.4) })
        .motion(fast())
        .cursor(rune::Cursor::Pointer)
        .focusable(true)
        // The global `:focus-visible` rule of the webapp: a 2 px accent outline, offset -2 px.
        .focus_ring(2.0, -2.0, c.accent)
        .child(icon(ring(ring_sweep(facts.map_or(0.0, |f| f.fraction))), 14.0).color(tone))
        .children(facts.filter(|_| words).map(|f| {
            text(f.label.clone()).font(body(CONTEXT_TYPE)).color(if open { c.accent } else if hot { c.muted } else { c.faint })
        }))
        .on_key(|s: &mut S, key: &KeyEvent, tx: &mut Tx| context_panel::on_escape_key(s, key, tx) || enter(s, key, tx, toggle_context))
        .on_press(|s: &mut S, _: &mut Tx| toggle_context(s));
    track_hover::<S>(b, "context")
}

/// The way into the Processes card (`ProcessesChip.tsx`): hidden until the chat ran a command.
/// With commands running it shows "N running" in accent, else the icon alone in `text-faint`.
/// The app polls the list (`marionette_ui::shell::PROCESSES`) for the active chat.
fn processes<S: ComposerHost>(s: &S) -> Option<El> {
    let c = colors();
    let rows = s.shell().get(marionette_ui::shell::PROCESSES).and_then(|v| v.get("processes")).and_then(Value::as_array)?;
    if rows.is_empty() {
        return None;
    }
    let running = rows.iter().filter(|r| r.get("running").and_then(Value::as_bool) == Some(true)).count();
    let hot = hovered(s, "processes");
    let (ink, fill, edge) = if running > 0 {
        (c.accent, c.accent.alpha(if hot { 0.15 } else { 0.1 }), c.accent.alpha(0.2))
    } else {
        (if hot { c.muted } else { c.faint }, c.panel2.alpha(if hot { 0.8 } else { 0.4 }), c.edge.alpha(0.3))
    };
    let help = match running {
        0 => "Show processes".to_owned(),
        1 => "1 command running. Show processes.".to_owned(),
        n => format!("{n} commands running. Show processes."),
    };
    let b = row()
        .key("processes")
        .role("button")
        .label(if running > 0 { format!("Processes: {running} running") } else { "Processes".to_owned() })
        .help(help)
        .h(CONTROL_H)
        .px(gap() + BORDER)
        .gap(inner_gap())
        .center_y()
        .radius(small_radius())
        .border(1.0, edge)
        .fill(fill)
        .motion(fast())
        .cursor(rune::Cursor::Pointer)
        .focusable(true)
        .focus_ring(2.0, -2.0, c.accent)
        .child(icon(&TERMINAL_SQUARE, 12.0).color(ink))
        .children((running > 0).then(|| text(format!("{running} running")).font(body(tokens::ui(10.5, 400.0).lh(15.75))).color(ink)))
        .on_key(|s: &mut S, key: &KeyEvent, tx: &mut Tx| enter(s, key, tx, open_processes))
        .on_press(|s: &mut S, _: &mut Tx| open_processes(s));
    Some(track_hover::<S>(b, "processes"))
}

/// `openProcessList`: the card shows the list, not a command.
fn open_processes<S: ShellHost>(s: &mut S) {
    s.act(Action::Local(marionette_ui::shell::OPEN_PROCESS.into(), Value::Null));
    s.act(Action::Board(marionette_ui::BoardOp::Open("processes".into())));
}

/// The app toggles the panel. Opening it fetches the usage again (`fetchContextUsage`).
fn toggle_context<S: ShellHost>(s: &mut S) {
    if !context_panel::is_open(s) {
        s.act(Action::Refresh(CONTEXT.into()));
    }
    s.act(Action::Command("context-details".into()));
}

/// Return on a focused button runs `press`, as a click does on an HTML button. Rune presses a
/// focused button on Space only, and gives Return to its `on_key` (the AppKit rule).
pub(crate) fn enter<S>(s: &mut S, key: &KeyEvent, tx: &mut Tx, press: impl FnOnce(&mut S)) -> bool {
    if key.key != rune::Key::Enter || key.mods != rune::Mods::default() {
        return false;
    }
    if !tx.key_repeat() {
        press(s);
    }
    true
}

/// `ContextRingTone`: the ring color.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Tone {
    Normal,
    Warn,
    Risk,
}

/// `contextRingFacts`: the fill of the window, the label ("12%" or "<1%") and the tone.
#[derive(Clone, Debug, PartialEq)]
struct RingFacts {
    fraction: f64,
    label: String,
    tone: Tone,
    /// The native tooltip, one fact on each line.
    tooltip: String,
}

/// The tooltip of the ring with no usable reply (`ComposerDock.tsx`).
const NO_RING_DATA: &str = "Context window usage: no data yet. Click to load the breakdown.";

/// `formatTokenCount`: "950", "6.6k", "1.05M".
fn token_count(tokens: f64) -> String {
    if !tokens.is_finite() || tokens <= 0.0 {
        return "0".into();
    }
    if tokens >= 999_950.0 {
        // `toFixed(2).replace(/\.?0+$/, "")`.
        let t = format!("{:.2}", tokens / 1_000_000.0);
        let t = t.trim_end_matches('0').trim_end_matches('.');
        return format!("{t}M");
    }
    if tokens >= 1000.0 {
        // `toFixed(1).replace(/\.0$/, "")`.
        let t = format!("{:.1}", tokens / 1000.0);
        return format!("{}k", t.strip_suffix(".0").unwrap_or(&t));
    }
    format!("{}", tokens.round())
}

/// `contextRingFacts(usage)`: no facts unless `total` is a number and `limit` is above zero.
/// The tone is risk at or past the auto-compaction point (or when the advice asks for a
/// compaction now), warn from 90% of that point (or advice `soon`), else normal.
fn ring_facts(v: &Value) -> Option<RingFacts> {
    let num = |k: &str| v.get(k).and_then(Value::as_f64).filter(|x| x.is_finite());
    let (total, limit) = (num("total")?, num("limit")?);
    if limit <= 0.0 {
        return None;
    }
    let total = total.max(0.0);
    let fraction = (total / limit).min(1.0);
    let percent = (fraction * 100.0).round();
    let label = if total > 0.0 && percent == 0.0 { "<1%".to_owned() } else { format!("{percent}%") };
    let trigger = num("compaction_trigger_tokens").filter(|t| *t > 0.0);
    let advice = v.get("compaction_advice").filter(|a| a.is_object());
    let field = |k: &str| advice.and_then(|a| a.get(k));
    let level = field("level").and_then(Value::as_str);
    let pressured = advice.is_some()
        && field("acked_manual_compact").and_then(Value::as_bool) != Some(true)
        && (field("needs_intervention").and_then(Value::as_bool) == Some(true) || level == Some("now"));
    let near = trigger.is_some_and(|t| total >= t * 0.9);
    let tone = if pressured || trigger.is_some_and(|t| total >= t) {
        Tone::Risk
    } else if near || level == Some("soon") {
        Tone::Warn
    } else {
        Tone::Normal
    };
    let limit_tokens = token_count(limit);
    let mut lines = vec![format!("Context: {} of {limit_tokens} tokens ({label})", token_count(total))];
    lines.push(match trigger {
        None => "Auto-compaction point: unknown".to_owned(),
        Some(t) => format!("Auto-compaction starts near {} tokens ({}%)", token_count(t), ((t / limit).min(1.0) * 100.0).round()),
    });
    lines.push("Click for the breakdown".to_owned());
    Some(RingFacts { fraction, label, tone, tooltip: lines.join("\n") })
}

/// `ringSweep`: the part of the turn that the arc covers. Below 20% the arc is longer than the
/// fill, so small fills stay visible. The label shows the exact number.
fn ring_sweep(fraction: f64) -> f64 {
    if !fraction.is_finite() || fraction <= 0.0 {
        0.0
    } else if fraction >= 1.0 {
        1.0
    } else if fraction <= 0.05 {
        0.03 + 1.4 * fraction
    } else if fraction < 0.2 {
        0.1 + (fraction - 0.05) * (0.1 / 0.15)
    } else {
        fraction
    }
}

/// The ring glyph for an arc of `sweep` of the turn (`ringArcPath`): a 30% track and an arc
/// from 12 o'clock, clockwise, its end point at three decimals as React rounds it. Each glyph
/// is made once and kept by its arc.
fn ring(sweep: f64) -> &'static Icon {
    static RINGS: OnceLock<Mutex<HashMap<String, &'static Icon>>> = OnceLock::new();
    let arc = if sweep >= 1.0 {
        r#"<circle cx="7" cy="7" r="5" fill="none" stroke="currentColor" stroke-width="2"/>"#.to_owned()
    } else if sweep.is_nan() || sweep <= 0.0 {
        String::new()
    } else {
        let a = sweep * std::f64::consts::TAU;
        let round3 = |x: f64| (x * 1000.0).round() / 1000.0;
        let (x, y) = (round3(7.0 + 5.0 * a.sin()), round3(7.0 - 5.0 * a.cos()));
        let large = u8::from(sweep > 0.5);
        format!(r#"<path d="M 7 2 A 5 5 0 {large} 1 {x} {y}" fill="none" stroke="currentColor" stroke-width="2"/>"#)
    };
    let mut rings = RINGS.get_or_init(Default::default).lock().unwrap_or_else(|e| e.into_inner());
    let n = rings.len();
    rings.entry(arc).or_insert_with_key(|arc| {
        let track = r#"<circle cx="7" cy="7" r="5" fill="none" stroke="currentColor" stroke-opacity="0.3" stroke-width="2"/>"#;
        let body: &'static str = Box::leak(format!("{track}{arc}").into_boxed_str());
        let name: &'static str = Box::leak(format!("context-ring-{n}").into_boxed_str());
        Box::leak(Box::new(Icon { name, view: 14.0, body }))
    })
}

/// A quiet action button of the send cluster (Queue, Dictate): `px-2`, `bg-panel2/60`,
/// `border-edge/60`, `text-faint`; on hover `text-muted` and `border-edge2`.
fn quiet(key: &'static str, label: &'static str, hot: bool) -> El {
    let c = colors();
    row()
        .key(key)
        .role("button")
        .label(label)
        .h(ACTION_H)
        .px(px2() + BORDER)
        .gap(inner_gap())
        .center_y()
        .radius(small_radius())
        .border(1.0, if hot { c.edge2 } else { c.edge.alpha(0.6) })
        .fill(c.panel2.alpha(0.6))
        .motion(fast())
        .cursor(rune::Cursor::Pointer)
        .focusable(true)
        .focus_ring(1.0, 1.0, c.accent.alpha(0.6))
}

/// Queue, shown while the field has text: saves the draft to the session queue
/// (`api.queueAdd`). The field clears when the backend takes it.
fn queue_button<S: ComposerHost>(s: &S, words: bool) -> El {
    let c = colors();
    let hot = hovered(s, "queue");
    let ink = if hot { c.muted } else { c.faint };
    let b = quiet("queue", "Queue", hot)
        .help("Queue: runs after the current turn finishes (same as Cmd/Ctrl+Enter)")
        .child(icon(&LIST_CHECKS, 9.0).color(ink))
        .children(words.then(|| text("Queue").font(body(ACTION_TYPE)).color(ink)));
    if dictation::active(s) {
        return b.opacity(0.4).cursor(rune::Cursor::Default).disabled(true).focusable(false);
    }
    let b = b.on_press(|s: &mut S, tx: &mut Tx| s.queue_add(tx));
    track_hover::<S>(b, "queue")
}

/// Interrupt, while a turn runs and the field has text: stop the turn, then run the text next.
fn interrupt<S: ComposerHost>(s: &S, words: bool) -> El {
    let c = colors();
    let hot = hovered(s, "interrupt");
    let ink = if hot { c.muted } else { c.faint };
    let b = quiet("interrupt", "Interrupt", hot)
        .help("Stop this turn, then run this prompt next (Alt+Enter)")
        .child(icon(&SKIP_FORWARD, 9.0).color(ink))
        .children(words.then(|| text("Interrupt").font(body(ACTION_TYPE)).color(ink)));
    if dictation::active(s) {
        return b.opacity(0.4).cursor(rune::Cursor::Default).disabled(true).focusable(false);
    }
    let b = b.on_press(|s: &mut S, tx: &mut Tx| {
        if !slash::run(s, tx) {
            s.steer(true, tx);
        }
    });
    track_hover::<S>(b, "interrupt")
}

/// Steer, while a turn runs and the field has text: the text goes into the running turn.
fn steer<S: ComposerHost>(s: &S, words: bool) -> El {
    let c = colors();
    let hot = hovered(s, "steer");
    let ink = if hot { c.muted } else { c.faint };
    let b = quiet("steer", "Steer", hot)
        .help("Steer: redirect the current turn now (Enter). Cmd/Ctrl+Enter or Queue = run after this turn finishes. Alt+Enter or Interrupt = stop this turn, then run this prompt next.")
        .child(icon(&SEND, 9.0).color(ink))
        .children(words.then(|| text("Steer").font(body(ACTION_TYPE)).color(ink)))
        .on_press(|s: &mut S, tx: &mut Tx| {
            // The end of the dictation steers with the last text, as Enter does.
            if dictation::active(s) {
                dictation::stop_and_submit(s);
            } else if !slash::run(s, tx) {
                s.steer(false, tx);
            }
        });
    track_hover::<S>(b, "steer")
}

/// Send: `bg-accent`, `text-black/90`, 600 weight, labeled Run in Auto and Plan in Plan mode.
/// With no text the button is disabled at 40%. While a turn runs it is Stop: `bg-risk/15`,
/// `text-risk`.
fn send<S: ComposerHost>(s: &S, d: &Data, words: bool) -> El {
    let c = colors();
    // A compaction sets the React status to `thinking`: the button is Stop.
    let busy = s.busy() || compact::compacting(s.shell());
    let ready = has_input(s);
    let (glyph, word, fill, ink) = if busy {
        (&SQUARE, "Stop", c.risk.alpha(0.15), c.risk)
    } else {
        let word = if d.auto { "Run" } else if d.plan { "Plan" } else { "Send" };
        (&SEND, word, c.accent, Color::BLACK.alpha(0.9))
    };
    let b = row()
        .key("send")
        .role("button")
        .label(word)
        .h(ACTION_H)
        .px(px25())
        .gap(inner_gap())
        .center_y()
        .radius(small_radius())
        .fill(fill)
        .motion(fast())
        .child(icon(glyph, 9.0).color(ink))
        .children(words.then(|| text(word).font(body(SEND_TYPE)).color(ink)));
    if !(busy || ready) {
        return b.opacity(0.4).disabled(true).focusable(false);
    }
    // `hover:brightness-110`: a light wash over the fill.
    b.hover(Color::WHITE.alpha(0.1))
        .cursor(rune::Cursor::Pointer)
        .focusable(true)
        .focus_ring(1.0, 1.0, c.accent.alpha(0.6))
        .on_press(move |s: &mut S, tx: &mut Tx| {
            if s.busy() || compact::compacting(s.shell()) {
                s.stop(tx);
            } else if dictation::active(s) {
                dictation::stop_and_submit(s);
            } else if !slash::run(s, tx) {
                send_or_pick(s, tx);
            }
        })
}

// Menus. Both open above their trigger (`side="top"`, `align="start"`, `sideOffset={4}`), on
// `bg-panel`, `border-edge`, `rounded-lg`, `shadow-lg`, `py-1`.

/// `MenuPanel` side offset.
const MENU_GAP: f32 = 4.0;
/// Menu rows: `text-ui-11.5`, line height 1.5 (`leading-snug` 1.375 in the model rows).
const ROW_TYPE: TextStyle = tokens::ui(11.5, 400.0).lh(17.25);
const ROW_SELECTED_TYPE: TextStyle = tokens::ui(11.5, 500.0).lh(17.25);
const MODEL_TYPE: TextStyle = tokens::ui(11.5, 400.0).lh(15.8125);
const MODEL_SELECTED_TYPE: TextStyle = tokens::ui(11.5, 500.0).lh(15.8125);
const META_TYPE: TextStyle = tokens::ui(10.0, 400.0).lh(13.75);
const HEADER_TYPE: TextStyle = tokens::ui(10.0, 600.0).lh(15.0).tracking(0.25);
const HEADER_COUNT_TYPE: TextStyle = tokens::ui(10.0, 400.0).lh(15.0);
const ACTION_TYPE: TextStyle = tokens::ui(10.5, 500.0).lh(15.75);
/// `max-h-[340px]` of the model list.
const MODEL_LIST_MAX_H: f32 = 340.0;
/// `min-w-[140px]` of the effort menu.
const EFFORT_MIN_W: f32 = 140.0;

/// The menu surface. Escape closes it (`Menu` and `Popover` light dismiss).
fn surface<S: ShellHost>(key: &'static str, label: &'static str, role: &'static str) -> El {
    let c = colors();
    let radius = tokens::rem(0.5);
    col()
        .key(key)
        .role(role)
        .label(label)
        .padding(BORDER)
        .py(tokens::rem(0.25) + BORDER)
        .radius(radius)
        .fill(c.panel)
        .border(1.0, c.edge)
        // Tailwind `shadow-lg`: `0 10px 15px -3px`, `0 4px 6px -4px` at 10% black.
        .box_shadow(Shadow { y: 10.0, blur: 15.0, spread: -3.0, color: Color::BLACK.alpha(0.1), ..Shadow::default() })
        .box_shadow(Shadow { y: 4.0, blur: 6.0, spread: -4.0, color: Color::BLACK.alpha(0.1), ..Shadow::default() })
        .clip_rounded(radius)
        .on_press(|_: &mut S| {})
        .escape_band(rune::EscapeBand::POPOVER)
        .on_escape(|s: &mut S, tx: &mut Tx| {
            tx.instant();
            close_menu(s);
        })
}

/// A full-window layer under an open menu: a press on it closes the menu.
fn scrim<S: ShellHost>(trigger: &'static str) -> El {
    el()
        .key("composer-menu-scrim")
        .anchored_backdrop(trigger)
        .w_full()
        .h_full()
        .a11y_hidden()
        .on_background_press(|s: &mut S, tx: &mut Tx| {
            tx.instant();
            close_menu(s);
        })
}

/// The worker reasoning levels (`REASONING_LEVELS`): wire value and label.
const LEVELS: [(&str, &str); 6] =
    [("none", "None"), ("low", "Low"), ("medium", "Medium"), ("high", "High"), ("xhigh", "Ultra"), ("max", "Max")];

/// `labelForEffort`: an unknown value shows as Low.
fn effort_label(value: &str) -> &'static str {
    LEVELS.iter().find(|(v, _)| *v == value).map(|(_, l)| *l).unwrap_or("Low")
}

/// `api.setPilotPreferences`.
const PREFERENCES: &str = "/api/session/pilot-preferences";

/// `setReasoningEffort`: with a session, posts the pilot reasoning. With no session, keeps the
/// level with the pending model (`onPendingReasoningChange(level, current)`: the pending model
/// stays, else it becomes the current model).
fn choose_reasoning<S: ShellHost>(s: &mut S, level: &str) {
    close_menu(s);
    match session_of(s) {
        Some(session) => {
            let body = serde_json::json!({"session_id": session, "reasoning_effort": level});
            s.act(Action::Post { path: PREFERENCES.into(), body });
            mark_save(s, "reasoning");
        }
        None => {
            let current = Data::read(s).current;
            if pending(s, PENDING_MODEL).is_none() && !current.is_empty() {
                s.act(Action::Local(PENDING_MODEL.into(), Value::String(current)));
            }
            s.act(Action::Local(PENDING_REASONING.into(), Value::String(level.into())));
        }
    }
}

/// The session cache reply for "Keep thinking blocks" (`parseSessionCache`): the
/// `retain_reasoning` flag, or none when the reply is not for this session.
fn retain_reasoning<S: ShellHost>(s: &S, session: &str) -> Option<bool> {
    let v = s.shell().get(SESSION_CACHE)?;
    if v.get("session_id").and_then(Value::as_str) != Some(session) {
        return None;
    }
    v.get("retain_reasoning").and_then(Value::as_bool)
}

/// `setRetainThinking`: the cache preference, then the cache read again.
fn toggle_retain<S: ShellHost>(s: &mut S) {
    let Some(session) = session_of(s) else { return };
    if s.shell().is_posting(SESSION_CACHE_POST) {
        return;
    }
    let on = retain_reasoning(s, &session).unwrap_or(false);
    let body = serde_json::json!({"session_id": session, "action": "preferences", "retain_reasoning": !on});
    s.act(Action::Post { path: SESSION_CACHE_POST.into(), body });
    mark_save(s, "retain");
    s.act(Action::Refresh(SESSION_CACHE.into()));
}

/// The pilot reasoning menu (`PilotPicker` `MenuPanel`): the levels, then "Keep thinking
/// blocks" when the session cache answered and the level is not None.
fn reasoning_menu<S: ComposerHost>(s: &S, d: &Data) -> (&'static str, El) {
    let retain = d.session.as_deref().filter(|_| d.reasoning != "none").and_then(|sid| retain_reasoning(s, sid));
    levels_menu(s, &d.reasoning, retain)
}

/// "Connect a model" (ComposerDock): `text-accent`, `border-accent/40`, hover `bg-accent/10`,
/// the key icon. It opens the onboarding overlay (`openOnboarding`).
fn connect<S: ComposerHost>(s: &S) -> El {
    let c = colors();
    let hot = hovered(s, "connect");
    let b = row()
        .key("connect")
        .role("button")
        .label("Connect a model")
        .h(CONTROL_H)
        .px(px2() + BORDER)
        .gap(inner_gap())
        .center_y()
        .radius(small_radius())
        .border(1.0, c.accent.alpha(0.4))
        .fill(if hot { c.accent.alpha(0.1) } else { Color::TRANSPARENT })
        .motion(fast())
        .cursor(rune::Cursor::Pointer)
        .focusable(true)
        .focus_ring(1.0, 1.0, c.accent.alpha(0.6))
        .child(icon(&KEY_ROUND, 11.0).color(c.accent))
        .child(text("Connect a model").font(body(PICKER_TYPE)).color(c.accent).nowrap())
        .on_key(|s: &mut S, key: &KeyEvent, tx: &mut Tx| {
            let open = key.key == rune::Key::Enter && key.mods == rune::Mods::default();
            if open && !tx.key_repeat() {
                marionette_ui::modal::open_from(s, tx, marionette_ui::modal::ONBOARDING);
            }
            open
        })
        .on_press(|s: &mut S, tx: &mut Tx| marionette_ui::modal::open_from(s, tx, marionette_ui::modal::ONBOARDING));
    track_hover::<S>(b, "connect")
}

/// A level menu: `ReasoningLevelOptions` rows, `px-3 py-1.5`. The current level is
/// `text-accent font-medium bg-panel2/40` with a check; the highlighted row is `bg-panel2`.
/// `retain` adds the "Keep thinking blocks" check row (its state), as the last keyboard row.
fn levels_menu<S: ComposerHost>(s: &S, current: &str, retain: Option<bool>) -> (&'static str, El) {
    let c = colors();
    let active = active_row(s);
    let key = "composer-reasoning-menu";
    let choose = choose_reasoning::<S>;
    let mut list = surface::<S>(key, "Reasoning effort picker", "menu").min_w(EFFORT_MIN_W);
    for (i, (value, label)) in LEVELS.iter().enumerate() {
        let selected = *value == current;
        let fill = if i == active {
            c.panel2
        } else if selected {
            c.panel2.alpha(0.4)
        } else {
            Color::TRANSPARENT
        };
        let r = row()
            .key(format!("composer-reasoning-{value}"))
            .role("menuitemradio")
            .label(*label)
            .w_full()
            .px(tokens::rem(0.75))
            .py(tokens::rem(0.375))
            .center_y()
            .justify_between()
            .fill(fill)
            .motion(fast())
            .cursor(rune::Cursor::Pointer)
            .child(text(*label).font(body(if selected { ROW_SELECTED_TYPE } else { ROW_TYPE })).color(if selected {
                c.accent
            } else {
                c.txt.alpha(0.9)
            }))
            .children(selected.then(|| icon(&CHECK, 11.0).color(c.accent).ml(tokens::rem(0.5))))
            .on_hover_change(move |s: &mut S, inside: bool, _: &mut Tx| {
                if inside {
                    set_active(s, i);
                }
            })
            .on_press(move |s: &mut S, _: &mut Tx| choose(s, value));
        list = list.child(r);
    }
    if let Some(on) = retain {
        let i = LEVELS.len();
        let saving = s.shell().is_posting(SESSION_CACHE_POST);
        let mark = el()
            .w(12.0)
            .h(12.0)
            .radius(2.0)
            .border(1.0, if on { c.accent } else { c.edge2 })
            .fill(if on { c.accent } else { Color::TRANSPARENT })
            .center()
            .children(on.then(|| icon(&CHECK_BOLD, 9.0).color(c.bg)))
            .a11y_hidden();
        let r = row()
            .key("composer-reasoning-retain")
            .role("menuitemcheckbox")
            .label("Keep thinking blocks")
            .w_full()
            .px(tokens::rem(0.75))
            .pt(tokens::rem(0.375) + BORDER)
            .pb(tokens::rem(0.375))
            .gap(tokens::rem(0.5))
            .center_y()
            .border_sides([1.0, 0.0, 0.0, 0.0], c.edge.alpha(0.5))
            .fill(if i == active { c.panel2 } else { Color::TRANSPARENT })
            .opacity(if saving { 0.5 } else { 1.0 })
            .motion(fast())
            .cursor(rune::Cursor::Pointer)
            .child(mark)
            .child(text("Keep thinking blocks").font(body(ROW_TYPE)).color(c.txt.alpha(0.9)))
            .on_hover_change(move |s: &mut S, inside: bool, _: &mut Tx| {
                if inside {
                    set_active(s, i);
                }
            })
            .on_press(|s: &mut S, _: &mut Tx| toggle_retain(s));
        list = list.child(r);
    }
    let rows = LEVELS.len() + usize::from(retain.is_some());
    let list = list.key_layer_up(dictation::on_key_up::<S>).key_layer(move |s: &mut S, ev: &rune::KeyEvent, tx: &mut Tx| {
        if dictation::on_shortcut(s, ev, tx) {
            return true;
        }
        let n = rows;
        let pick = matches!(&ev.key, rune::Key::Enter) || matches!(&ev.key, rune::Key::Text(t) if t == " ");
        match &ev.key {
            rune::Key::Down => set_active(s, (active_row(s) + 1) % n),
            rune::Key::Up => set_active(s, (active_row(s) + n - 1) % n),
            rune::Key::Home => set_active(s, 0),
            rune::Key::End => set_active(s, n - 1),
            _ if pick => match LEVELS.get(active_row(s).min(n - 1)) {
                Some((level, _)) => choose(s, level),
                None => toggle_retain(s),
            },
            // Escape goes on to `on_escape`. Other keys do nothing while the menu is open.
            rune::Key::Escape => return false,
            _ => {}
        }
        true
    });
    let trigger = Menu::Reasoning.key();
    (trigger, list.anchored(trigger, rune::Side::Top, rune::Align::Start, MENU_GAP).anchored_round())
}

/// Swaps the pilot model of the session (`api.swapPilot`: `GET /api/pilot`), then reads the
/// config again. With no session the pick waits for one (`onPendingModelChange`).
fn choose_model<S: ShellHost>(s: &mut S, spec: &str) {
    close_menu(s);
    if session_of(s).is_none() {
        s.act(Action::Local(PENDING_MODEL.into(), Value::String(spec.into())));
        return;
    }
    // The config is read again after the swap reply, not with it: each read runs on its own
    // thread, so a config read sent with the swap can come back first, with the old model.
    let path = format!("{PILOT_SWAP}model={}&session_id={{session}}", encode(spec));
    let seq = s.shell().get_seq(&path);
    s.act(Action::Local(SWAP.into(), json!({"spec": spec, "session": session_of(s), "path": path, "seq": seq})));
    s.act(Action::Refresh(path));
}

/// The model of the swap in flight in `session`, if one runs. After a reply that worked, the
/// picked model stays until a config read names it (React keeps `current` in local state). Before,
/// the picker went back to the old model of the config for one read, then to the new one. One
/// more config read after the reply ends the hold, so a model that the backend names in another
/// way does not hold for ever.
fn swapping(shell: &marionette_ui::Shell, session: Option<&str>) -> Option<String> {
    let sw = shell.local(SWAP)?;
    let path = sw["path"].as_str()?;
    let spec = sw["spec"].as_str()?;
    if sw["session"].as_str() != session {
        return None;
    }
    if sw["seq"].as_u64().is_some_and(|n| shell.get_seq(path) <= n) {
        return Some(spec.to_owned());
    }
    let landed = sw["config_seq"].as_u64()?;
    let driver = app_config(shell, session).and_then(|c| c.get("driver").and_then(Value::as_str).map(str::to_owned));
    let held = driver.as_deref() != Some(spec) && shell.get_seq(CONFIG) <= landed + 1;
    held.then(|| spec.to_owned())
}

/// The swap reply came (`main.rs`, `Ev::Got`). A reply that worked keeps the picked model until
/// the config read after it ([`swapping`]). A failure drops the swap, so the old model shows.
pub fn swap_landed(shell: &mut marionette_ui::Shell, ok: bool) {
    let Some(mut sw) = shell.local(SWAP).cloned() else { return };
    if ok {
        sw["config_seq"] = json!(shell.get_seq(CONFIG));
        shell.local.insert(SWAP.into(), sw);
    } else {
        shell.local.remove(SWAP);
    }
}

/// The model rows in paint order (`organizePilotModels`): the current model first, then the
/// rest grouped by provider in first-seen order. Each group is (provider, specs).
fn model_rows(d: &Data, q: &str) -> (Option<String>, Vec<(String, Vec<String>)>) {
    let q = q.trim().to_lowercase();
    let filtered: Vec<&String> = d
        .models
        .iter()
        .filter(|m| {
            q.is_empty()
                || m.to_lowercase().contains(&q)
                || provider_of(m).to_lowercase().contains(&q)
                || model_label_of(m, &d.labels).to_lowercase().contains(&q)
        })
        .collect();
    let current = filtered.iter().find(|m| **m == &d.current).map(|m| (*m).clone());
    let mut groups: Vec<(String, Vec<String>)> = Vec::new();
    for m in filtered.into_iter().filter(|m| Some(*m) != current.as_ref()) {
        let p = provider_of(m).to_owned();
        match groups.iter_mut().find(|(g, _)| *g == p) {
            Some((_, items)) => items.push(m.clone()),
            None => groups.push((p, vec![m.clone()])),
        }
    }
    (current, groups)
}

/// `PilotPicker` popover: `w-[min(23rem,100vw-2rem)]`, a filter row, then the model rows.
fn model_menu<S: ComposerHost>(s: &S, d: &Data) -> (&'static str, El) {
    let c = colors();
    let q = query(s).to_owned();
    let (current, groups) = model_rows(d, &q);
    let flat: Vec<String> = current.iter().cloned().chain(groups.iter().flat_map(|(_, items)| items.iter().cloned())).collect();
    let active = active_row(s).min(flat.len().saturating_sub(1));
    let width = tokens::rem(23.0).min(tokens::viewport().0 - tokens::rem(2.0));

    // `flex items-center gap-1.5 px-2.5 py-1.5 mb-0.5 border-b border-edge/50`.
    let filter = row()
        .key("composer-model-filter")
        .w_full()
        .gap(tokens::rem(0.375))
        .px(tokens::rem(0.625))
        .pt(tokens::rem(0.375))
        .pb(tokens::rem(0.375) + BORDER)
        .mb(tokens::rem(0.125))
        .center_y()
        .border_sides([0.0, 0.0, 1.0, 0.0], c.edge.alpha(0.5))
        .child(icon(&SEARCH, 12.0).color(c.faint))
        .child(if q.is_empty() {
            text("Search models or providers").font(body(ROW_TYPE)).color(c.faint)
        } else {
            text(q.clone()).font(body(ROW_TYPE)).color(c.txt)
        });

    let mut list = col().key("composer-model-list").role("listbox").label("Models").w_full();
    if flat.is_empty() {
        let words = if q.trim().is_empty() { "No models yet. Add a provider in Settings > Accounts." } else { "No matching models" };
        list = list.child(
            row()
                .key("composer-model-empty")
                .px(tokens::rem(0.75))
                .py(tokens::rem(0.5))
                .child(text(words).font(body(PICKER_TYPE)).color(c.faint)),
        );
    }
    let mut index = 0;
    if let Some(m) = &current {
        list = list.child(model_row::<S>(d, m, index, index == active));
        index += 1;
    }
    for (provider, items) in &groups {
        // Sticky section header: `px-3 py-1 bg-panel border-y border-edge text-ui-10
        // text-muted font-semibold uppercase tracking-wide`, the count `text-faint`.
        list = list.child(
            row()
                .key(format!("composer-model-group-{provider}"))
                .w_full()
                .gap(tokens::rem(0.5))
                .px(tokens::rem(0.75))
                .py(tokens::rem(0.25) + BORDER)
                .center_y()
                .justify_between()
                .fill(c.panel)
                .border_sides([1.0, 0.0, 1.0, 0.0], c.edge)
                .a11y_hidden()
                .child(text(provider_label_of(provider).to_uppercase()).font(body(HEADER_TYPE)).color(c.muted))
                .child(text(items.len().to_string()).font(body(HEADER_COUNT_TYPE)).color(c.faint)),
        );
        for m in items {
            list = list.child(model_row::<S>(d, m, index, index == active));
            index += 1;
        }
    }
    let scroll = col()
        .key("composer-model-scroll")
        .w_full()
        .max_h(MODEL_LIST_MAX_H)
        .scroll(rune::ScrollSpec::default())
        .child(list);

    let pop = surface::<S>("composer-model-menu", "Pilot model picker", "dialog")
        .w(width)
        .child(filter)
        .child(scroll)
        // The filter field takes the keys while the popover is open (`initialFocus`).
        .key_layer_up(dictation::on_key_up::<S>)
        .key_layer(move |s: &mut S, ev: &rune::KeyEvent, tx: &mut Tx| {
            if dictation::on_shortcut(s, ev, tx) {
                return true;
            }
            let d = Data::read(s);
            let mut q = query(s).to_owned();
            let (current, groups) = model_rows(&d, &q);
            let flat: Vec<String> = current.into_iter().chain(groups.into_iter().flat_map(|(_, items)| items)).collect();
            let n = flat.len();
            let mut go = |s: &mut S, i: usize| {
                set_active(s, i);
                show_model(tx, &flat[i]);
            };
            match &ev.key {
                rune::Key::Escape => return false,
                rune::Key::Down if n > 0 => go(s, (active_row(s).min(n - 1) + 1) % n),
                rune::Key::Up if n > 0 => go(s, (active_row(s).min(n - 1) + n - 1) % n),
                rune::Key::Enter => {
                    if let Some(m) = flat.get(active_row(s).min(n.saturating_sub(1))) {
                        choose_model(s, m);
                    }
                }
                rune::Key::Backspace => {
                    q.pop();
                    filter_models(s, &d, q, tx);
                }
                rune::Key::Text(t) if !ev.mods.cmd && !ev.mods.ctrl => {
                    q.push_str(t);
                    filter_models(s, &d, q, tx);
                }
                _ => return false,
            }
            true
        });
    ("model", pop.anchored("model", rune::Side::Top, rune::Align::Start, MENU_GAP).anchored_round())
}

/// Scrolls the model list to the row of `spec`.
fn show_model(tx: &mut Tx, spec: &str) {
    tx.scroll_into_view_in("composer-model-scroll", format!("composer-model-{spec}"));
}

/// A new filter text: the first row of the new list is active, and the list shows it.
fn filter_models<S: ShellHost>(s: &mut S, d: &Data, q: String, tx: &mut Tx) {
    let (current, groups) = model_rows(d, &q);
    if let Some(first) = current.as_ref().or_else(|| groups.first().and_then(|(_, items)| items.first())) {
        show_model(tx, first);
    }
    s.act(Action::Local(QUERY_KEY.into(), Value::String(q)));
    s.act(Action::Local(ACTIVE_KEY.into(), Value::from(0u64)));
}

/// One model row: `px-3 py-1.5`, the label `text-ui-11.5 leading-snug` (`text-accent
/// font-medium` with a check when it is the current model, else `text-txt/90`), the facts line
/// `text-ui-10 text-faint`. The highlighted row is `bg-panel2`.
fn model_row<S: ShellHost>(d: &Data, spec: &str, index: usize, active: bool) -> El {
    let c = colors();
    let selected = spec == d.current;
    let meta = d.facts(spec);
    let label = d.row_label(spec);
    let pick = spec.to_owned();
    col()
        .key(format!("composer-model-{spec}"))
        .role("option")
        .label(label.clone())
        .w_full()
        .px(tokens::rem(0.75))
        .py(tokens::rem(0.375))
        .fill(if active { c.panel2 } else { Color::TRANSPARENT })
        .motion(fast())
        .cursor(rune::Cursor::Pointer)
        .child(
            row()
                .w_full()
                .center_y()
                .justify_between()
                .child(text(label).font(body(if selected { MODEL_SELECTED_TYPE } else { MODEL_TYPE })).color(if selected {
                    c.accent
                } else {
                    c.txt.alpha(0.9)
                }))
                .children(selected.then(|| icon(&CHECK, 11.0).color(c.accent).ml(tokens::rem(0.5)))),
        )
        .child(text(meta).font(body(META_TYPE)).color(c.faint))
        .on_hover_change(move |s: &mut S, inside: bool, _: &mut Tx| {
            if inside {
                set_active(s, index);
            }
        })
        .on_press(move |s: &mut S, _: &mut Tx| choose_model(s, &pick))
}

/// What the toolbar and the menus show, read from the backend responses.
struct Data {
    /// The active session, none when there is none (an empty id is none).
    session: Option<String>,
    /// The model the picker shows as current: the pending model with no session, else the
    /// driver (`seedFromConfig`).
    current: String,
    /// The picker models (`config.models`, else the driver).
    models: Vec<String>,
    /// `config.model_labels`.
    labels: serde_json::Map<String, Value>,
    /// The trigger label of the model picker.
    model_label: String,
    /// The pilot reasoning wire value: the pending level with no session, else
    /// `reasoning_effort`, default `low`.
    reasoning: String,
    /// `PilotPicker` draws (`pickerConfig` is not null).
    picker: bool,
    /// `showReasoningEffort(config.reasoning_support, current)`, with a driver.
    show_reasoning: bool,
    /// `emptySessionContext(config).needsModel`: "Connect a model" in place of the pickers.
    needs_model: bool,
    auto: bool,
    plan: bool,
    /// The context ring facts, or none when the reply has no usable numbers.
    context: Option<RingFacts>,
    /// The context usage reply when it is valid for the active session (`normalizeContextUsage`).
    usage: Option<Value>,
    /// `GET /api/models/catalog` rows (`all`), keyed by spec.
    catalog: Vec<Value>,
}

/// The model facts for the picker rows (`/api/models/catalog`, `loadModelFacts`).
const CATALOG: &str = "/api/models/catalog";

/// The config that the composer reads (App.tsx `configForActiveSession`). React keeps the last
/// config it received: the config of the active session, else the last one of another session
/// (this client: any stored config). A config of another session keeps its workspace fields and
/// loses the session fields (`driver`, both reasoning levels). The session row's
/// `pilot_preferences` fill them (`seedSessionPilots`).
fn app_config(shell: &marionette_ui::Shell, session: Option<&str>) -> Option<Value> {
    // React drops a reply for the active session that names another session (App.tsx `if
    // (activeSessionId && value.session_id !== activeSessionId) return`).
    let answers = |path: &str, v: &Value| {
        let sid = path.split_once("session_id=").map_or("", |(_, s)| s.split('&').next().unwrap_or(""));
        sid.is_empty() || v.get("session_id").and_then(Value::as_str) == Some(sid)
    };
    let own = shell.expand(CONFIG);
    let received = shell.get.get(&own).filter(|v| answers(&own, v)).or_else(|| {
        let mut keys: Vec<&String> = shell.get.keys().filter(|k| k.starts_with("/api/config") && **k != own).collect();
        keys.sort();
        keys.into_iter().find_map(|k| shell.get.get(k).filter(|v| answers(k, v)))
    })?;
    let Some(sid) = session else { return Some(received.clone()) };
    let own = received.get("session_id").and_then(Value::as_str).filter(|o| !o.is_empty());
    if own.is_none_or(|o| o == sid) {
        return Some(received.clone());
    }
    let mut c = received.clone();
    if let Some(m) = c.as_object_mut() {
        m.insert("session_id".into(), Value::Null);
        m.insert("driver".into(), Value::String(String::new()));
        m.remove("reasoning_effort");
        let known = shell.sessions.iter().find(|r| r.id == sid).and_then(|r| r.raw.get("pilot_preferences"));
        if let Some(p) = known.filter(|p| p.get("driver").and_then(Value::as_str).is_some_and(|d| !d.is_empty())) {
            for k in ["driver", "reasoning_effort"] {
                if let Some(v) = p.get(k).filter(|v| !v.is_null()) {
                    m.insert(k.into(), v.clone());
                }
            }
            m.insert("session_id".into(), Value::String(sid.into()));
        }
    }
    Some(c)
}

/// `pickerConfig`: the config of this session, a workspace config (no driver), or with no
/// session any config. Another session's config is refused.
fn picker_config<'a>(config: Option<&'a Value>, session: Option<&str>) -> Option<&'a Value> {
    let c = config?;
    let Some(sid) = session else { return Some(c) };
    let own = c.get("session_id").and_then(Value::as_str);
    let driver = c.get("driver").and_then(Value::as_str).unwrap_or("");
    (own == Some(sid) || driver.is_empty()).then_some(c)
}

/// `showReasoningEffort`: no map or an empty map shows the knob; a map shows it only for an
/// explicit true.
fn show_reasoning_effort(support: Option<&Value>, spec: &str) -> bool {
    match support.and_then(Value::as_object) {
        None => true,
        Some(m) if m.is_empty() => true,
        Some(m) => m.get(spec).and_then(Value::as_bool) == Some(true),
    }
}

impl Data {
    fn read<S: ShellHost>(s: &S) -> Self {
        let shell = s.shell();
        let session = shell.active.clone().filter(|a| !a.is_empty());
        let app = app_config(shell, session.as_deref());
        let needs_model = app.as_ref().is_some_and(|c| {
            c.get("pilot_ready").and_then(Value::as_bool) == Some(false)
                && !c.get("driver").and_then(Value::as_str).unwrap_or("").starts_with("local:")
        });
        let config = picker_config(app.as_ref(), session.as_deref());
        let find = |keys: &[&str]| config.and_then(|v| first(v, keys));
        let driver = find(&["driver"]).and_then(Value::as_str).filter(|d| !hidden_model(d)).unwrap_or_default().to_owned();
        let mut models: Vec<String> = find(&["models"])
            .and_then(Value::as_array)
            .map(|a| a.iter().filter_map(Value::as_str).filter(|m| !hidden_model(m)).map(str::to_owned).collect())
            .unwrap_or_default();
        if models.is_empty() && !driver.is_empty() {
            models.push(driver.clone());
        }
        let no_session = session.is_none();
        let current = pending(s, PENDING_MODEL)
            .filter(|m| no_session && !hidden_model(m))
            .or_else(|| swapping(shell, session.as_deref()))
            .unwrap_or_else(|| driver.clone());
        let reasoning = pending(s, PENDING_REASONING)
            .filter(|_| no_session)
            .or_else(|| find(&["reasoning_effort"]).and_then(Value::as_str).filter(|v| !v.is_empty()).map(str::to_owned))
            .unwrap_or_else(|| "low".into());
        let show_reasoning = !current.is_empty() && show_reasoning_effort(find(&["reasoning_support"]), &current);
        let labels = find(&["model_labels"]).and_then(Value::as_object).cloned().unwrap_or_default();
        let mode = s.shell().local(marionette_ui::shell::TURN_MODE).and_then(Value::as_str);
        let auto = mode == Some(marionette_ui::shell::MODE_AUTO);
        let plan = mode == Some(marionette_ui::shell::MODE_PLAN);
        let usage = context_panel::usage(shell.get(CONTEXT), shell.active.as_deref()).cloned();
        let context = usage.as_ref().and_then(ring_facts);
        let catalog = shell.get(CATALOG).and_then(|v| v.get("all")).and_then(Value::as_array).cloned().unwrap_or_default();
        let picker = config.is_some();
        let mut d = Self {
            session,
            current,
            models,
            labels,
            model_label: String::new(),
            reasoning,
            picker,
            show_reasoning,
            needs_model,
            auto,
            plan,
            context,
            usage,
            catalog,
        };
        // The pill spends its width on the model (`modelNameOf`). No model yet: "Select model".
        d.model_label = if d.current.is_empty() { "Select model".into() } else { model_name_of(&d.row_label(&d.current)) };
        d
    }

    /// `labelOf`: the friendly label, with the provider added when two models share a name.
    fn row_label(&self, spec: &str) -> String {
        let short = |m: &str| m.rsplit(':').next().unwrap_or("").to_owned();
        let mine = short(spec);
        let friendly = model_label_of(spec, &self.labels);
        let twins = self.models.iter().filter(|m| short(m) == mine).count();
        if twins > 1 && spec.contains(':') { format!("{friendly} ({})", provider_of(spec)) } else { friendly }
    }

    /// The facts line of a row (`modelFactParts`): price, context window, image input, tier.
    fn facts(&self, spec: &str) -> String {
        if self.catalog.is_empty() {
            // The catalog read has not landed: the line keeps its height.
            return "\u{a0}".into();
        }
        let Some(r) = self.catalog.iter().find(|r| r.get("spec").and_then(Value::as_str) == Some(spec)) else {
            return "Details unknown".into();
        };
        let num = |v: Option<&Value>| v.and_then(Value::as_f64).filter(|x| x.is_finite() && *x >= 0.0);
        let mut parts = Vec::new();
        if r.get("billing").and_then(Value::as_str) == Some("plan") {
            parts.push("Plan".to_owned());
        } else {
            let pricing = r.get("pricing");
            let input = num(r.get("price_in")).or_else(|| num(pricing.and_then(|p| p.get("prompt"))));
            let output = num(r.get("price_out")).or_else(|| num(pricing.and_then(|p| p.get("completion"))));
            if let (Some(i), Some(o)) = (input, output) {
                parts.push(format!("{} / {} per MTok", price(i), price(o)));
            }
        }
        if let Some(w) = num(r.get("context_window")) {
            parts.push(format!("{} context", context_window(w)));
        }
        if let Some(img) = r.get("image_input").and_then(Value::as_bool) {
            parts.push(if img { "Vision" } else { "Text only" }.into());
        }
        if let Some(t) = tier(spec) {
            parts.push(t.into());
        }
        if parts.is_empty() { "\u{a0}".into() } else { parts.join(" \u{b7} ") }
    }
}

fn first<'a>(v: &'a Value, keys: &[&str]) -> Option<&'a Value> {
    keys.iter().find_map(|k| v.get(*k).filter(|x| !x.is_null()))
}

/// `providerOf`: the part before the first `:`, or the whole spec.
fn provider_of(spec: &str) -> &str {
    match spec.find(':') {
        Some(i) if i > 0 => &spec[..i],
        _ if spec.is_empty() => "other",
        _ => spec,
    }
}

/// `providerLabelOf`.
fn provider_label_of(provider: &str) -> String {
    let key = provider.trim().to_lowercase();
    let known = match key.as_str() {
        "" => "Other",
        "opencode-go" => "OpenCode Go",
        "opencode-zen" => "OpenCode Zen",
        "openai-codex" => "Codex",
        "openrouter" => "OpenRouter",
        "cursor-cli" | "cursor" => "Cursor",
        "claude-code" | "claude-cli" | "claude-max" => "Claude Code",
        "local" => "Local",
        "anthropic" => "Anthropic",
        "openai" => "OpenAI",
        "nous" => "Nous Portal",
        "gemini" => "Google Gemini",
        "deepseek" => "DeepSeek",
        "zai" => "Z.AI",
        "minimax" => "MiniMax",
        "xai" => "xAI",
        "nvidia" => "NVIDIA NIM",
        "bedrock" => "AWS Bedrock",
        _ => {
            let words = key.replace('-', " ");
            let mut rest = words.chars();
            return rest.next().into_iter().flat_map(char::to_uppercase).chain(rest).collect();
        }
    };
    known.into()
}

/// `modelIdOf`: the part after the first `:`.
fn model_id_of(spec: &str) -> &str {
    match spec.find(':') {
        Some(i) if i > 0 => &spec[i + 1..],
        _ => spec,
    }
}

/// `modelLabelOf`: the label map, then the leaf of a local path, then the model id.
fn model_label_of(spec: &str, labels: &serde_json::Map<String, Value>) -> String {
    let id = model_id_of(spec);
    let mapped = [spec, id]
        .iter()
        .find_map(|k| labels.get(*k).and_then(Value::as_str).filter(|v| !v.is_empty()))
        .or(match id {
            "ox-alpha-free" | "x-preview-f-free" => Some("Ox Alpha Free"),
            _ => None,
        });
    if let Some(l) = mapped {
        return l.trim().to_owned();
    }
    if provider_of(spec) == "local" && id.contains('/') {
        return id.rsplit('/').next().unwrap_or(id).trim().to_owned();
    }
    if id.is_empty() { spec.trim().to_owned() } else { id.trim().to_owned() }
}

/// `modelNameOf`: "Vendor: Model" gives "Model", "vendor/model" gives "model".
fn model_name_of(label: &str) -> String {
    if let Some(i) = label.find(": ")
        && i > 0
        && !label[i + 2..].trim().is_empty()
    {
        return label[i + 2..].trim().to_owned();
    }
    match label.rfind('/') {
        Some(i) if i < label.len() - 1 => label[i + 1..].to_owned(),
        _ => label.to_owned(),
    }
}

/// `tierForSpec`: `Local`, or the tier an OpenRouter variant suffix names.
fn tier(spec: &str) -> Option<&'static str> {
    let provider = provider_of(spec);
    if provider == "local" {
        return Some("Local");
    }
    if provider != "openrouter" {
        return None;
    }
    let model = model_id_of(spec);
    let variant = model.rfind(':').map(|i| &model[i + 1..]).unwrap_or("");
    match variant {
        "free" => Some("Free tier"),
        "nitro" => Some("Fast routing"),
        "floor" => Some("Lowest-price routing"),
        "batch" => Some("Batch"),
        "thinking" => Some("Thinking"),
        "online" => Some("Web search"),
        "exacto" => Some("Exacto routing"),
        "extended" => Some("Extended context"),
        _ => None,
    }
}

/// `Number(x.toFixed(n))` with `scale` = 10^n. The product can round up to a half that the exact
/// value does not reach, so `mul_add` compares the exact one.
fn to_fixed(x: f64, scale: f64) -> f64 {
    let n = (x * scale).round();
    if x.mul_add(scale, 0.5 - n) < 0.0 { (n - 1.0) / scale } else { n / scale }
}

/// `formatPrice`: "$0", "$0.038", "$0.30", "$12.5", "$150".
fn price(usd: f64) -> String {
    if usd == 0.0 {
        "$0".into()
    } else if usd < 0.095 {
        // `Number(usd.toPrecision(2))`. It rounds a half up and Rust to the even digit. 0.0625 is
        // the only such price: each other half has no exact float.
        let two = if usd == 0.0625 { 0.063 } else { format!("{usd:.1e}").parse().unwrap_or(usd) };
        format!("${}", trim_float(two))
    } else if usd < 10.0 {
        format!("${:.2}", (usd * 100.0 + 1e-7).round() / 100.0)
    } else if usd < 100.0 {
        format!("${}", trim_float(to_fixed(usd, 10.0)))
    } else {
        format!("${}", usd.round())
    }
}

/// A float without trailing zeros, as JavaScript prints a number.
fn trim_float(x: f64) -> String {
    let s = format!("{x}");
    if s.contains('.') { s.trim_end_matches('0').trim_end_matches('.').to_owned() } else { s }
}

/// `formatContextWindow`: "1M", "1.05M", "262k", "8k".
fn context_window(tokens: f64) -> String {
    if tokens >= 1_000_000.0 {
        format!("{}M", trim_float(to_fixed(tokens / 1_000_000.0, 100.0)))
    } else if tokens >= 1000.0 {
        format!("{}k", (tokens / 1000.0).round())
    } else {
        format!("{}", tokens.round())
    }
}

/// `encodeURIComponent`.
pub(crate) fn encode(s: &str) -> String {
    let mut out = String::new();
    for b in s.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'!' | b'~' | b'*' | b'\'' | b'(' | b')' => {
                out.push(b as char)
            }
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    pub mod fit_layout {
        use super::super::*;
        use marionette_ui::Shell;
        use rune::{Env, Runtime};

        #[derive(Default)]
        pub struct Fake {
            pub shell: Shell,
            pub edit: TextEdit,
            pub spare: TextEdit,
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
                &mut self.spare
            }
        }

        impl ComposerHost for Fake {
            fn edit(&self) -> &TextEdit {
                &self.edit
            }
            fn edit_mut(&mut self) -> &mut TextEdit {
                &mut self.edit
            }
            fn busy(&self) -> bool {
                false
            }
            fn send(&mut self, _: &mut Tx) {}
            fn stop(&mut self, _: &mut Tx) {}
        }

        /// The screenshot case: a long model label, the reasoning picker, and the mic reading
        /// "Listening...". The Send button stays inside the card at each width.
        #[test]
        fn send_stays_inside_the_card() {
            for width in [420.0_f32, 560.0, 640.0, 712.0, 900.0] {
                let mut fake = Fake::default();
                fake.edit = TextEdit::new("a draft");
                fake.shell.active = Some("s1".into());
                fake.shell.get.insert(
                    "/api/config?session_id=s1".into(),
                    json!({
                        "session_id": "s1",
                        "driver": "opencode-go:deepseek-v4.1-flash",
                        "models": ["opencode-go:deepseek-v4.1-flash"],
                        "model_labels": {"opencode-go:deepseek-v4.1-flash": "DeepSeek V4.1 Flash 1214 Preview Long"},
                        "reasoning_effort": "high",
                        "swarm_reasoning_effort": "low",
                    }),
                );
                fake.shell.local.insert(dictation::STATE.into(), json!({"phase": "listening"}));
                fn root(s: &Fake, _: &mut rune::Cx<Fake>) -> El {
                    col().key("root").w_full().child(view(s))
                }
                let mut rt = Runtime::new(fake, root, (width, 400.0), Env::new(true, 1.0));
                for t in 1..4 {
                    rt.frame(t as f64 * 0.5);
                }
                let (card, _) = rt.presented("composer-card").expect("card");
                let (send, _) = rt.presented("send").expect("send");
                // Owner change: no worker reasoning pill; the pilot pill shows only "High".
                assert!(rt.presented("effort").is_none(), "width {width}: a worker reasoning pill shows");
                let (reasoning, _) = rt.presented("reasoning").expect("reasoning");
                assert!(reasoning[2] < 70.0, "width {width}: the reasoning pill is {} px, so it has a lead word", reasoning[2]);
                assert!(
                    send[0] + send[2] <= card[0] + card[2] + 0.5,
                    "width {width}: send ends at {} but the card ends at {}",
                    send[0] + send[2],
                    card[0] + card[2]
                );
            }
        }
    }

    #[test]
    fn the_send_button_ends_a_dictation_first() {
        let mut fake = fit_layout::Fake { edit: TextEdit::new("fix"), ..Default::default() };
        fake.shell.active = Some("s1".into());
        fake.shell.local.insert(dictation::STATE.into(), json!({"phase": "listening"}));
        fn root(s: &fit_layout::Fake, _: &mut rune::Cx<fit_layout::Fake>) -> El {
            col().key("root").w_full().child(view(s))
        }
        let mut rt = rune::Runtime::new(fake, root, (700.0, 400.0), rune::Env::new(true, 1.0));
        for t in 1..4 {
            rt.frame(t as f64 * 0.5);
        }
        let (b, _) = rt.presented("send").expect("send");
        let (x, y) = (b[0] + b[2] / 2.0, b[1] + b[3] / 2.0);
        rt.pointer_move(x, y);
        rt.pointer_down(x, y);
        rt.pointer_up(x, y);
        rt.frame(2.0);
        rt.update(|s, _| assert_eq!(s.shell.local("composer.dictation.stop").map(|v| &v["send"]), Some(&json!(true))));
    }

    /// Before, the arrow keys moved the highlight below the end of the list box.
    #[test]
    fn the_model_list_scrolls_to_the_active_row() {
        use fit_layout::Fake;
        let models: Vec<String> = (0..40).map(|i| format!("a:m{i:02}")).collect();
        let mut fake = Fake::default();
        fake.shell.active = Some("s1".into());
        fake.shell.get.insert("/api/config?session_id=s1".into(), json!({"session_id": "s1", "driver": "a:m00", "models": models}));
        fn root(s: &Fake, _: &mut rune::Cx<Fake>) -> El {
            col().key("root").size(700.0, 700.0).justify_end().child(el().key("model").w(100.0).h(20.0)).child(model_menu(s, &Data::read(s)).1)
        }
        let mut rt = rune::Runtime::new(fake, root, (700.0, 700.0), rune::Env::new(true, 1.0));
        rt.frame(0.5);
        rt.key(rune::KeyEvent { key: rune::Key::Up, mods: Default::default() });
        for t in 2..8 {
            rt.frame(t as f64 * 0.5);
        }
        let (list, _) = rt.presented("composer-model-scroll").expect("list");
        let (last, _) = rt.presented("composer-model-a:m39").expect("last row");
        assert!(last[1] >= list[1] && last[1] + last[3] <= list[1] + list[3] + 0.5, "row {last:?} is outside {list:?}");
    }

    fn labels(pairs: &[(&str, &str)]) -> serde_json::Map<String, Value> {
        pairs.iter().map(|(k, v)| (k.to_string(), Value::String(v.to_string()))).collect()
    }

    #[test]
    fn model_label_reads_the_map_then_the_local_leaf() {
        let spec = "local:openai-compatible-127-0-0-1-8901/stub-1";
        assert_eq!(model_label_of(spec, &labels(&[(spec, "stub-1")])), "stub-1");
        assert_eq!(model_label_of(spec, &labels(&[])), "stub-1");
        assert_eq!(model_label_of("openrouter:z-ai/glm-5.2", &labels(&[])), "z-ai/glm-5.2");
        assert_eq!(model_name_of("z-ai/glm-5.2"), "glm-5.2");
        assert_eq!(model_name_of("DeepSeek: DeepSeek V4.1 Flash"), "DeepSeek V4.1 Flash");
    }

    #[test]
    fn prices_print_as_react_prints_them() {
        assert_eq!(price(0.0), "$0");
        assert_eq!([0.038, 0.0155, 0.0625, 0.0399].map(price), ["$0.038", "$0.015", "$0.063", "$0.04"]);
        assert_eq!(price(0.3), "$0.30");
        assert_eq!(price(0.435), "$0.44");
        assert_eq!(price(12.5), "$12.5");
        assert_eq!([12.35, 12.25].map(price), ["$12.3", "$12.3"]);
        assert_eq!(price(150.2), "$150");
        assert_eq!(context_window(1_048_576.0), "1.05M");
        assert_eq!(context_window(262_144.0), "262k");
    }

    /// React `swap` shows the picked model at once and keeps it while `swapPilot` runs. Before,
    /// Rune read the config with the swap, the config could come back first with the old model,
    /// and the pick looked lost until a second click.
    #[test]
    fn the_picked_model_shows_while_its_swap_runs() {
        let mut shell = marionette_ui::Shell::default();
        shell.active = Some("s1".into());
        let path = format!("{PILOT_SWAP}model=b%3Ay&session_id={{session}}");
        shell.local.insert(SWAP.into(), json!({"spec": "b:y", "session": "s1", "path": path, "seq": 0}));
        assert_eq!(swapping(&shell, Some("s1")).as_deref(), Some("b:y"));
        // Another session does not show it.
        assert_eq!(swapping(&shell, Some("s2")), None);
        // The reply lands. The config still names the old model until it is read again: the
        // pick stays (before, the picker went back to `a:x` for one read).
        let config = shell.expand(CONFIG);
        shell.store_get(config.clone(), Ok(json!({"session_id": "s1", "driver": "a:x"})));
        let expanded = shell.expand(&path);
        shell.store_get(expanded, Ok(json!({"ok": true})));
        swap_landed(&mut shell, true);
        assert_eq!(swapping(&shell, Some("s1")).as_deref(), Some("b:y"));
        // A read that was on its way before the reply still names the old model: the pick stays.
        shell.store_get(config.clone(), Ok(json!({"session_id": "s1", "driver": "a:x"})));
        assert_eq!(swapping(&shell, Some("s1")).as_deref(), Some("b:y"));
        // The read after the reply names the new model: the config shows it, the hold ends.
        shell.store_get(config.clone(), Ok(json!({"session_id": "s1", "driver": "b:y"})));
        assert_eq!(swapping(&shell, Some("s1")), None);
    }

    /// A second config read after the reply ends the hold, also when the backend names the
    /// model in another way. A failed swap shows the old model at once.
    #[test]
    fn the_hold_ends_after_one_more_read_or_a_failure() {
        let mut shell = marionette_ui::Shell::default();
        shell.active = Some("s1".into());
        let path = format!("{PILOT_SWAP}model=b%3Ay&session_id={{session}}");
        let config = shell.expand(CONFIG);
        shell.local.insert(SWAP.into(), json!({"spec": "b:y", "session": "s1", "path": path, "seq": 0}));
        shell.store_get(shell.expand(&path), Ok(json!({"ok": true})));
        swap_landed(&mut shell, true);
        for _ in 0..2 {
            shell.store_get(config.clone(), Ok(json!({"session_id": "s1", "driver": "b:y-2026"})));
        }
        assert_eq!(swapping(&shell, Some("s1")), None);
        shell.local.insert(SWAP.into(), json!({"spec": "b:y", "session": "s1", "path": path, "seq": 1}));
        shell.store_get(shell.expand(&path), Err("HTTP 500: no".into()));
        swap_landed(&mut shell, false);
        assert_eq!(swapping(&shell, Some("s1")), None);
        assert!(shell.local(SWAP).is_none());
    }

    #[test]
    fn effort_labels_follow_the_react_ladder() {
        assert_eq!(effort_label("xhigh"), "Ultra");
        assert_eq!(effort_label("medium"), "Medium");
        assert_eq!(effort_label("bogus"), "Low");
    }

    #[test]
    fn ring_tooltip_names_the_compaction_point() {
        assert_eq!(token_count(950.0), "950");
        assert_eq!(token_count(6600.0), "6.6k");
        assert_eq!(token_count(200000.0), "200k");
        assert_eq!(token_count(1_050_000.0), "1.05M");
        assert_eq!(token_count(1_500_000.0), "1.5M");
        assert_eq!(token_count(2_000_000.0), "2M");
        assert_eq!(token_count(0.0), "0");
        let f = ring_facts(&serde_json::json!({"total": 7924, "limit": 200000, "compaction_trigger_tokens": 150000})).unwrap();
        assert_eq!(f.tooltip, "Context: 7.9k of 200k tokens (4%)\nAuto-compaction starts near 150k tokens (75%)\nClick for the breakdown");
        let f = ring_facts(&serde_json::json!({"total": 0, "limit": 1000})).unwrap();
        assert_eq!(f.tooltip.lines().nth(1), Some("Auto-compaction point: unknown"));
    }

    #[test]
    fn ring_facts_follow_context_ring_facts() {
        let f = ring_facts(&serde_json::json!({"total": 7924, "limit": 200000})).unwrap();
        assert_eq!((f.label.as_str(), f.tone), ("4%", Tone::Normal));
        // No `available` check, as React.
        assert!(ring_facts(&serde_json::json!({"available": false, "total": 5, "limit": 10})).is_some());
        assert!(ring_facts(&serde_json::json!({"total": 5, "limit": 0})).is_none());
        assert_eq!(ring_facts(&serde_json::json!({"total": 10, "limit": 200000})).unwrap().label, "<1%");
        assert_eq!(ring_facts(&serde_json::json!({"total": 0, "limit": 200000})).unwrap().label, "0%");
        let t = |total: f64, advice: Value| {
            let v = serde_json::json!({"total": total, "limit": 200000, "compaction_trigger_tokens": 100000, "compaction_advice": advice});
            ring_facts(&v).unwrap().tone
        };
        assert_eq!(t(95000.0, Value::Null), Tone::Warn);
        assert_eq!(t(100000.0, Value::Null), Tone::Risk);
        assert_eq!(t(10.0, serde_json::json!({"level": "soon"})), Tone::Warn);
        assert_eq!(t(10.0, serde_json::json!({"level": "now"})), Tone::Risk);
        assert_eq!(t(10.0, serde_json::json!({"level": "now", "acked_manual_compact": true})), Tone::Normal);
    }

    #[test]
    fn the_backend_default_model_is_hidden() {
        assert!(hidden_model("qwen3-coder-30b"));
        assert!(hidden_model("openrouter:qwen/qwen3-coder-30b-a3b-instruct"));
        assert!(!hidden_model("openrouter:qwen/qwen4-35b-a3b"));
        assert!(!hidden_model("anthropic:claude-haiku-5-5"));
        assert!(!hidden_model(""));
    }

    #[test]
    fn model_spec_is_url_encoded() {
        assert_eq!(encode("local:a/b c"), "local%3Aa%2Fb%20c");
    }

    #[test]
    fn rows_put_the_current_model_first_then_groups() {
        let mut d = Data {
            session: Some("s".into()),
            current: "b:y".into(),
            models: vec!["a:x".into(), "b:y".into(), "a:z".into()],
            labels: labels(&[]),
            model_label: String::new(),
            reasoning: "low".into(),
            picker: true,
            show_reasoning: false,
            needs_model: false,
            auto: false,
            plan: false,
            context: None,
            usage: None,
            catalog: vec![],
        };
        let (current, groups) = model_rows(&d, "");
        assert_eq!(current.as_deref(), Some("b:y"));
        assert_eq!(groups, vec![("a".to_owned(), vec!["a:x".to_owned(), "a:z".to_owned()])]);
        d.current = "c:none".into();
        assert_eq!(model_rows(&d, "z").1, vec![("a".to_owned(), vec!["a:z".to_owned()])]);
    }

    #[test]
    fn ring_arc_of_two_percent_matches_react() {
        // The reference arc: a fill of 1.89% (ringSweep 0.0565) ends at 8.738, 2.312.
        assert!(ring(ring_sweep(0.01893)).body.contains("8.738 2.312"));
        assert!(!ring(0.0).body.contains("<path"));
        assert!(!ring(1.0).body.contains("<path"));
    }
}
