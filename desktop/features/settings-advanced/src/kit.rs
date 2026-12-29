//! Small parts of the Advanced page: the `FIELD` input and select, the Lucide icons, the
//! helpers for local state and for the reply of a post.

use marionette_ui::settings::{POPOVER, font, radius};
use marionette_ui::tokens::{self, colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::{AnimExt, Color, Curve, Easing, El, Icon, Key, KeyEvent, TextStyle, Tx, el, icon, row, text};
use serde_json::{Value, json};

/// The backend `error` field at the end of a client error text (`"<path>: HTTP 500: <error>"`).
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

/// A local value, with JSON null as no value.
pub fn local<'a, S: ShellHost>(s: &'a S, key: &str) -> Option<&'a Value> {
    s.shell().local(key).filter(|v| !v.is_null())
}

pub fn flag<S: ShellHost>(s: &S, key: &str) -> bool {
    local(s, key).and_then(Value::as_bool).unwrap_or(false)
}

pub fn set<S: ShellHost>(s: &mut S, key: &str, v: Value) {
    s.act(Action::Local(key.into(), v));
}

/// Clears a local key if it has a value.
pub fn clear<S: ShellHost>(s: &mut S, key: &str) {
    if local(s, key).is_some() {
        set(s, key, Value::Null);
    }
}

pub fn field_text<S: ShellHost>(s: &S, key: &str) -> String {
    s.field(key).map(|f| f.text.clone()).unwrap_or_default()
}

/// Puts `text` in field `key`.
pub fn set_field<S: ShellHost>(s: &mut S, key: &str, text: &str) {
    *s.field_mut(key) = rune::TextEdit::new(text);
}

/// An element that runs `f` once with the reply of the post to `path`, when the reply is in and
/// local `pending` names this post. Then it clears `pending` and the reply, and starts the next
/// post that waits in the queue of `pending`. `tag` makes the key new for each post.
pub fn settle<S: ShellHost>(s: &S, pending: &str, path: &'static str, f: impl Fn(&mut S, &Value, Result<Value, String>) + 'static) -> Option<El> {
    let p = local(s, pending)?.clone();
    if p["path"].as_str() != Some(path) || s.shell().is_posting(path) {
        return None;
    }
    let reply = s.shell().posted(path)?.clone();
    let tag = p["seq"].as_u64().unwrap_or(0);
    let pending = pending.to_owned();
    Some(el().key(format!("advanced-settle-{pending}-{tag}")).size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| {
        finish(s, &pending, path, |s| f(s, &p, reply.clone()));
    }))
}

/// The end of the post in `pending`: takes the reply, runs `f`, and starts the next post in the
/// queue (`f` can start its own post first).
pub fn finish<S: ShellHost>(s: &mut S, pending: &str, path: &str, f: impl FnOnce(&mut S)) {
    set(s, pending, Value::Null);
    s.act(Action::ForgetPost(path.into()));
    f(s);
    if local(s, pending).is_some() {
        return;
    }
    let queue = queue_key(pending);
    let mut waiting = local(s, &queue).and_then(Value::as_array).cloned().unwrap_or_default();
    if waiting.is_empty() {
        return;
    }
    let mut next = waiting.remove(0);
    set(s, &queue, json!(waiting));
    if let Some(path) = next["path"].as_str().map(str::to_owned) {
        post(s, pending, &path, next["body"].take(), next["extra"].take());
    }
}

/// The posts that wait for the post in `pending`: `[{"path", "body", "extra"}, ...]`.
fn queue_key(pending: &str) -> String {
    format!("{pending}.queue")
}

/// Clears `pending` and its queue.
pub fn clear_posts<S: ShellHost>(s: &mut S, pending: &str) {
    clear(s, pending);
    clear(s, &queue_key(pending));
}

/// Starts a post and records it in local `pending` (with `extra` fields) for [`settle`]. While
/// an earlier post of `pending` is in flight, the new one waits in a queue: the client keeps one
/// reply for each path, and React awaits each call alone.
pub fn post<S: ShellHost>(s: &mut S, pending: &str, path: &str, body: Value, extra: Value) {
    if local(s, pending).is_some() {
        let queue = queue_key(pending);
        let mut waiting = local(s, &queue).and_then(Value::as_array).cloned().unwrap_or_default();
        waiting.push(json!({"path": path, "body": body, "extra": extra}));
        return set(s, &queue, json!(waiting));
    }
    mark(s, pending, path, extra);
    s.act(Action::Post { path: path.into(), body });
}

