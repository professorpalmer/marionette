//! The binary panel: `h-full overflow-auto flex flex-col items-center justify-center px-8
//! py-10 text-center gap-3`. The name, the size with the MIME type and the extension, the
//! sentence, the SQLite tables of a database, and Close editor.

use marionette_ui::tokens::{colors, rem};
use rune::{Align, El, Tx, col, el, text};
use serde_json::Value;

use super::scroll;
use crate::{Doc, EditorHost, close_tab, fade, file_name, mono, ui};

/// The underline of an 11 px line on a 16.5 px line box sits this far above the box bottom.
const UNDERLINE_BOTTOM: f32 = 2.75;

/// `formatBytes(n)`.
pub fn format_bytes(n: Option<f64>) -> String {
    let Some(n) = n.filter(|n| n.is_finite()) else { return "unknown size".into() };
    if n < 1024.0 {
        return format!("{n} B");
    }
    if n < 1024.0 * 1024.0 {
        return format!("{:.1} KB", n / 1024.0);
    }
    format!("{:.1} MB", n / (1024.0 * 1024.0))
}

/// The panel of a file that is not text.
pub fn view<S: EditorHost>(doc: &Doc) -> El {
    let c = colors();
    let meta = doc.binary.clone().unwrap_or(Value::Null);
    let name = meta["name"].as_str().filter(|n| !n.is_empty()).map(str::to_owned).unwrap_or_else(|| file_name(&doc.path).to_owned());
    let mut line = format_bytes(meta["size"].as_f64());
    for k in ["mime", "ext"] {
        if let Some(v) = meta[k].as_str().filter(|v| !v.is_empty()) {
            line.push_str(" · ");
            line.push_str(v);
        }
    }
    // `max-w-md`: 28 rem.
    let max_md = rem(28.0);
    let mut inner = col()
        .key("editor-binary")
        .w_full()
        .items_center()
        .gap(rem(0.75))
        .px(rem(2.0))
        .py(rem(2.5))
        .child(text(name).key("name").font(ui(13.0, 500.0)).color(c.txt).wrap().align(Align::Center))
        .child(text(line).key("meta").font(mono(12.0, 400.0)).color(c.muted).wrap().align(Align::Center))
        .child(
            text("This file exists in the workspace, but a binary preview is not available in the editor.")
                .key("note")
                .font(ui(12.0, 400.0).lh(12.0 * 1.625))
                .color(c.muted)
                .wrap()
                .align(Align::Center)
                .max_w(max_md),
        );
    if let Some(tables) = meta["sqlite_tables"].as_array() {
        let names: Vec<&str> = tables.iter().filter_map(Value::as_str).collect();
        if names.is_empty() {
            inner = inner.child(text("SQLite database (no tables listed).").key("no-tables").font(ui(11.0, 400.0)).color(c.muted).single_line());
        } else {
            inner = inner.child(tables_box::<S>(&doc.path, &names, max_md));
        }
    }
    let path = doc.path.clone();
    inner = inner.child(
        el().key("close")
            .role("button")
            .label("Close editor")
            .mt(rem(0.5))
            .hover_group_pointer()
            .on_press(move |s: &mut S, tx: &mut Tx| {
                tx.instant();
                close_tab(s, &path);
            })
            .child(text("Close editor").key("label").font(ui(11.0, 400.0)).color(c.muted).group_color(c.txt).hover_motion(fade(), fade()).single_line())
            .child(el().key("underline").pin(Some(0.0), None, Some(0.0), Some(UNDERLINE_BOTTOM)).h(1.0).fill(c.muted).group_fill(c.txt)),
    );
    // `justify-center`: the panel fits at each window size, so it does not scroll.
    col().key("editor-binary-fit").w_full().h_full().justify_center().clip_x().clip_y().child(inner)
}

/// `mt-2 w-full max-w-md text-left rounded border border-edge bg-panel2 px-3 py-2`: the
/// header `text-ui-10 uppercase tracking-wider text-muted mb-1.5`, then the list
/// `text-ui-12 font-mono text-txt space-y-0.5 max-h-40 overflow-auto`.
fn tables_box<S: EditorHost>(path: &str, names: &[&str], max_w: f32) -> El {
    let c = colors();
    let row_h = 12.0 * 1.5;
    let gap = rem(0.125);
    let full = names.len() as f32 * row_h + (names.len().saturating_sub(1)) as f32 * gap;
    let h = full.min(rem(10.0));
    let mut list = col().key("list").w_full().gap(gap);
    for (i, n) in names.iter().enumerate() {
        list = list.child(text(n.to_string()).key(format!("t{i}")).font(mono(12.0, 400.0)).color(c.txt).single_line());
    }
    col()
        .key("tables")
        .w_full()
        .max_w(max_w)
        .mt(rem(0.5))
        .px(rem(0.75) + 1.0)
        .py(rem(0.5) + 1.0)
        .radius(crate::radius())
        .border(1.0, c.edge)
        .fill(c.panel2)
        .child(text("SQLITE TABLES").key("title").font(ui(10.0, 400.0).tracking(10.0 * 0.05)).color(c.muted).single_line().mb(rem(0.375)))
        .child(scroll::scroller::<S>(&format!("editor-tables:{path}"), list, Some(h)))
}

#[cfg(test)]
mod tests {
    use super::format_bytes;

    #[test]
    fn bytes_read_as_react_formats_them() {
        assert_eq!(format_bytes(None), "unknown size");
        assert_eq!(format_bytes(Some(387.0)), "387 B");
        assert_eq!(format_bytes(Some(8192.0)), "8.0 KB");
        assert_eq!(format_bytes(Some(1258291.0)), "1.2 MB");
        assert_eq!(format_bytes(Some(3565158.0)), "3.4 MB");
    }
}
