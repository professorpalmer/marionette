//! Agent memory, open under its row (React `components/MemoryPane.tsx`, `embedded`).

use crate::kit::{self, BRAIN, Field, PLUS, TRASH, backend_error, clear, field, field_text, local, post, select, set, set_field, settle, slot};
use marionette_ui::settings::{caps, font};
use marionette_ui::tokens::{colors, hex, rem};
use marionette_ui::ShellHost;
use rune::{Color, El, Tx, col, el, icon, row, text};
use serde_json::{Value, json};

const MEMORY: &str = "/api/memory";
const GRAPH: &str = "/api/memory/graph";

/// The `GET` paths of the open pane.
pub const WANTS: &[&str] = &[MEMORY, GRAPH];

const CATEGORIES: &[&str] = &["general", "preference", "environment", "fact", "convention"];
const TEXT: &str = "advanced.memory_text";
const CATEGORY: &str = "advanced.memory_category";
const MSG: &str = "advanced.memory_msg";
/// The base of the pending key of each post path (`kit::slot`).
const POST: &str = "advanced.memory_post";
/// React `busy`: `"add"`, the id of a delete, or no value. The newest action sets it, and the
/// end of any action clears it (React `finally { setBusy("") }`).
const BUSY: &str = "advanced.memory_busy";
const ADD: &str = "/api/memory/add";
const REMOVE: &str = "/api/memory/remove";

pub fn reset<S: ShellHost>(s: &mut S) {
    for k in [CATEGORY.to_owned(), MSG.to_owned(), BUSY.to_owned(), slot(POST, ADD), slot(POST, REMOVE)] {
        clear(s, &k);
    }
    set_field(s, TEXT, "");
}

/// `getCategoryColor`: fill, text, border.
fn category_colors(cat: &str) -> (Color, Color, Color) {
    let c = colors();
    match cat {
        "preference" => (c.accent.alpha(0.1), c.accent, c.accent.alpha(0.2)),
        "environment" => (c.good.alpha(0.15), c.good, c.good.alpha(0.25)),
        "fact" => (c.warn.alpha(0.15), c.warn, c.warn.alpha(0.25)),
        // Tailwind `indigo-500/15`, `indigo-400`, `indigo-500/25`.
        "convention" => (hex("#6366f1").alpha(0.15), hex("#818cf8"), hex("#6366f1").alpha(0.25)),
        _ => (c.panel2, c.muted, c.edge.alpha(0.5)),
    }
}

/// React `busy`.
fn busy<S: ShellHost>(s: &S) -> &str {
    local(s, BUSY).and_then(Value::as_str).unwrap_or("")
}

/// React `handleAdd`: refused while an add runs (`busy === "add"`), not while a delete runs.
fn add<S: ShellHost>(s: &mut S) {
    let t = field_text(s, TEXT).trim().to_owned();
    // The client keeps one reply for each path, so a second add waits for the first.
    if t.is_empty() || busy(s) == "add" || kit::pending(s, &slot(POST, ADD)) {
        return;
    }
    let cat = local(s, CATEGORY).and_then(Value::as_str).unwrap_or("general").to_owned();
    set(s, BUSY, json!("add"));
    clear(s, MSG);
    post(s, &slot(POST, ADD), ADD, json!({"text": t, "category": cat}), json!({"op": "add"}));
}

/// React `handleDelete`: refused while any action runs (`if (busy) return`).
fn remove<S: ShellHost>(s: &mut S, id: &str) {
    if !busy(s).is_empty() || kit::pending(s, &slot(POST, REMOVE)) {
        return;
    }
    set(s, BUSY, json!(id));
    clear(s, MSG);
    post(s, &slot(POST, REMOVE), REMOVE, json!({"id": id}), json!({"op": "remove"}));
}