/// Records a post in local `pending` (with `extra` fields) for [`settle`].
fn mark<S: ShellHost>(s: &mut S, pending: &str, path: &str, extra: Value) {
    let seq = s.shell().local("advanced.seq").and_then(Value::as_u64).unwrap_or(0) + 1;
    set(s, "advanced.seq", json!(seq));
    let mut p = if extra.is_object() { extra } else { json!({}) };
    p["path"] = json!(path);
    p["seq"] = json!(seq);
    set(s, pending, p);
}

/// The `shell.local` list of the config posts (`mn_settings::config::POSTS`).
pub const CONFIG_POSTS: &str = "settings.config_posts";

/// As [`post`], but the post goes through the config list of the Settings overlay (a copy of
/// `mn_settings::config::push`: a page crate cannot depend on `mn-settings`). The overlay
/// follows the post also after the page closes and sends `config-changed` when it works. A post
/// waits while an earlier config post to its path is in flight.
pub fn post_config<S: ShellHost>(s: &mut S, pending: &str, path: &str, body: Value) {
    mark(s, pending, path, json!({}));
    let mut list = s.shell().local(CONFIG_POSTS).and_then(Value::as_array).cloned().unwrap_or_default();
    let waits = list.iter().any(|e| e["path"] == path);
    if !waits {
        s.act(Action::Post { path: path.into(), body: body.clone() });
    }
    list.push(json!({ "path": path, "body": if waits { body } else { Value::Null }, "sent": !waits, "need": { "ok": true }, "after": [] }));
    s.act(Action::Local(CONFIG_POSTS.into(), Value::Array(list)));
}

/// The pending key of one post path under `base`. Each path has its own key, so a second action
/// on another path does not drop the result of the first (React awaits each call alone).
pub fn slot(base: &str, path: &str) -> String {
    format!("{base}:{path}")
}

/// Is the post recorded in `pending` in flight (React `busy`)?
pub fn pending<S: ShellHost>(s: &S, key: &str) -> bool {
    local(s, key).is_some()
}

/// Tailwind preflight `::placeholder`: `gray-400`.
pub fn placeholder_gray() -> Color {
    tokens::hex("#9ca3af")
}

/// The line of a field: the body line of 1.5 x its size. Tailwind's preflight gives each input
/// `line-height: inherit`. A `FIELD` box (SF Mono 11 px, `py-0.5`) is 44 to 45 px at 2x in the
/// React references at 1280 px: 2 px of border, 2 x 0.125 rem of padding and a 16.5 px line.
pub fn pane_line(size: f32) -> f32 {
    size * 1.5
}

/// The line of a closed `<select>`: Chromium's `normal` line of the font (a menu list does not
/// take `line-height`).
pub fn normal_line(mono: bool, size: f32) -> f32 {
    size * if mono { 1.29 } else { 1.19 }
}

/// `font-mono` text: SF Mono with the body letter spacing. The Rune system mono advance is about
/// 0.0145 em wider than the one of Chromium (measured in `features/state/src/kit.rs`; here the
/// hook command `python3 scripts/notify.py ...` at 11 px was 9 px wider). The tracking takes the
/// difference back.
pub fn mono(size: f32, weight: f32) -> TextStyle {
    tokens::mono(size, weight).tracking(marionette_ui::settings::body_tracking() - 0.0145 * size)
}

/// Options of a text field.
pub struct Field {
    pub key: &'static str,
    pub label: &'static str,
    pub placeholder: String,
    pub placeholder_color: Color,
    pub mono: bool,
    pub size: f32,
    pub px: f32,
    pub py: f32,
    pub fill: Color,
    pub secret: bool,
    pub disabled: bool,
    /// The line height. `None`: the `normal` line of the font. A pane field (memory, skills)
    /// inherits the body line of 1.5 through Tailwind's preflight `line-height: inherit`.
    pub line: Option<f32>,
}

impl Field {
    /// `FIELD`: `bg-panel border border-edge rounded px-2 py-0.5 text-ui-11 text-txt font-mono
    /// focus:border-accent`.
    pub fn new(key: &'static str, label: &'static str, placeholder: &str) -> Self {
        Self { key, label, placeholder: placeholder.to_owned(), placeholder_color: placeholder_gray(), mono: true, size: 11.0, px: rem(0.5), py: rem(0.125), fill: colors().panel, secret: false, disabled: false, line: None }
    }
}

