//! The diff box of a hunk: React `<pre className="p-2 overflow-x-auto max-h-[200px]">`.
//!
//! Chromium draws the scroll bars of `index.css` (`::-webkit-scrollbar`) on it: a 7 px gutter
//! on each axis that overflows, a `#2c3036` thumb with radius 4, and the default white corner
//! where the two gutters meet. Each gutter takes room from the box. Rune draws its own bars
//! only while a viewport scrolls, so this module draws the React bars from the scroll offset.
//!
//! A line is a block as wide as the box less its padding, so its tint stops at the right
//! padding. Its text runs past that, and hidden spacers give the scroll width.

use marionette_ui::ShellHost;
use marionette_ui::scroll::{Place, draggable};
use marionette_ui::tokens::colors;
use rune::{Color, El, Live, ScrollPos, col, el, row, text};
use std::cell::RefCell;
use std::collections::HashMap;

/// `::-webkit-scrollbar { width: 7px; height: 7px }`, `border-radius: 4px`.
const BAR: f32 = 7.0;
const BAR_RADIUS: f32 = 4.0;
/// The shortest thumb that Chromium draws.
const BAR_MIN: f32 = 18.0;

/// The live values of one box. The scroll offset moves them without a new view.
#[derive(Clone)]
struct Bars {
    /// The gutter widths: right (vertical bar) and bottom (horizontal bar).
    right: Live<f32>,
    bottom: Live<f32>,
    v_len: Live<f32>,
    v_at: Live<[f32; 2]>,
    h_len: Live<f32>,
    h_at: Live<[f32; 2]>,
    /// The width of a line block: the box less its gutter and its side padding.
    line_w: Live<f32>,
    v_place: Place,
    h_place: Place,
}

thread_local! {
    static BARS: RefCell<HashMap<String, Bars>> = RefCell::new(HashMap::new());
}

fn bars(key: &str) -> Bars {
    BARS.with(|b| {
        b.borrow_mut()
            .entry(key.to_owned())
            .or_insert_with(|| Bars {
                right: Live::new(0.0),
                bottom: Live::new(0.0),
                v_len: Live::new(0.0),
                v_at: Live::new([0.0, 0.0]),
                h_len: Live::new(0.0),
                h_at: Live::new([0.0, 0.0]),
                line_w: Live::new(0.0),
                v_place: Place::default(),
                h_place: Place::default(),
            })
            .clone()
    })
}

/// One thumb: its length and its offset on an axis, or none when the axis does not overflow.
fn thumb(offset: f32, max: f32, port: f32) -> Option<(f32, f32)> {
    if max <= 0.5 || port <= 0.0 {
        return None;
    }
    let len = (port * port / (port + max)).max(BAR_MIN).min(port);
    Some((len, (offset / max).clamp(0.0, 1.0) * (port - len)))
}

/// The diff box `key`: `lines` (each built by `line` at the width it gets) inside `pad` of
/// padding, at most `max_h` tall. The widest of the hidden `spacers` gives the scroll width.
pub fn diff_box<S: ShellHost>(key: &str, pad: f32, max_h: f32, fill: Color, spacers: Vec<El>, lines: Vec<Box<dyn Fn(&Live<f32>) -> El>>) -> El {
    let b = bars(key);
    let watch = b.clone();
    let content = col()
        .key("lines")
        // Chromium leaves the right padding out of the scroll width of a block whose lines
        // overflow, so the content has none.
        .pl(pad)
        .pt(pad)
        .pb(pad)
        .children(lines.iter().map(|l| l(&b.line_w)))
        .children(spacers.into_iter().map(|e| e.h(0.0).opacity(0.0).a11y_hidden()));
    // A drag names the view, so its key is one of its own.
    let view_key = format!("{key}-view");
    let view = col()
        .key(view_key.clone())
        .w(0.0)
        .grow(1.0)
        .min_w(0.0)
        .min_h(0.0)
        .scroll_xy()
        .on_scroll_offset(move |at: ScrollPos| {
            let (v, h) = (thumb(at.offset[1], at.max[1], at.viewport[1]), thumb(at.offset[0], at.max[0], at.viewport[0]));
            watch.right.set(if v.is_some() { BAR } else { 0.0 });
            watch.bottom.set(if h.is_some() { BAR } else { 0.0 });
            let (vl, vt) = v.unwrap_or_default();
            let (hl, ht) = h.unwrap_or_default();
            watch.v_place.set([at.offset[1], at.max[1], if v.is_some() { at.viewport[1] - vl } else { 0.0 }]);
            watch.h_place.set([at.offset[0], at.max[0], if h.is_some() { at.viewport[0] - hl } else { 0.0 }]);
            watch.v_len.set(vl);
            watch.v_at.set([0.0, vt]);
            watch.h_len.set(hl);
            watch.h_at.set([ht, 0.0]);
            watch.line_w.set((at.viewport[0] - 2.0 * pad).max(0.0));
        })
        .child(content);
    let v_thumb = el().key("v-thumb").pin(Some(0.0), Some(0.0), Some(0.0), None).radius(BAR_RADIUS).fill(colors().edge).live_height(&b.v_len).live_offset(&b.v_at);
    let (k, other) = (view_key.clone(), b.h_place.clone());
    let v_thumb = draggable::<S>(v_thumb, b.v_place.clone(), false, move |tx, y| tx.scroll_to_instant(k.clone(), other.get()[0], y));
    let v_bar = el().key("v-bar").h_full().shrink_by(0.0).clip_y().live_width(&b.right).child(v_thumb);
    let h_thumb = el().key("h-thumb").pin(Some(0.0), Some(0.0), None, Some(0.0)).radius(BAR_RADIUS).fill(colors().edge).live_width(&b.h_len).live_offset(&b.h_at);
    let other = b.v_place.clone();
    let h_thumb = draggable::<S>(h_thumb, b.h_place.clone(), true, move |tx, x| tx.scroll_to_instant(view_key.clone(), x, other.get()[0]));
    let h_bar = el().key("h-bar").w(0.0).grow(1.0).h_full().clip_x().child(h_thumb);
    // `::-webkit-scrollbar-corner` has no rule, so Chromium paints it white. It shows only when
    // both gutters do: its width is the right gutter, its height the bottom one.
    let corner = el().key("corner").h_full().shrink_by(0.0).fill(Color::WHITE).live_width(&b.right);
    col()
        .key(key.to_owned())
        .w_full()
        .max_h(max_h)
        .fill(fill)
        .child(row().key("body").w_full().grow(1.0).shrink().min_h(0.0).child(view).child(v_bar))
        .child(row().key("bottom").w_full().shrink_by(0.0).live_height(&b.bottom).child(h_bar).child(corner))
}

/// A block of width `w` that lets its text run past its right edge.
pub fn line_block(w: &Live<f32>) -> El {
    el().live_width(w).shrink_by(0.0)
}

/// A line without its line end.
pub fn without_end(s: &str) -> &str {
    let s = s.strip_suffix('\n').unwrap_or(s);
    s.strip_suffix('\r').unwrap_or(s)
}

/// The text of a line, as wide as it is, without its line end (Rune draws an empty line for it).
pub fn line_text(s: &str) -> El {
    let s = without_end(s);
    text(if s.is_empty() { " ".to_owned() } else { s.to_owned() }).nowrap().shrink_by(0.0)
}