pub fn settles<S: ShellHost>(s: &S) -> Vec<El> {
    let mut out = Vec::new();
    out.extend(settle(s, &slot(POST, ADD), ADD, |s: &mut S, _p, r| {
        match r {
            Ok(_) => set_field(s, TEXT, ""),
            Err(e) => set(s, MSG, json!(nonempty(backend_error(&e), "Failed to add memory"))),
        }
        set(s, BUSY, Value::Null);
    }));
    out.extend(settle(s, &slot(POST, REMOVE), REMOVE, |s: &mut S, _p, r| {
        if let Err(e) = r {
            set(s, MSG, json!(nonempty(backend_error(&e), "Failed to delete memory")));
        }
        set(s, BUSY, Value::Null);
    }));
    out
}

fn nonempty(t: String, fallback: &str) -> String {
    if t.trim().is_empty() { fallback.to_owned() } else { t }
}

/// The pane.
pub fn view<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let data = s.shell().get(MEMORY).cloned().unwrap_or(Value::Null);
    let entries = data["memory"].as_array().cloned().unwrap_or_default();
    let total = data["total_chars"].as_i64().unwrap_or(0);
    let limit = data["limit"].as_i64().unwrap_or(4000);
    let (nodes, edges) = match s.shell().get(GRAPH) {
        Some(g) => (g["nodes"].as_array().map_or(0, Vec::len), g["edges"].as_array().map_or(0, Vec::len)),
        None => (entries.len(), 0),
    };
    let percent = if limit > 0 { (total as f32 / limit as f32 * 100.0).min(100.0) } else { 0.0 };
    let over = percent >= 90.0;
    let load_msg = s.shell().get_error(MEMORY).map(|e| nonempty(backend_error(e), "Failed to load memory"));
    let msg = local(s, MSG).and_then(Value::as_str).map(str::to_owned).or(load_msg);

    let head = row()
        .key("memory-head")
        .w_full()
        .items_center()
        .justify_between()
        .px(rem(0.25))
        .child(
            row().key("memory-title").items_center().gap(rem(0.375))
                .child(icon(&BRAIN, 11.0).key("memory-title-icon").color(c.faint))
                .child(text("DURABLE MEMORY").key("memory-title-text").font(caps(10.0, 600.0, 0.05)).color(c.faint).single_line()),
        )
        .child(text(format!("{total} / {limit} chars · {nodes} nodes / {edges} edges")).key("memory-count").font(font(10.0, 400.0)).color(c.muted).single_line());
    // `h-1 rounded-full border border-edge/10 bg-panel/30`, the fill inside the border.
    let bar_h = rem(0.25);
    let inner_w = percent / 100.0;
    let bar = el()
        .key("memory-bar")
        .w_full()
        .h(bar_h)
        .radius(bar_h / 2.0)
        .fill(c.panel.alpha(0.3))
        .border(1.0, c.edge.alpha(0.1))
        .border_layout()
        .clip_rounded(bar_h / 2.0)
        .child(el().key("memory-bar-fill").h_full().w_frac(inner_w).fill(if over { c.warn } else { c.accent }));

    let busy = busy(s) == "add";
    let mut input = Field::new(TEXT, "Add a durable fact or preference...", "Add a durable fact or preference...");
    input.mono = false;
    input.placeholder_color = c.faint;
    input.py = rem(0.25);
    input.line = Some(kit::pane_line(11.0));
    input.fill = c.panel2;
    input.disabled = busy;
    let input = field(s, input, Some(add::<S>)).grow(1.0);
    let cat = local(s, CATEGORY).and_then(Value::as_str).unwrap_or("general").to_owned();
    let options: Vec<String> = CATEGORIES.iter().map(|c| (*c).to_owned()).collect();
    let sel = select::<S>(s, "advanced.memory_cat", "Category", &cat, &options, false, 11.0, rem(0.375), rem(0.25), Some(kit::pane_line(11.0)), c.panel2, |s, v| set(s, CATEGORY, json!(v)));
    let empty = field_text(s, TEXT).trim().is_empty();
    let add_disabled = empty || busy;
    let mut add_button = row()
        .key("memory-add")
        .role("button")
        .label("Add")
        .items_center()
        .gap(rem(0.25))
        .px(rem(0.625))
        .py(rem(0.25))
        .radius(rem(0.25))
        .fill(c.accent.alpha(0.15))
        .border(1.0, c.accent.alpha(0.3))
        .border_layout()
        .child(icon(&PLUS, 11.0).key("memory-add-icon").color(c.accent))
        .child(text("Add").key("memory-add-text").font(font(11.0, 600.0)).color(c.accent).single_line());
    if add_disabled {
        add_button = add_button.opacity(0.4);
    } else {
        add_button = add_button.cursor(rune::Cursor::Pointer).hover(c.accent.alpha(0.25)).on_press(|s: &mut S, _tx: &mut Tx| add(s));
    }
    let form = col()
        .key("memory-form")
        .w_full()
        .gap(rem(0.375))
        .padding(rem(0.5))
        .radius(rem(0.25))
        .fill(c.panel2.alpha(0.2))
        .border(1.0, c.edge.alpha(0.3))
        .border_layout()
        .child(text("ADD MEMORY ENTRY").key("memory-form-title").font(caps(10.0, 600.0, 0.05)).color(c.faint).single_line())
        .child(row().key("memory-form-line").w_full().items_center().gap(rem(0.375)).child(input).child(sel).child(add_button));

    let list: El = if entries.is_empty() {
        text("No durable memories yet. The agent will save preferences and facts here as it learns them, or add one above.")
            .key("memory-empty")
            .font(font(10.0, 400.0).italic())
            .color(c.faint)
            .wrap()
            .px(rem(0.25))
            .py(rem(0.5))
    } else {
        col().key("memory-list").w_full().gap(rem(0.375)).children(entries.iter().map(|m| entry::<S>(s, m)))
    };
    // `space-y-2`: its selector beats the `mb-*` classes of the later children, so each gap is
    // 0.5 rem (the head's `mb-0.5` collapses into it).
    let mut out = col().key("memory-pane").w_full().gap(rem(0.5)).child(head).child(bar);
    if let Some(m) = msg {
        out = out.child(text(m).key("memory-msg").font(font(10.0, 400.0)).color(c.muted).wrap().px(rem(0.25)));
    }
    out.child(form).child(list)
}

