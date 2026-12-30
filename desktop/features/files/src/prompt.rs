//! The name prompt: `Modal` on `bg-black/45`, centered, `w-[min(360px,92vw)] rounded-lg border
//! border-edge bg-panel shadow-xl p-3 flex flex-col gap-2`. The title, the name field, and the
//! Cancel and OK buttons. Enter or OK submits, Escape, Cancel or a press outside closes it.

use crate::menu::Target;
use crate::tree::{join_rel, parent_dir};
use crate::{MKDIR, NAME, NAME_FOCUS, PANEL, PROMPT, RENAME, WRITE, fade, post_op, radius, ui};
use marionette_ui::tokens::{self, colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::{Color, El, Shadow, TextEdit, Tx, col, el, row, text};
use serde_json::{Map, Value, json};

/// `w-[min(360px,92vw)]`.
const MAX_W: f32 = 360.0;

/// `openNewFilePrompt`, `openNewFolderPrompt` and `openRenamePrompt`.
pub fn open<S: ShellHost>(s: &mut S, mode: &str, node: Option<&Target>) {
    // `targetDirForCreate`: a folder, the folder of a file, or the root.
    let create_dir = node.map_or(String::new(), |n| if n.dir { n.path.clone() } else { parent_dir(&n.path) });
    let (title, initial, dir) = match mode {
        "new-file" => ("New file", String::new(), create_dir),
        "new-folder" => ("New folder", String::new(), create_dir),
        _ => {
            let Some(n) = node else { return };
            ("Rename", n.name.clone(), parent_dir(&n.path))
        }
    };
    let node = node.map_or(Value::Null, |n| json!({ "path": n.path, "name": n.name, "dir": n.dir }));
    *s.field_mut(NAME) = TextEdit::new(&initial);
    s.act(Action::Local(PROMPT.into(), json!({ "mode": mode, "title": title, "dir": dir, "node": node })));
}

fn close<S: ShellHost>(s: &mut S) {
    s.act(Action::Local(PROMPT.into(), Value::Null));
    s.act(Action::Local(NAME_FOCUS.into(), Value::Null));
}

/// `validateBaseName`.
fn invalid(name: &str) -> Option<&'static str> {
    let t = name.trim();
    if t.is_empty() {
        return Some("Name is required");
    }
    if t.contains('/') || t.contains('\\') || t == "." || t == ".." {
        return Some("Invalid name");
    }
    None
}

/// `submitNamePrompt`.
fn submit<S: ShellHost>(s: &mut S) {
    let Some(p) = s.shell().local(PROMPT).filter(|p| p.is_object()).cloned() else { return };
    let value = s.field(NAME).map(|f| f.text.to_string()).unwrap_or_default();
    if let Some(msg) = invalid(&value) {
        s.act(Action::Notice(msg.into()));
        return;
    }
    let name = value.trim().to_owned();
    close(s);
    let dir = p.get("dir").and_then(Value::as_str).unwrap_or("");
    let mut op = Map::new();
    match p.get("mode").and_then(Value::as_str).unwrap_or("") {
        "new-file" => {
            let rel = join_rel(dir, &name);
            op.insert("kind".into(), json!("new-file"));
            op.insert("rel".into(), json!(rel));
            post_op(s, WRITE, json!({ "path": rel, "content": "", "create": true }), op);
        }
        "new-folder" => {
            let rel = join_rel(dir, &name);
            op.insert("kind".into(), json!("new-folder"));
            post_op(s, MKDIR, json!({ "path": rel }), op);
        }
        _ => {
            let Some(n) = p.get("node").and_then(Target::from) else { return };
            if name == n.name {
                return;
            }
            op.insert("kind".into(), json!("rename"));
            op.insert("from".into(), json!(n.path));
            op.insert("rel".into(), json!(join_rel(&parent_dir(&n.path), &name)));
            op.insert("dir".into(), json!(n.dir));
            post_op(s, RENAME, json!({ "path": n.path, "new_name": name }), op);
        }
    }
}

