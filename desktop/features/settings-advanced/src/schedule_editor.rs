//! The schedule editor: the Create and Edit form of the Schedules pane (React
//! `components/ScheduleEditor.tsx`, shown inline by `SchedulesPane.tsx`).
//!
//! State: local [`EDITOR`] holds `{"kind": "create"}` or `{"kind": "edit", "schedule": {...}}`.
//! Local [`DRAFT`] holds the values that are not text (the timing mode, the selects, the check
//! boxes, the open "Run limits" part). The text values are fields `sched.<name>`.
//! Save posts `/api/schedules/add` (create) or `/api/schedules/update` (edit, with the
//! revision and without `enabled` and `request_id`), as `SchedulesPane.save`.

use crate::kit::{self, flag, local, set};
use marionette_ui::settings::{POPOVER, font};
use marionette_ui::tokens::{self, colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::{El, Icon, Key, KeyEvent, TextStyle, Tx, col, el, icon, row, text};
use serde_json::{Map, Value, json};

/// `shell.local` key: the open editor, or no value.
pub const EDITOR: &str = "advanced.schedule_editor";
/// `shell.local` key: the values of the editor that are not text.
const DRAFT: &str = "advanced.schedule_draft";
/// The key of the Name input (React `autoFocus`).
pub const NAME_INPUT: &str = "sched.name-input";

const NAME: &str = "sched.name";
const OBJECTIVE: &str = "sched.objective";
const REPO: &str = "sched.repo";
const DRIVER: &str = "sched.driver";
const CRON: &str = "sched.cron";
const MINUTES: &str = "sched.minutes";
const ZONE: &str = "sched.timezone";
const MAX_TOKENS: &str = "sched.max_tokens";
const MAX_SECONDS: &str = "sched.max_seconds";
const MAX_SWARMS: &str = "sched.max_swarms";
const ADAPTER: &str = "sched.swarm_adapter";
const NOTEPAD: &str = "sched.notepad";

const MISSED: [(&str, &str); 3] = [
    ("once", "Run latest missed occurrence once"),
    ("skip", "Skip missed occurrences"),
    ("all", "Catch up all (up to 100 per tick)"),
];
const TIMING: [(&str, &str); 2] = [("cron", "Cron"), ("interval", "Elapsed interval")];
const FAILURE: [(&str, &str); 2] = [("route", "Deliver to configured route"), ("suppress", "Suppress failures")];

/// `text-sm`: 0.875 rem on a 1.25 rem line.
fn sm(weight: f32) -> TextStyle {
    font(rem(0.875), weight).lh(rem(1.25))
}

fn str_of(v: &Value, k: &str) -> String {
    v[k].as_str().unwrap_or("").to_owned()
}

fn num_text(v: &Value, k: &str) -> String {
    match v[k].as_f64() {
        Some(n) if n.fract() == 0.0 => format!("{}", n as i64),
        Some(n) => format!("{n}"),
        None => "0".into(),
    }
}

/// The key of the enabled Create schedule button. While the editor is open, the disabled button has
/// another key, so a focus request for this key waits until the editor closes.
pub const CREATE: &str = "schedules-create";

/// The key of the editor form.
const EDITOR_KEY: &str = "sched-editor";

/// Is the editor open?
pub fn is_open<S: ShellHost>(s: &S) -> bool {
    local(s, EDITOR).is_some()
}

/// The schedule of an Edit editor.
fn initial<S: ShellHost>(s: &S) -> Option<Value> {
    local(s, EDITOR).filter(|e| e["kind"] == "edit").map(|e| e["schedule"].clone())
}

/// Opens the editor with the values of `schedule` (Edit), or the React defaults (Create). The
/// caller puts the focus on [`NAME_INPUT`] (React `autoFocus`).
pub fn open<S: ShellHost>(s: &mut S, schedule: Option<&Value>) {
    // The opener focuses Name next (React `autoFocus`), and that focus selects no text.
    set(s, AUTOFOCUS, json!(true));
    let empty = json!({});
    let i = schedule.unwrap_or(&empty);
    let text_or = |k: &str, d: &str| i[k].as_str().map(str::to_owned).unwrap_or_else(|| d.to_owned());
    let interval = i["interval_seconds"].as_f64().unwrap_or(0.0);
    let fields: [(&str, String); 12] = [
        (NAME, text_or("name", "")),
        (OBJECTIVE, text_or("objective", "")),
        (REPO, text_or("repo", "")),
        (DRIVER, text_or("driver", "")),
        (CRON, text_or("cron", "0 9 * * *")),
        (MINUTES, if interval > 0.0 { js_number(interval / 60.0) } else { "5".into() }),
        (ZONE, text_or("timezone", "UTC")),
        (MAX_TOKENS, num_text(i, "max_tokens")),
        (MAX_SECONDS, num_text(i, "max_seconds")),
        (MAX_SWARMS, num_text(i, "max_swarms")),
        (ADAPTER, text_or("swarm_adapter", "agentic")),
        (NOTEPAD, text_or("notepad", "")),
    ];
    for (k, v) in fields {
        *s.field_mut(k) = rune::TextEdit::new(&v);
    }
    set(
        s,
        DRAFT,
        json!({
            "interval": interval > 0.0,
            "missed_policy": text_or("missed_policy", "once"),
            "enabled": i["enabled"].as_bool().unwrap_or(true),
            "monitor_mode": i["monitor_mode"].as_bool().unwrap_or(false),
            "failure_deliver": text_or("failure_deliver", "route"),
            "limits": false,
            "request_id": if schedule.is_none() { json!(request_id(s)) } else { Value::Null },
        }),
    );
    set(s, INVALID, Value::Null);
    let editor = match schedule {
        Some(sc) => json!({"kind": "edit", "schedule": sc}),
        None => json!({"kind": "create"}),
    };
    set(s, EDITOR, editor);
}

/// Closes the editor.
pub fn close<S: ShellHost>(s: &mut S) {
    set(s, EDITOR, Value::Null);
    set(s, DRAFT, Value::Null);
    set(s, INVALID, Value::Null);
    close_select(s);
}

/// Closes the option list of an editor select.
pub fn close_select<S: ShellHost>(s: &mut S) {
    if local(s, POPOVER).and_then(Value::as_str).is_some_and(|k| k.starts_with("sched-")) {
        set(s, POPOVER, Value::Null);
    }
}

/// A request id for a new schedule (React `crypto.randomUUID()`): unique for each open editor.
fn request_id<S: ShellHost>(s: &S) -> String {
    let seq = s.shell().local("advanced.seq").and_then(Value::as_u64).unwrap_or(0);
    let nanos = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
    let h = format!("{:032x}", nanos ^ ((seq as u128) << 64) ^ 0x5bd1_e995_9e37_79b9_7f4a_7c15_f39c_c060);
    format!("{}-{}-4{}-a{}-{}", &h[0..8], &h[8..12], &h[13..16], &h[17..20], &h[20..32])
}

fn draft<S: ShellHost>(s: &S) -> Value {
    local(s, DRAFT).cloned().unwrap_or_else(|| json!({}))
}

fn set_draft<S: ShellHost>(s: &mut S, key: &str, v: Value) {
    let mut d = draft(s);
    if let Some(o) = d.as_object_mut() {
        o.insert(key.into(), v);
    }
    set(s, DRAFT, d);
}

fn ftext<S: ShellHost>(s: &S, key: &str) -> String {
    s.field(key).map(|f| f.text.clone()).unwrap_or_default()
}

/// `valueAsNumber` of a number input: NaN (JSON null) for text that is not a number.
fn number<S: ShellHost>(s: &S, key: &str) -> Value {
    match ftext(s, key).trim().parse::<f64>() {
        Ok(n) if n.fract() == 0.0 => json!(n as i64),
        Ok(n) => json!(n),
        Err(_) => Value::Null,
    }
}

/// The body that React sends: the draft of `ScheduleEditor`, then `SchedulesPane.save`.
pub fn body<S: ShellHost>(s: &S) -> (String, Value) {
    let d = draft(s);
    let interval = d["interval"].as_bool().unwrap_or(false);
    let minutes = ftext(s, MINUTES).trim().parse::<f64>().unwrap_or(f64::NAN);
    let mut b = Map::new();
    b.insert("name".into(), json!(ftext(s, NAME)));
    b.insert("objective".into(), json!(ftext(s, OBJECTIVE)));
    b.insert("cron".into(), json!(if interval { String::new() } else { ftext(s, CRON) }));
    b.insert("repo".into(), json!(ftext(s, REPO)));
    b.insert("interval_seconds".into(), if interval { js_json(minutes * 60.0) } else { json!(0) });
    b.insert("timezone".into(), json!(ftext(s, ZONE)));
    b.insert("driver".into(), json!(ftext(s, DRIVER)));
    b.insert("swarm_adapter".into(), json!(ftext(s, ADAPTER)));
    b.insert("max_tokens".into(), number(s, MAX_TOKENS));
    b.insert("max_seconds".into(), number(s, MAX_SECONDS));
    b.insert("max_swarms".into(), number(s, MAX_SWARMS));
    b.insert("missed_policy".into(), d["missed_policy"].clone());
    b.insert("notepad".into(), json!(ftext(s, NOTEPAD)));
    b.insert("monitor_mode".into(), d["monitor_mode"].clone());
    b.insert("failure_deliver".into(), d["failure_deliver"].clone());
    match initial(s) {
        Some(sc) => {
            b.insert("revision".into(), sc["revision"].clone());
            b.insert("id".into(), sc["id"].clone());
            ("/api/schedules/update".into(), Value::Object(b))
        }
        None => {
            b.insert("request_id".into(), d["request_id"].clone());
            b.insert("enabled".into(), d["enabled"].clone());
            ("/api/schedules/add".into(), Value::Object(b))
        }
    }
}

/// A number as JSON, as `JSON.stringify` writes a JavaScript number: a whole number has no
/// fraction (the backend refuses `300.0` for `interval_seconds`), NaN is null.
fn js_json(v: f64) -> Value {
    if !v.is_finite() {
        Value::Null
    } else if v.fract() == 0.0 && v.abs() < 9_007_199_254_740_992.0 {
        json!(v as i64)
    } else {
        json!(v)
    }
}

/// The rules of a `<input type="number">` with `step` 1: `min`, and `max` (none: no limit).
struct NumberRule {
    min: f64,
    max: Option<f64>,
}

/// Chromium's message for the value of a number input that breaks `rule`, or none.
fn number_message(raw: &str, rule: &NumberRule) -> Option<String> {
    let t = raw.trim();
    if t.is_empty() {
        return Some(MISSING.into());
    }
    let n = match t.parse::<f64>() {
        Ok(n) if n.is_finite() => n,
        _ => return Some("Please enter a number.".into()),
    };
    if n < rule.min {
        return Some(format!("Value must be greater than or equal to {}.", js_number(rule.min)));
    }
    if let Some(max) = rule.max.filter(|m| n > *m) {
        return Some(format!("Value must be less than or equal to {}.", js_number(max)));
    }
    if (n - rule.min).fract() != 0.0 {
        let low = rule.min + (n - rule.min).floor();
        return Some(format!("Please enter a valid value. The two nearest valid values are {} and {}.", js_number(low), js_number(low + 1.0)));
    }
    None
}

/// Chromium's `valueMissing` message.
const MISSING: &str = "Please fill out this field.";
/// `maxLength` of the Notepad (React `ScheduleEditor.tsx`).
const NOTEPAD_MAX: usize = 4096;

/// The first control that Chromium refuses at the submit, in the order of the form, and its
/// message (React `ScheduleEditor.tsx`: `required`, `min`, `max`, `step`, `maxLength`).
fn invalid<S: ShellHost>(s: &S) -> Option<(&'static str, String)> {
    let d = draft(s);
    let interval = d["interval"].as_bool().unwrap_or(false);
    let create = initial(s).is_none();
    let required = |k: &'static str| ftext(s, k).trim().is_empty().then(|| (k, MISSING.to_owned()));
    let number = |k: &'static str, rule: NumberRule| number_message(&ftext(s, k), &rule).map(|m| (k, m));
    let limit = || NumberRule { min: 0.0, max: None };
    required(NAME)
        .or_else(|| required(OBJECTIVE))
        .or_else(|| required(REPO))
        .or_else(|| if create { required(DRIVER) } else { None })
        .or_else(|| if interval { number(MINUTES, NumberRule { min: 1.0, max: Some(525_600.0) }) } else { required(CRON) })
        .or_else(|| number(MAX_TOKENS, limit()))
        .or_else(|| number(MAX_SECONDS, limit()))
        .or_else(|| number(MAX_SWARMS, limit()))
        .or_else(|| required(ADAPTER))
        .or_else(|| {
            // JavaScript counts UTF-16 units.
            let used = ftext(s, NOTEPAD).encode_utf16().count();
            (used > NOTEPAD_MAX).then(|| (NOTEPAD, format!("Please shorten this text to {NOTEPAD_MAX} characters or less (you are currently using {used} characters).")))
        })
}

/// Can the form submit?
#[cfg(test)]
fn valid<S: ShellHost>(s: &S) -> bool {
    invalid(s).is_none()
}

/// `shell.local` key: the control that the last refused submit names, and Chromium's message
/// (`{"key", "text"}`). The message shows under that control until it loses the focus.
const INVALID: &str = "advanced.schedule_invalid";

/// The fields in "Run limits and continuity": the part opens for a refused field in it.
const LIMIT_FIELDS: [&str; 5] = [MAX_TOKENS, MAX_SECONDS, MAX_SWARMS, ADAPTER, NOTEPAD];

/// The submit: the pane gives `save` (it posts and records the post).
fn submit<S: ShellHost>(s: &mut S, tx: &mut Tx, pending: bool, save: fn(&mut S)) {
    if pending {
        return;
    }
    if let Some((key, text)) = invalid(s) {
        // Chromium refuses the submit, focuses the first invalid control and shows its message.
        if LIMIT_FIELDS.contains(&key) && !draft(s)["limits"].as_bool().unwrap_or(false) {
            set_draft(s, "limits", json!(true));
        }
        set(s, INVALID, json!({"key": key, "text": text}));
        tx.focus_when_shown(&format!("{key}-input"), true);
        return;
    }
    if local(s, INVALID).is_some() {
        set(s, INVALID, Value::Null);
    }
    save(s);
    // The post disables the fieldset, and Chromium drops the focus of a disabled control: no
    // element shows it while the post runs or after an error. The form takes it, with no ring
    // (a plain blur in a modal gives it to the first Tab stop, the close button of Settings).
    tx.focus(EDITOR_KEY, false);
    // React `restoreFocus`: when the save closes the editor, Create schedule takes the focus.
    ask_focus(s, tx);
}

/// `shell.local` key: Create schedule takes the focus once the editor closes (React
/// `restoreFocus`): `{"seq", "ring"}`. The pane asks for it from a mounted element.
pub const FOCUS: &str = "advanced.schedules_focus";

/// Records the focus return to Create schedule, with the ring when the keyboard drives
/// (`:focus-visible`).
fn ask_focus<S: ShellHost>(s: &mut S, tx: &Tx) {
    let seq = s.shell().local(FOCUS).and_then(|v| v["seq"].as_u64()).unwrap_or(0) + 1;
    s.act(Action::Local(FOCUS.into(), json!({"seq": seq, "ring": tx.focus_visible()})));
}

/// [`control`], with the message of a refused submit under it. Chromium shows the message in a
/// bubble at the control. This client has no bubble, so a `text-sm text-risk` line takes its place.
fn input<S: ShellHost>(s: &S, key: &'static str, label: &'static str, placeholder: &str, opts: InputOpts, save: fn(&mut S)) -> El {
    let e = control(s, key, label, placeholder, opts, save);
    let Some(msg) = local(s, INVALID).filter(|v| v["key"] == key).and_then(|v| v["text"].as_str()) else { return e };
    col()
        .key(format!("{key}-checked"))
        .w_full()
        .gap(rem(0.25))
        .child(e)
        .child(text(msg.to_owned()).key(format!("{key}-invalid")).role("alert").font(sm(400.0)).color(colors().risk).wrap())
}

/// `inputClass`: `w-full min-h-11 rounded border border-edge bg-panel2 px-3 py-2 text-sm
/// text-txt focus-visible:outline-2 focus-visible:outline-accent`.
fn control<S: ShellHost>(s: &S, key: &'static str, label: &'static str, placeholder: &str, opts: InputOpts, save: fn(&mut S)) -> El {
    let c = colors();
    let edit = s.field(key).cloned().unwrap_or_default();
    let style = if opts.mono { tokens::mono(rem(0.875), 400.0).lh(rem(1.25)) } else { sm(400.0) };
    let mut e = rune::text_input(&edit, style)
        .key(format!("{key}-input"))
        .label(label)
        .color(c.txt)
        .placeholder(placeholder.to_owned(), crate::kit::placeholder_gray())
        // Chromium's selection of a focused `<input>` in the dark scheme (measured on the React
        // reference at 2x).
        .caret(c.txt, tokens::hex("#395778"))
        .w_full()
        .min_w(0.0)
        .min_h(if opts.rows > 1 { rem(1.25) * opts.rows as f32 + 2.0 * rem(0.5) + 2.0 } else { rem(2.75) })
        .px(rem(0.75))
        .py(rem(0.5))
        .radius(rem(0.25))
        .fill(c.panel2)
        .border(1.0, c.edge)
        .border_layout()
        .focus_ring(2.0, 0.0, c.accent)
        .on_edit(move |s: &mut S| s.field_mut(key))
        .on_focus_change(move |s: &mut S, on: bool, tx: &mut Tx| {
            // Chromium selects the text of an `<input>` that Tab focuses, not one that
            // `autoFocus` focuses after a press.
            let auto = on && key == NAME && flag(s, AUTOFOCUS);
            if auto {
                set(s, AUTOFOCUS, json!(false));
            }
            if on && !auto && opts.rows <= 1 && tx.focus_visible() {
                let f = s.field_mut(key);
                let end = f.text.len();
                f.set_selection(0, end);
            }
            reveal_focus(tx, on, &format!("{key}-input"));
            // Chromium's validation bubble goes when its control loses the focus.
            if !on && local(s, INVALID).is_some_and(|v| v["key"] == key) {
                set(s, INVALID, Value::Null);
            }
            if opts.number {
                note_focus(s, key, on);
            }
        });
    if opts.rows <= 1 {
        let pending = opts.disabled;
        e = e.single_line().on_submit(move |s: &mut S, tx: &mut Tx| submit(s, tx, pending, save));
    } else if !opts.disabled {
        e = e.on_input_key(move |s: &mut S, ev, _tx| marionette_ui::enter_line(s.field_mut(key), ev));
    }
    if opts.disabled {
        // The classes set the color, fill and border, so Chromium draws a disabled field as an
        // enabled one.
        e = e.disabled(true);
    }
    if opts.rows <= 1 {
        if opts.number {
            // Chromium shows the spin buttons under the pointer and while the field has the focus.
            let focused = s.shell().local(NUMBER_FOCUS).and_then(Value::as_str) == Some(key);
            let spin = spinner(key).group_opacity(if focused { 1.0 } else { 0.0 }, 1.0);
            return el().key(format!("{key}-number")).w_full().hover_group_pointer().child(e).child(spin);
        }
        return e;
    }
    // Chromium's resize grip of a `<textarea>` in the dark scheme, in the bottom right corner.
    let grip = row()
        .key(format!("{key}-grip"))
        .absolute(0.0, 0.0)
        .w_full()
        .h_full()
        .justify_end()
        .items_end()
        .pr(1.0)
        .pb(1.0)
        .child(
            el().key(format!("{key}-grip-box"))
                .size(12.0, 12.0)
                .child(icon(&GRIP_EDGE, 12.0).key(format!("{key}-grip-edge")).color(tokens::hex("#0e0e0e")).absolute(0.0, 0.0))
                .child(icon(&GRIP, 12.0).key(format!("{key}-grip-lines")).color(tokens::hex("#a7a7a7")).absolute(0.0, 0.0)),
        );
    el().key(format!("{key}-area")).w_full().child(e).child(grip)
}

/// The two lines of Chromium's textarea grip (measured on the React reference at 2x), and their
/// dark edge on the upper left.
static GRIP: Icon = Icon {
    name: "advanced-textarea-grip",
    view: 12.0,
    body: r#"<path d="M4.25 10.75 9.75 5.25M8.25 10.75 9.75 9.25" fill="none" stroke="currentColor" stroke-width="1"/>"#,
};
static GRIP_EDGE: Icon = Icon {
    name: "advanced-textarea-grip-edge",
    view: 12.0,
    body: r#"<path d="M3.25 10.75 9.25 4.75M7.25 10.75 9.25 8.75" fill="none" stroke="currentColor" stroke-width="0.6"/>"#,
};

#[derive(Clone, Copy, Default)]
struct InputOpts {
    rows: u32,
    mono: bool,
    disabled: bool,
    /// `type="number"`: Chromium shows the spin buttons while the field has the focus.
    number: bool,
}

/// `shell.local` key: true from `open` until Name takes its autofocus.
const AUTOFOCUS: &str = "advanced.schedule_autofocus";

/// `shell.local` key: the number field that has the focus, for its spin buttons.
const NUMBER_FOCUS: &str = "advanced.schedule_number_focus";

fn note_focus<S: ShellHost>(s: &mut S, key: &str, on: bool) {
    let now = s.shell().local(NUMBER_FOCUS).and_then(Value::as_str) == Some(key);
    if on != now {
        s.act(Action::Local(NUMBER_FOCUS.into(), if on { json!(key) } else { Value::Null }));
    }
}

/// Chromium scrolls a control that the keyboard focuses with `ScrollAlignment::CenterIfNeeded`:
/// no scroll when it is fully visible, the nearest edge when it is partly visible, and the
/// center when it is fully hidden. Rune's focus reveal gives the first two. This adds the
/// center for a control that is fully outside the page scroller.
fn reveal_focus(tx: &mut Tx, on: bool, key: &str) {
    if !on || !tx.focus_visible() {
        return;
    }
    let key = key.to_owned();
    tx.read_layout_erased(key.clone(), move |_s, rect, tx| {
        let Some([_, y, _, h]) = rect else { return };
        tx.read_layout_erased("settings-content", move |_s, view, tx| {
            let Some([_, vy, _, vh]) = view else { return };
            if y + h <= vy || y >= vy + vh {
                tx.scroll_center_in_instant("settings-content", key);
            }
        });
    });
}

/// Chromium's spin buttons of a focused `<input type="number">` in the dark scheme, at the right
/// of the content box.
fn spinner(key: &str) -> El {
    row()
        .key(format!("{key}-spin"))
        .absolute(0.0, 0.0)
        .w_full()
        .h_full()
        .justify_end()
        .items_center()
        .pr(rem(0.75))
        .child(icon(&SPIN, 15.0).key(format!("{key}-spin-icon")).color(tokens::hex("#e8e8e8")))
}

static SPIN: Icon = Icon {
    name: "advanced-number-spin",
    view: 15.0,
    body: r##"<rect x="1.5" y="0.5" width="12" height="14" rx="1.5" fill="#3b3b3b"/><path d="M5 6 7.5 3.5 10 6Z M5 9 7.5 11.5 10 9Z" fill="currentColor"/>"##,
};

/// `label.block.text-sm`: the label text, then the control on its own line.
fn labeled(key: &str, label: &str, control: El) -> El {
    col().key(format!("{key}-label")).w_full().child(text(label.to_owned()).key(format!("{key}-label-text")).font(sm(400.0)).color(colors().txt).single_line()).child(control)
}

/// [`labeled`] for a `<textarea>`: Chromium sets the inline-block textarea on the text baseline of
/// the label line, so the descent of that line (4.5 px for `text-sm`) shows under it.
fn labeled_area(key: &str, label: &str, control: El) -> El {
    labeled(key, label, control).pb(4.5)
}

fn muted(key: &str, t: &str) -> El {
    text(t.to_owned()).key(key.to_owned()).font(sm(400.0)).color(colors().muted).wrap()
}

/// A native `<select>` with `inputClass`, closed: the value and Chromium's arrow at the right.
/// A press or Enter opens the list of the options under it (`kit::select_key` has the other keys).
fn select<S: ShellHost>(s: &S, key: &'static str, label: &'static str, value: &str, options: &'static [(&'static str, &'static str)], disabled: bool, pick: fn(&mut S, &str)) -> El {
    let c = colors();
    let open = kit::popover_open(s, key);
    let chosen = options.iter().position(|(v, _)| *v == value);
    let shown = chosen.and_then(|i| options.get(i)).map_or(value, |(_, l)| l).to_owned();
    let labels: Vec<String> = options.iter().map(|(_, l)| (*l).to_owned()).collect();
    let mut head = row()
        .key(format!("{key}-select"))
        .role("combobox")
        .label(label)
        .w_full()
        .min_h(rem(2.75))
        .items_center()
        // Chromium's menu list adds 4 px of inner padding before the value, and draws its arrow
        // 4 px from the right border, whatever the `px-3` padding (as `kit::select`).
        .pl(rem(0.75) + 4.0)
        .pr(4.0)
        .py(rem(0.5))
        .radius(rem(0.25))
        .fill(c.panel2)
        .border(1.0, c.edge)
        .border_layout()
        .child(text(shown).key(format!("{key}-value")).font(sm(400.0)).color(c.txt).single_line().truncate().grow(1.0).shrink().min_w(0.0))
        .child(icon(&crate::kit::CHEVRON_DOWN_NATIVE, 12.0).key(format!("{key}-arrow")).color(c.txt));
    if disabled {
        return el().key(format!("{key}-box")).w_full().child(head.opacity(0.5).disabled(true));
    }
    head = head
        .focusable(true)
        .focus_ring(2.0, 0.0, c.accent)
        .cursor(rune::Cursor::Default)
        .on_focus_change(move |_s: &mut S, on: bool, tx: &mut Tx| reveal_focus(tx, on, &format!("{key}-select")))
        .on_press(move |s: &mut S, _tx: &mut Tx| kit::toggle_popover(s, key))
        .on_key(move |s: &mut S, k: &KeyEvent, _tx: &mut Tx| {
            // The Settings overlay takes Escape first. The composer pane has no overlay.
            if k.key == Key::Escape && kit::popover_open(s, key) {
                kit::toggle_popover(s, key);
                return true;
            }
            kit::select_key(s, key, &labels, chosen, k, |s, i| {
                if let Some((v, _)) = options.get(i) {
                    pick(s, v);
                }
            })
        });
    let mut out = el().key(format!("{key}-box")).w_full().child(head);
    if open {
        let items: Vec<El> = options
            .iter()
            .enumerate()
            .map(|(i, (v, l))| {
                let v = *v;
                let option = row()
                    .key(format!("{key}-option-{v}"))
                    .role("option")
                    .label(*l)
                    .w_full()
                    .px(rem(0.75))
                    .py(2.0)
                    .child(text(*l).key(format!("{key}-option-{v}-text")).font(sm(400.0)).color(c.txt).single_line())
                    .on_press(move |s: &mut S, _tx: &mut Tx| {
                        if chosen != Some(i) {
                            pick(s, v);
                        }
                        kit::toggle_popover(s, key);
                    });
                kit::paint_option(s, option, i)
            })
            .collect();
        let list = col().key(format!("{key}-list")).role("listbox").w_full().py(2.0).radius(rem(0.25)).fill(c.panel2).border(1.0, c.edge).border_layout().children(items);
        out = out.child(list.absolute(0.0, rem(2.75) + 2.0).paint_order(10));
    }
    out
}

/// Chrome's native checkbox in the dark scheme (13 px; colors from the Safety page reference).
fn checkbox<S: ShellHost>(key: &'static str, label: &'static str, checked: bool, disabled: bool, on: fn(&mut S)) -> El {
    let dark = tokens::hex("#3b3b3b");
    let fill = match (checked, disabled) {
        (true, false) => tokens::hex("#99c8ff"),
        (true, true) => tokens::hex("#757575"),
        (false, _) => dark,
    };
    let mut b = el().key(format!("{key}-box")).role("checkbox").label(label).checked(checked).w(13.0).h(13.0).ml(1.0).radius(2.0).fill(fill);
    b = if checked { b.child(icon(&CHECK, 13.0).color(dark)) } else { b.border(1.0, tokens::hex(if disabled { "#626262" } else { "#858585" })) };
    if !disabled {
        b = b.focusable(true).focus_ring(2.0, 1.0, colors().accent).on_press(move |s: &mut S, _tx: &mut Tx| on(s));
    }
    // `label.flex.min-h-11.items-center.gap-2.text-sm`: a press on the text toggles too.
    let mut r = row().key(key.to_owned()).w_full().min_h(rem(2.75)).items_center().gap(rem(0.5)).child(b).child(text(label).key(format!("{key}-text")).font(sm(400.0)).color(colors().txt).single_line());
    if !disabled {
        r = r.on_press(move |s: &mut S, _tx: &mut Tx| on(s));
    }
    r
}

static CHECK: Icon = Icon {
    name: "advanced-checkbox-check",
    view: 13.0,
    body: r#"<path d="M3.2 6.8 5.4 9 9.9 4.3" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// Chromium's `<summary>` marker: a small filled triangle, right when closed and down when open.
static MARK_CLOSED: Icon = Icon { name: "advanced-summary-closed", view: 10.0, body: r#"<path d="M2 1 8 5 2 9Z" fill="currentColor"/>"# };
static MARK_OPEN: Icon = Icon { name: "advanced-summary-open", view: 10.0, body: r#"<path d="M2 1.5 8.5 1.5 5.25 8Z" fill="currentColor"/>"# };

/// The `scheduleButton` of the pane, given by the pane so both share one look.
pub type Button<S> = fn(String, &str, bool, Box<dyn Fn(&mut S, &mut Tx)>) -> El;

/// The editor form. `pending`: a schedule post is in flight (the fieldset is disabled).
/// `button` draws a `scheduleButton`, `save` posts the draft.
pub fn view<S: ShellHost>(s: &S, pending: bool, button: Button<S>, save: fn(&mut S)) -> El {
    let c = colors();
    let init = initial(s);
    let d = draft(s);
    let interval = d["interval"].as_bool().unwrap_or(false);
    let title = match &init {
        Some(sc) => format!("Edit {}", str_of(sc, "name")),
        None => "New schedule".into(),
    };
    let dis = InputOpts { disabled: pending, ..Default::default() };
    let mut fields: Vec<El> = vec![
        labeled("sched-name", "Name", input(s, NAME, "Name", "", dis, save)),
        labeled_area("sched-objective", "Objective", input(s, OBJECTIVE, "Objective", "", InputOpts { rows: 3, ..dis }, save)),
        labeled("sched-repo", "Project path", input(s, REPO, "Project path", "Absolute project path", dis, save)),
    ];
    let delivery = init.as_ref().map(|sc| str_of(sc, "delivery_mode")).filter(|m| !m.is_empty());
    fields.push(muted(
        "sched-delivery",
        &match delivery {
            Some(m) => format!("Existing delivery mode {m} is preserved; its target is configured by the daemon integration."),
            None => "Each run starts a fresh session in this saved project. Switching projects or chats does not change it.".into(),
        },
    ));
    fields.push(labeled("sched-driver", "Driver", input(s, DRIVER, "Driver", "provider:model", dis, save)));
    fields.push(labeled(
        "sched-timing",
        "Timing",
        select(s, "sched-timing", "Timing", if interval { "interval" } else { "cron" }, &TIMING, pending, |s, v| {
            let to_interval = v == "interval";
            set_draft(s, "interval", json!(to_interval));
            set_draft(s, "missed_policy", json!("once"));
            *s.field_mut(MINUTES) = rune::TextEdit::new(if to_interval { "5" } else { "" });
            *s.field_mut(CRON) = rune::TextEdit::new(if to_interval { "" } else { "0 9 * * *" });
        }),
    ));
    fields.push(if interval {
        labeled("sched-minutes", "Every (minutes)", input(s, MINUTES, "Every (minutes)", "", InputOpts { number: true, ..dis }, save))
    } else {
        labeled("sched-cron", "Cron expression", input(s, CRON, "Cron expression", "", InputOpts { mono: true, ..dis }, save))
    });
    fields.push(muted("sched-cron-help", "Minute hour day-of-month month day-of-week. Example: 0 9 * * 1-5 runs weekdays at 09:00."));
    fields.push(labeled("sched-zone", "Timezone", input(s, ZONE, "Timezone", "America/Chicago", dis, save)));
    fields.push(muted(
        "sched-zone-help",
        "Use an IANA name such as America/Chicago or UTC. Empty uses the daemon host\u{2019}s local timezone. Spring gaps are skipped; repeated fall minutes run once at the first occurrence.",
    ));
    let missed = d["missed_policy"].as_str().unwrap_or("once").to_owned();
    fields.push(labeled(
        "sched-missed",
        "Missed runs",
        select(s, "sched-missed", "Missed runs", &missed, &MISSED, pending || interval, |s, v| set_draft(s, "missed_policy", json!(v))),
    ));
    if init.is_none() {
        let on = d["enabled"].as_bool().unwrap_or(true);
        fields.push(checkbox("sched-enabled", "Enable schedule after saving", on, pending, |s: &mut S| {
            let now = draft(s)["enabled"].as_bool().unwrap_or(true);
            set_draft(s, "enabled", json!(!now));
        }));
    }
    fields.push(limits(s, &d, pending, dis, save));
    let fieldset = col().key("sched-fieldset").w_full().gap(rem(0.75)).children(fields);

    let save_label = if pending { "Saving schedule\u{2026}" } else { "Save schedule" };
    let buttons = row()
        .key("sched-buttons")
        .flex_wrap()
        .gap(rem(0.5))
        .child(button("sched-save".into(), save_label, pending, Box::new(move |s: &mut S, tx: &mut Tx| submit(s, tx, false, save))))
        .child(button(
            "sched-cancel".into(),
            "Cancel",
            pending,
            Box::new(|s: &mut S, tx: &mut Tx| {
                close(s);
                s.act(Action::Local("advanced.schedules_error".into(), Value::Null));
                // React gives the focus back to Create schedule (`restoreFocus`).
                ask_focus(s, tx);
            }),
        ));
    col()
        .key(EDITOR_KEY)
        .role("form")
        .focusable(true)
        .tab_index(-1)
        .label(if init.is_some() { "Edit schedule" } else { "New schedule" })
        .w_full()
        .gap(rem(0.75))
        .padding(rem(0.75))
        .radius(rem(0.25))
        .fill(c.panel)
        .border(1.0, c.edge)
        .border_layout()
        .child(text(title).key("sched-title").role("heading").font(sm(500.0)).color(c.txt).wrap())
        .child(fieldset)
        .child(buttons)
}

/// `<details>` "Run limits and continuity".
fn limits<S: ShellHost>(s: &S, d: &Value, pending: bool, dis: InputOpts, save: fn(&mut S)) -> El {
    let c = colors();
    let open = d["limits"].as_bool().unwrap_or(false);
    let toggle = |s: &mut S| {
        let now = draft(s)["limits"].as_bool().unwrap_or(false);
        set_draft(s, "limits", json!(!now));
    };
    let mut summary = row()
        .key("sched-limits-summary")
        .role("button")
        .label("Run limits and continuity")
        .w_full()
        .min_h(rem(2.75))
        .py(rem(0.5))
        // A block `<summary>`: the line sits at the top of the `min-h-11` box, under `py-2`.
        .items_start()
        .child(
            row()
                .key("sched-limits-line")
                .items_center()
                .gap(if open { 2.0 } else { rem(0.375) })
                .child(icon(if open { &MARK_OPEN } else { &MARK_CLOSED }, if open { 10.0 } else { rem(0.5) }).key("sched-limits-mark").color(c.txt))
                .child(text("Run limits and continuity").key("sched-limits-text").font(sm(400.0)).color(c.txt).single_line()),
        );
    if !pending {
        summary = summary
            .focusable(true)
            .press_on_return()
            // `focus-visible:outline` with the global `outline-offset: -2px` of `index.css`.
            .focus_ring(2.0, -2.0, c.accent)
            .cursor(rune::Cursor::Pointer)
            .on_focus_change(|_s: &mut S, on: bool, tx: &mut Tx| reveal_focus(tx, on, "sched-limits-summary"))
            .on_press(move |s: &mut S, _tx: &mut Tx| toggle(s));
    }
    let mut out = col().key("sched-limits").w_full().child(summary);
    if open {
        let failure = d["failure_deliver"].as_str().unwrap_or("route").to_owned();
        let monitor = d["monitor_mode"].as_bool().unwrap_or(false);
        out = out.child(
            col()
                .key("sched-limits-body")
                .w_full()
                .gap(rem(0.75))
                .child(muted("sched-limits-help", "Zero uses the governor default. Runs use the saved driver and project. Intervals run the latest missed occurrence once."))
                .child(labeled("sched-max-tokens", "Maximum tokens", input(s, MAX_TOKENS, "Maximum tokens", "", InputOpts { number: true, ..dis }, save)))
                .child(labeled("sched-max-seconds", "Maximum seconds", input(s, MAX_SECONDS, "Maximum seconds", "", InputOpts { number: true, ..dis }, save)))
                .child(labeled("sched-max-swarms", "Maximum swarms", input(s, MAX_SWARMS, "Maximum swarms", "", InputOpts { number: true, ..dis }, save)))
                .child(labeled("sched-adapter", "Swarm adapter", input(s, ADAPTER, "Swarm adapter", "", dis, save)))
                .child(checkbox("sched-monitor", "Monitor with continuity", monitor, pending, |s: &mut S| {
                    let now = draft(s)["monitor_mode"].as_bool().unwrap_or(false);
                    set_draft(s, "monitor_mode", json!(!now));
                }))
                .child(labeled_area("sched-notepad", "Notepad", input(s, NOTEPAD, "Notepad", "", InputOpts { rows: 2, ..dis }, save)))
                .child(labeled(
                    "sched-failure",
                    "Failure notifications",
                    select(s, "sched-failure", "Failure notifications", &failure, &FAILURE, pending, |s, v| set_draft(s, "failure_deliver", json!(v))),
                )),
        );
    }
    out
}

/// A number as JavaScript prints it (`60`, `1.5`).
fn js_number(v: f64) -> String {
    if v.fract() == 0.0 { format!("{}", v as i64) } else { format!("{v}") }
}

#[cfg(test)]
mod tests {
    use super::*;
    use marionette_ui::Shell;
    use std::collections::HashMap;

    #[derive(Default)]
    struct H {
        shell: Shell,
        fields: HashMap<String, rune::TextEdit>,
    }
    impl ShellHost for H {
        fn shell(&self) -> &Shell {
            &self.shell
        }
        fn act(&mut self, a: Action) {
            if let Action::Local(k, v) = a {
                self.shell.local.insert(k, v);
            }
        }
        fn field(&self, k: &str) -> Option<&rune::TextEdit> {
            self.fields.get(k)
        }
        fn field_mut(&mut self, k: &str) -> &mut rune::TextEdit {
            self.fields.entry(k.into()).or_default()
        }
    }

    fn opened(schedule: Option<Value>) -> H {
        let mut h = H::default();
        open(&mut h, schedule.as_ref());
        h
    }

    /// A new schedule has the React defaults and posts to `add` with `enabled` and a request id.
    #[test]
    fn create_body_has_the_react_defaults() {
        let mut h = opened(None);
        *h.field_mut(NAME) = rune::TextEdit::new("Weekly report");
        let (path, b) = body(&h);
        assert_eq!(path, "/api/schedules/add");
        assert_eq!(b["cron"], "0 9 * * *");
        assert_eq!(b["timezone"], "UTC");
        assert_eq!(b["swarm_adapter"], "agentic");
        assert_eq!(b["interval_seconds"], 0);
        assert_eq!(b["missed_policy"], "once");
        assert_eq!(b["failure_deliver"], "route");
        assert_eq!(b["enabled"], true);
        assert_eq!(b["max_tokens"], 0);
        assert!(b["request_id"].as_str().is_some_and(|r| r.len() == 36));
        assert!(!valid(&h), "objective, project and driver are required");
    }

    /// An edit keeps the interval in minutes, sends the revision and no `enabled`.
    #[test]
    fn edit_body_keeps_the_interval_and_revision() {
        let h = opened(Some(json!({"id": "s2", "name": "Hourly", "objective": "o", "cron": "", "interval_seconds": 3600, "repo": "/Users/dev/work", "enabled": true, "revision": 4})));
        assert_eq!(ftext(&h, MINUTES), "60");
        let (path, b) = body(&h);
        assert_eq!(path, "/api/schedules/update");
        // The backend takes only an integer (`schedule_core.py`: `type(...) is not int`).
        assert!(b["interval_seconds"].is_i64(), "{}", b["interval_seconds"]);
        assert_eq!(b["interval_seconds"], 3600);
        assert_eq!(b["cron"], "");
        assert_eq!(b["revision"], 4);
        assert_eq!(b["id"], "s2");
        assert!(b.get("enabled").is_none() && b.get("request_id").is_none());
        assert!(valid(&h), "an edit does not need a driver");
    }

    fn set_text(h: &mut H, key: &str, t: &str) {
        *h.field_mut(key) = rune::TextEdit::new(t);
    }

    /// A create form with every required field set.
    fn filled() -> H {
        let mut h = opened(None);
        for (k, v) in [(NAME, "n"), (OBJECTIVE, "o"), (REPO, "/Users/dev/work"), (DRIVER, "p:m")] {
            set_text(&mut h, k, v);
        }
        h
    }

    /// The interval in minutes posts whole seconds, and a fraction stays a number.
    #[test]
    fn interval_minutes_post_whole_seconds() {
        let mut h = filled();
        set_draft(&mut h, "interval", json!(true));
        set_text(&mut h, MINUTES, "5");
        assert!(body(&h).1["interval_seconds"].is_i64());
        assert_eq!(body(&h).1["interval_seconds"], 300);
        set_text(&mut h, MINUTES, "abc");
        assert!(body(&h).1["interval_seconds"].is_null());
    }

    /// Chromium refuses the first bad control in form order, with its message.
    #[test]
    fn invalid_names_the_first_bad_control() {
        let mut h = filled();
        assert_eq!(invalid(&h), None);
        set_draft(&mut h, "interval", json!(true));
        for (minutes, want) in [
            ("0", Some("Value must be greater than or equal to 1.")),
            ("525601", Some("Value must be less than or equal to 525600.")),
            ("1.5", Some("Please enter a valid value. The two nearest valid values are 1 and 2.")),
            ("", Some(MISSING)),
            ("x", Some("Please enter a number.")),
            ("525600", None),
        ] {
            set_text(&mut h, MINUTES, minutes);
            assert_eq!(invalid(&h).map(|(_, m)| m), want.map(str::to_owned), "minutes {minutes:?}");
        }
        set_text(&mut h, MAX_SECONDS, "-5");
        assert_eq!(invalid(&h), Some((MAX_SECONDS, "Value must be greater than or equal to 0.".to_owned())));
        // An earlier field wins.
        set_text(&mut h, NAME, " ");
        assert_eq!(invalid(&h).map(|(k, _)| k), Some(NAME));
    }

    /// The Notepad counts UTF-16 units against `maxLength` 4096.
    #[test]
    fn notepad_over_its_limit_is_refused() {
        let mut h = filled();
        set_text(&mut h, NOTEPAD, &"a".repeat(4096));
        assert_eq!(invalid(&h), None);
        set_text(&mut h, NOTEPAD, &"\u{1D11E}".repeat(2049));
        assert_eq!(invalid(&h).map(|(k, _)| k), Some(NOTEPAD));
    }

    /// A refused submit does not post, names the control and opens "Run limits" for a limit.
    #[test]
    fn a_refused_submit_does_not_save() {
        thread_local!(static SAVED: std::cell::Cell<u32> = const { std::cell::Cell::new(0) });
        fn save(_: &mut H) {
            SAVED.with(|c| c.set(c.get() + 1));
        }
        let mut h = filled();
        set_text(&mut h, MAX_TOKENS, "");
        let mut tx = rune::Tx::default();
        submit(&mut h, &mut tx, false, save);
        assert_eq!(SAVED.with(|c| c.get()), 0);
        assert_eq!(local(&h, INVALID).map(|v| v["key"].clone()), Some(json!(MAX_TOKENS)));
        assert_eq!(draft(&h)["limits"], true);
        set_text(&mut h, MAX_TOKENS, "0");
        submit(&mut h, &mut tx, false, save);
        assert_eq!(SAVED.with(|c| c.get()), 1);
        assert!(local(&h, INVALID).is_none());
    }
}