fn entry<S: ShellHost>(s: &S, m: &Value) -> El {
    let c = colors();
    let id = m["id"].as_str().unwrap_or("").to_owned();
    let key = format!("memory-entry-{id}");
    let cat = m["category"].as_str().unwrap_or("general").to_owned();
    let (fill, fg, border) = category_colors(&cat);
    let busy = !busy(s).is_empty();
    let rid = id.clone();
    let mut del = el()
        .key(format!("{key}-delete"))
        .role("button")
        .label("Delete memory")
        .padding(rem(0.125))
        .child(icon(&TRASH, 11.0).key(format!("{key}-delete-icon")).color(c.muted).group_color(c.risk));
    if busy {
        del = del.opacity(0.4);
    } else {
        del = del.cursor(rune::Cursor::Pointer).hover_group_pointer().on_press(move |s: &mut S, _tx: &mut Tx| remove(s, &rid));
    }
    let top = row()
        .key(format!("{key}-top"))
        .w_full()
        .items_start()
        .justify_between()
        .gap(rem(0.5))
        .child(text(m["text"].as_str().unwrap_or("").to_owned()).key(format!("{key}-text")).font(font(11.0, 400.0).lh(11.0 * 1.625)).color(c.txt).wrap().grow(1.0).min_w(0.0))
        .child(del);
    let chip = text(cat.to_uppercase())
        .key(format!("{key}-category"))
        .font(caps(9.0, 500.0, 0.05))
        .color(fg)
        .single_line()
        .px(rem(0.25))
        .radius(rem(0.25))
        .fill(fill)
        .border(1.0, border)
        .border_layout();
    let via = text(format!("VIA {}", m["source"].as_str().unwrap_or("").to_uppercase())).key(format!("{key}-source")).font(caps(9.0, 400.0, 0.05)).color(c.faint).single_line();
    col()
        .key(key.clone())
        .w_full()
        .gap(rem(0.375))
        .padding(rem(0.5))
        .radius(8.0)
        .fill(c.panel2.alpha(0.4))
        .border(1.0, c.edge)
        .border_layout()
        .child(top)
        .child(row().key(format!("{key}-meta")).items_center().gap(rem(0.375)).child(chip).child(via))
}