/// The backdrop with the dialog in its middle.
pub fn view<S: ShellHost>(s: &S, p: &Value) -> El {
    let c = colors();
    let title = p.get("title").and_then(Value::as_str).unwrap_or("").to_owned();
    let folder = p.get("mode").and_then(Value::as_str) == Some("new-folder");
    let focused = s.shell().local(NAME_FOCUS).and_then(Value::as_bool).unwrap_or(false);
    let edit = s.field(NAME).cloned().unwrap_or_default();
    let input = rune::text_input(&edit, ui(12.0, 400.0).lh(18.0))
        .key("files-prompt-input")
        .label(title.clone())
        .single_line()
        .color(c.txt)
        // Tailwind preflight: `::placeholder { color: theme(colors.gray.400) }`.
        .placeholder(if folder { "folder-name" } else { "name" }, tokens::hex("#9ca3af"))
        .caret(c.txt, selection())
        .on_edit(|s: &mut S| s.field_mut(NAME))
        .on_submit(|s: &mut S, _tx: &mut Tx| submit(s))
        .autofocus()
        .select_all_on_focus(true)
        .w_full()
        .px(rem(0.5))
        .py(rem(0.375))
        .radius(radius())
        .fill(c.bg)
        .border(1.0, if focused { c.accent } else { c.edge })
        .border_layout()
        .no_focus_ring()
        .on_focus_change(|s: &mut S, on: bool, _tx: &mut Tx| s.act(Action::Local(NAME_FOCUS.into(), json!(on))));
    let cancel = button::<S>("files-prompt-cancel", "Cancel", c.muted, 400.0, Color::TRANSPARENT, c.panel2, |s: &mut S| close(s));
    let ok = button::<S>("files-prompt-ok", "OK", c.accent, 500.0, c.accent.alpha(0.2), c.accent.alpha(0.3), |s: &mut S| submit(s));
    let (vw, _) = tokens::viewport();
    let dialog = col()
        .key("files-prompt")
        .role("dialog")
        .label(title.clone())
        .modal(true, |s: &mut S| close(s))
        .items_stretch()
        .w(MAX_W.min(vw * 0.92))
        .padding(rem(0.75) + 1.0)
        .gap(rem(0.5))
        .radius(tokens::RADIUS_LG)
        .fill(c.panel)
        .border(1.0, c.edge)
        // Tailwind `shadow-xl`: `0 20px 25px -5px`, `0 8px 10px -6px` at 10% black.
        .box_shadow(Shadow { y: 20.0, blur: 25.0, spread: -5.0, color: Color::BLACK.alpha(0.1), ..Shadow::default() })
        .box_shadow(Shadow { y: 8.0, blur: 10.0, spread: -6.0, color: Color::BLACK.alpha(0.1), ..Shadow::default() })
        .child(text(title).key("files-prompt-title").font(ui(12.0, 500.0)).color(c.txt).single_line())
        .child(input)
        .child(row().key("files-prompt-buttons").justify_end().gap(rem(0.5)).pt(rem(0.25)).child(cancel).child(ok));
    el().key("files-prompt-backdrop")
        .anchored_backdrop(PANEL)
        .w_full()
        .h_full()
        .fill(Color::BLACK.alpha(0.45))
        .center()
        .child(dialog)
}

/// The selection color of a focused field in Chromium on macOS (dark).
fn selection() -> Color {
    tokens::hex("#3e5c8b")
}

/// `px-2.5 py-1 rounded text-ui-11`.
fn button<S: ShellHost>(key: &'static str, label: &'static str, color: Color, weight: f32, fill: Color, hover: Color, f: impl Fn(&mut S) + 'static) -> El {
    el().key(key)
        .role("button")
        .label(label)
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .px(rem(0.625))
        .py(rem(0.25))
        .radius(radius())
        .fill(fill)
        .hover_fill(hover)
        .on_press(move |s: &mut S, _tx: &mut Tx| f(s))
        .child(text(label).key("label").font(ui(11.0, weight)).color(color).single_line())
        .hover_motion(fade(), fade())
}