/// The text field. `on_submit` runs on Enter.
pub fn field<S: ShellHost>(s: &S, f: Field, on_submit: Option<fn(&mut S)>) -> El {
    let c = colors();
    let focus_key = format!("{}.focus", f.key);
    let focused = flag(s, &focus_key);
    let mut edit = s.field(f.key).cloned().unwrap_or_default();
    let shown_text = edit.text.clone();
    if f.secret {
        // `type="password"`: Chromium draws one disc for each character.
        edit = rune::TextEdit::new(&"\u{2022}".repeat(shown_text.chars().count()));
    }
    let style: TextStyle = if f.mono { mono(f.size, 400.0) } else { font(f.size, 400.0) };
    let line = f.line.unwrap_or_else(|| pane_line(f.size));
    let key = f.key;
    let mut input = rune::text_input(&edit, style.lh(line))
        .key(format!("{key}-input"))
        .label(f.label)
        .single_line()
        .color(c.txt)
        .placeholder(f.placeholder.clone(), f.placeholder_color)
        .caret(c.txt, c.accent.alpha(0.3))
        .on_focus_change(move |s: &mut S, on: bool, _tx: &mut Tx| s.act(Action::Local(format!("{key}.focus"), json!(on))))
        .min_w(0.0)
        .px(f.px)
        .py(f.py)
        .radius(radius())
        .fill(f.fill)
        .border(1.0, if focused { c.accent } else { c.edge })
        .focus_border(c.accent)
        .border_layout()
        .no_focus_ring();
    // A secret field edits the real text. The mask has one disc for each character, so the
    // caret positions of the mask and the real text agree.
    input = input.on_edit(move |s: &mut S| s.field_mut(key));
    if let Some(go) = on_submit {
        input = input.on_submit(move |s: &mut S, _tx: &mut Tx| go(s));
    }
    if f.disabled {
        input = input.disabled(true).opacity(0.5);
    }
    input
}

/// Is the option list of the select `key` open? `settings::POPOVER` is the only record, so the
/// Escape of the Settings overlay closes the list.
pub fn popover_open<S: ShellHost>(s: &S, key: &str) -> bool {
    local(s, POPOVER).and_then(Value::as_str) == Some(key)
}

/// `shell.local` key: the index of the option that the keyboard highlights in the open list. No
/// value: the highlight is on the chosen option, and the list does not draw it.
const HIGHLIGHT: &str = "advanced.select_at";

pub fn highlight<S: ShellHost>(s: &S) -> Option<usize> {
    local(s, HIGHLIGHT).and_then(Value::as_u64).map(|n| n as usize)
}

/// Opens or closes the option list of the select `key`, with no highlight.
pub fn toggle_popover<S: ShellHost>(s: &mut S, key: &str) {
    let open = popover_open(s, key);
    clear(s, HIGHLIGHT);
    set(s, POPOVER, if open { Value::Null } else { json!(key) });
}

/// What a key does on a select.
#[derive(Debug, PartialEq, Eq)]
pub enum Step {
    /// The key is not for the select.
    Ignore,
    Toggle,
    /// Moves the highlight of the open list.
    Highlight(usize),
    /// Takes the option and closes the list.
    Choose(usize),
}

/// The step of a key, as Chromium does. `at`: the highlighted option of the open list, or the
/// chosen option of the closed select. The arrows and letters choose at once on the closed
/// select, and only move the highlight in the open list.
pub fn select_step(labels: &[String], open: bool, at: usize, k: &KeyEvent) -> Step {
    let n = labels.len();
    let go = |i: usize| if open { Step::Highlight(i) } else { Step::Choose(i) };
    let press = if open { Step::Choose(at) } else { Step::Toggle };
    match &k.key {
        Key::Enter => press,
        Key::Text(t) if t == " " => press,
        Key::Up | Key::Down if k.mods.alt && !open => Step::Toggle,
        Key::Up => go(at.saturating_sub(1)),
        Key::Down => go((at + 1).min(n.saturating_sub(1))),
        // Type-ahead: the next option after `at` whose label starts with the letter.
        Key::Text(t) if !k.mods.cmd && !k.mods.ctrl && !k.mods.alt && !t.trim().is_empty() => {
            let t = t.trim().to_lowercase();
            (1..=n).map(|d| (at + d) % n).find(|&i| labels[i].to_lowercase().starts_with(&t)).map_or(Step::Ignore, go)
        }
        _ => Step::Ignore,
    }
}

/// Runs a key on the select `key`. `chosen`: the index of its value. `pick` gets the index of a
/// new option (not of the chosen one, as `onChange`). True when the select takes the key.
pub fn select_key<S: ShellHost>(s: &mut S, key: &str, labels: &[String], chosen: Option<usize>, k: &KeyEvent, pick: impl FnOnce(&mut S, usize)) -> bool {
    let open = popover_open(s, key);
    let at = if open { highlight(s).or(chosen) } else { chosen }.unwrap_or(0);
    match select_step(labels, open, at, k) {
        Step::Ignore => return false,
        Step::Toggle => toggle_popover(s, key),
        Step::Highlight(i) => set(s, HIGHLIGHT, json!(i)),
        Step::Choose(i) => {
            if open {
                toggle_popover(s, key);
            }
            if i < labels.len() && chosen != Some(i) {
                pick(s, i);
            }
        }
    }
    true
}

/// The highlight of option `i` in an open list: the one of the keyboard, else the one under the
/// pointer. The pointer takes the highlight back from the keyboard.
pub fn paint_option<S: ShellHost>(s: &S, option: El, i: usize) -> El {
    let fill = colors().accent.alpha(0.25);
    let option = option.on_hover_change(|s: &mut S, on: bool, _tx: &mut Tx| {
        if on {
            clear(s, HIGHLIGHT);
        }
    });
    match highlight(s) {
        None => option.hover(fill),
        Some(at) if at == i => option.fill(fill),
        Some(_) => option,
    }
}

/// A native `<select>` in the `FIELD` style, closed: the value and Chromium's arrow. A press
/// opens a list of the options under it (the native list is not in a capture).
pub fn select<S: ShellHost>(s: &S, key: &'static str, label: &'static str, value: &str, options: &[String], mono: bool, size: f32, px: f32, py: f32, line: Option<f32>, fill: Color, on_pick: fn(&mut S, &str)) -> El {
    let c = colors();
    let style: TextStyle = if mono { self::mono(size, 400.0) } else { font(size, 400.0) };
    let line = line.unwrap_or_else(|| normal_line(mono, size));
    let open = popover_open(s, key);
    let chosen = options.iter().position(|o| o == value);
    let labels = options.to_vec();
    // Chromium sizes a select to its widest option, plus the arrow box.
    let widest = options.iter().map(String::as_str).chain([value]).map(|o| rune::text::measure(o, &[], style, None).0).fold(0.0, f32::max);
    let w = widest + 2.0 * px + ARROW_BOX + 2.0;
    let arrow = icon(&CHEVRON_DOWN_NATIVE, 12.0).key(format!("{key}-arrow")).color(c.txt);
    let head = row()
        .key(format!("{key}-select"))
        .role("combobox")
        .label(label)
        .focusable(true)
        .cursor(rune::Cursor::Default)
        .items_center()
        .w(w)
        // Chromium's menu list adds 4 px of inner padding before the value.
        .pl(px + 4.0)
        .pr(4.0)
        .py(py)
        .radius(radius())
        .fill(fill)
        .border(1.0, c.edge)
        .border_layout()
        .child(text(value.to_owned()).key(format!("{key}-value")).font(style.lh(line)).color(c.txt).single_line().grow(1.0))
        .child(arrow)
        .on_key(move |s: &mut S, k: &KeyEvent, _tx: &mut Tx| {
            select_key(s, key, &labels, chosen, k, |s, i| {
                if let Some(v) = labels.get(i) {
                    on_pick(s, v);
                }
            })
        })
        .on_press(move |s: &mut S, _tx: &mut Tx| toggle_popover(s, key));
    let mut out = el().key(format!("{key}-box")).child(head);
    if open {
        let items: Vec<El> = options
            .iter()
            .enumerate()
            .map(|(i, o)| {
                let v = o.clone();
                let option = row()
                    .key(format!("{key}-option-{o}"))
                    .role("option")
                    .label(o.clone())
                    .px(px)
                    .py(2.0)
                    .w_full()
                    .child(text(o.clone()).key(format!("{key}-option-{o}-text")).font(style.lh(size * 1.5)).color(c.txt).single_line())
                    .on_press(move |s: &mut S, _tx: &mut Tx| {
                        if chosen != Some(i) {
                            on_pick(s, &v);
                        }
                        toggle_popover(s, key);
                    });
                paint_option(s, option, i)
            })
            .collect();
        let list = rune::col().key(format!("{key}-list")).role("listbox").w(w).py(2.0).radius(radius()).fill(c.panel2).border(1.0, c.edge).border_layout().children(items);
        out = out.child(list.absolute(0.0, line + 2.0 * py + 2.0).paint_order(10));
    }
    out
}

/// The width that Chromium gives the arrow of a select (from the React reference).
const ARROW_BOX: f32 = 20.0;

/// Chromium's select arrow (a thin chevron).
pub static CHEVRON_DOWN_NATIVE: Icon = Icon {
    name: "advanced-select-arrow",
    view: 24.0,
    body: r#"<path d="m6 9 6 6 6-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

pub static BRAIN: Icon = Icon {
    name: "lucide-brain",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5a3 3 0 1 0-5.997.125 4 4 0 0 0-2.526 5.77 4 4 0 0 0 .556 6.588A4 4 0 1 0 12 18Z"/><path d="M12 5a3 3 0 1 1 5.997.125 4 4 0 0 1 2.526 5.77 4 4 0 0 1-.556 6.588A4 4 0 1 1 12 18Z"/><path d="M15 13a4.5 4.5 0 0 1-3-4 4.5 4.5 0 0 1-3 4"/><path d="M17.599 6.5a3 3 0 0 0 .399-1.375"/><path d="M6.003 5.125A3 3 0 0 0 6.401 6.5"/><path d="M3.477 10.896a4 4 0 0 1 .585-.396"/><path d="M19.938 10.5a4 4 0 0 1 .585.396"/><path d="M6 18a4 4 0 0 1-1.967-.516"/><path d="M19.967 17.484A4 4 0 0 1 18 18"/></g>"#,
};
pub static TRASH: Icon = Icon {
    name: "lucide-trash-2",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/><line x1="10" x2="10" y1="11" y2="17"/><line x1="14" x2="14" y1="11" y2="17"/></g>"#,
};
pub static PLUS: Icon = Icon {
    name: "lucide-plus",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14"/><path d="M12 5v14"/></g>"#,
};
pub static CHECK: Icon = Icon {
    name: "lucide-check",
    view: 24.0,
    body: r#"<path d="M20 6 9 17l-5-5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
pub static X: Icon = Icon {
    name: "lucide-x",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></g>"#,
};
pub static ARCHIVE: Icon = Icon {
    name: "lucide-archive",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="20" height="5" x="2" y="3" rx="1"/><path d="M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8"/><path d="M10 12h4"/></g>"#,
};
pub static SPARKLES: Icon = Icon {
    name: "lucide-sparkles",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9.937 15.5A2 2 0 0 0 8.5 14.063l-6.135-1.582a.5.5 0 0 1 0-.962L8.5 9.936A2 2 0 0 0 9.937 8.5l1.582-6.135a.5.5 0 0 1 .963 0L14.063 8.5A2 2 0 0 0 15.5 9.937l6.135 1.581a.5.5 0 0 1 0 .964L15.5 14.063a2 2 0 0 0-1.437 1.437l-1.582 6.135a.5.5 0 0 1-.963 0z"/><path d="M20 3v4"/><path d="M22 5h-4"/><path d="M4 17v2"/><path d="M5 18H3"/></g>"#,
};

/// A timer, as React `usePolling(fn, ms)` (copied from `mn-state` `kit::every`): `fire` runs every
/// `secs` while this element stays mounted, and not at the mount (the open fetch of the row
/// paths is in flight then). The page has no poll of its own (`POLL_MS` is 0), so each open row
/// draws one.
///
/// The clock is an opacity change of an empty 1 px element out of the layout flow: a hold of
/// `secs` (the motion delay), then a 0.02 s tween. The app draws no frames during the hold. The
/// completion of the tween is a handler event: `fire` acts, and the opacity target flips, which
/// starts the next hold. The first draw flips the target the first time.
pub fn every<S: ShellHost>(name: &'static str, secs: f32, s: &S, fire: impl Fn(&mut S) + 'static) -> El {
    let tick_key = format!("advanced.tick.{name}");
    let tick = s.shell().local(&tick_key).and_then(Value::as_u64).unwrap_or(0);
    let step = std::rc::Rc::new(move |s: &mut S, fetch: bool| {
        if fetch {
            fire(s);
        }
        let n = s.shell().local(&tick_key).and_then(Value::as_u64).unwrap_or(0) + 1;
        s.act(Action::Local(tick_key.clone(), json!(n)));
    });
    let on_end = step.clone();
    el().key(format!("advanced-timer-{name}-{secs}"))
        .size(1.0, 1.0)
        .absolute(0.0, 0.0)
        .opacity(if tick % 2 == 0 { 0.0 } else { 1.0 })
        .opacity_motion(Curve::tween(0.02, Easing::LINEAR).delay(secs - 0.02).completion(1))
        .on_drawn_layout_tx(move |s: &mut S, _r, tx: &mut Tx| {
            tx.animated();
            step(s, false)
        })
        .on_anim_complete(move |s: &mut S, _token, finished, tx: &mut Tx| {
            tx.animated();
            if finished {
                on_end(s, true);
            }
        })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tests::H;

    fn key(key: Key) -> KeyEvent {
        KeyEvent { key, mods: rune::Mods::default() }
    }

    fn labels() -> Vec<String> {
        ["start", "stop", "end"].map(str::to_owned).to_vec()
    }

    /// The overlay Escape clears only `settings::POPOVER`: the list is closed then, and one press
    /// opens it again.
    #[test]
    fn escape_of_the_overlay_closes_the_list() {
        let mut h = H::default();
        toggle_popover(&mut h, "a");
        assert!(popover_open(&h, "a"));
        h.act(Action::Local(POPOVER.into(), Value::Null));
        assert!(!popover_open(&h, "a"));
        toggle_popover(&mut h, "a");
        assert!(popover_open(&h, "a"));
        // Another select takes the one popover.
        toggle_popover(&mut h, "b");
        assert!(popover_open(&h, "b") && !popover_open(&h, "a"));
    }

    #[test]
    fn the_keyboard_chooses_an_option() {
        let mut h = H::default();
        let run = |h: &mut H, k: Key| {
            let mut picked = None;
            select_key(h, "a", &labels(), Some(0), &key(k), |_, i| picked = Some(i));
            picked
        };
        // Closed: Down chooses at once, a letter takes the next match, Up at the top does nothing.
        assert_eq!(run(&mut h, Key::Down), Some(1));
        assert_eq!(run(&mut h, Key::Text("e".into())), Some(2));
        assert_eq!(run(&mut h, Key::Up), None);
        // Open: Down moves the highlight, Enter chooses it and closes the list.
        assert_eq!(run(&mut h, Key::Enter), None);
        assert!(popover_open(&h, "a"));
        assert_eq!(run(&mut h, Key::Down), None);
        assert_eq!(run(&mut h, Key::Down), None);
        assert_eq!(highlight(&h), Some(2));
        assert_eq!(run(&mut h, Key::Enter), Some(2));
        assert!(!popover_open(&h, "a") && highlight(&h).is_none());
        assert_eq!(select_step(&[], false, 0, &key(Key::Text("x".into()))), Step::Ignore);
    }

    /// A second post to a path in flight goes out after the first reply, with its own fields.
    #[test]
    fn a_second_post_waits_for_the_first_reply() {
        let mut h = H::default();
        post(&mut h, "p", "/api/x", json!({"id": 1}), json!({"id": "a"}));
        post(&mut h, "p", "/api/x", json!({"id": 2}), json!({"id": "b"}));
        assert_eq!(h.posts, [("/api/x".to_owned(), json!({"id": 1}))]);
        assert_eq!(local(&h, "p").map(|p| p["id"].clone()), Some(json!("a")));
        let mut ends = 0;
        finish(&mut h, "p", "/api/x", |_| ends += 1);
        assert_eq!(h.posts.last(), Some(&("/api/x".to_owned(), json!({"id": 2}))));
        assert_eq!(local(&h, "p").map(|p| p["id"].clone()), Some(json!("b")));
        finish(&mut h, "p", "/api/x", |_| ends += 1);
        assert_eq!((ends, h.posts.len(), pending(&h, "p")), (2, 2, false));
        // A clear drops the waiting posts.
        post(&mut h, "p", "/api/x", json!({}), json!({}));
        post(&mut h, "p", "/api/x", json!({}), json!({}));
        clear_posts(&mut h, "p");
        finish(&mut h, "p", "/api/x", |_| {});
        assert_eq!(h.posts.len(), 3);
    }
}
