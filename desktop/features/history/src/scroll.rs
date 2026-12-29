//! `overflow-y-auto` with the React scroll bar (`index.css` `::-webkit-scrollbar`): a 7 px gutter
//! while the content overflows, and a `#2c3036` thumb with radius 4 in it. The pattern is the one
//! of the Economics panel. Each scroll box has its own bar, keyed by the box.

use marionette_ui::ShellHost;
use marionette_ui::scroll::{Place, draggable};
use marionette_ui::tokens::colors;
use rune::{El, Live, ScrollPos, ScrollSpec, col, el, row};
use std::cell::RefCell;
use std::collections::HashMap;

pub const BAR_W: f32 = 7.0;
const BAR_RADIUS: f32 = 4.0;
/// The shortest thumb that Chromium draws.
const BAR_MIN: f32 = 18.0;

/// The bar of one scroll box. The scroll offset moves it without a new view.
#[derive(Clone)]
struct Bar {
    gutter: Live<f32>,
    top: Live<[f32; 2]>,
    height: Live<f32>,
    at: Place,
}

thread_local! {
    static BARS: RefCell<HashMap<String, Bar>> = RefCell::new(HashMap::new());
}

fn bar(key: &str) -> Bar {
    BARS.with(|b| {
        b.borrow_mut()
            .entry(key.to_owned())
            .or_insert_with(|| Bar { gutter: Live::new(0.0), top: Live::new([0.0, 0.0]), height: Live::new(0.0), at: Place::default() })
            .clone()
    })
}

/// A vertical scroll box around `body`. With `cap`, the box is as tall as its content up to
/// `cap` (CSS `max-height`); without it, the box fills the height that its parent gives it.
pub fn scroller<S: ShellHost>(key: &str, body: El, cap: Option<f32>) -> El {
    let Bar { gutter, top, height, at: place } = bar(key);
    let (g, t, h, pos) = (gutter.clone(), top.clone(), height.clone(), place.clone());
    let view_key = format!("{key}-view");
    let mut view = col()
        .key(view_key.clone())
        .w(0.0)
        .grow(1.0)
        .min_w(0.0)
        .scroll(ScrollSpec::default())
        .on_scroll_offset(move |at: ScrollPos| {
            let (offset, max, port) = (at.offset[1], at.max[1], at.viewport[1]);
            if max <= 0.5 || port <= 0.0 {
                g.set(0.0);
                h.set(0.0);
                pos.set([0.0; 3]);
                return;
            }
            let thumb = (port * port / (port + max)).max(BAR_MIN).min(port);
            pos.set([offset, max, port - thumb]);
            g.set(BAR_W);
            h.set(thumb);
            t.set([0.0, (offset / max).clamp(0.0, 1.0) * (port - thumb)]);
        })
        .child(body);
    view = match cap {
        Some(c) => view.max_h(c),
        None => view.h_full(),
    };
    let thumb = el()
        .key(format!("{key}-thumb"))
        .pin(Some(0.0), Some(0.0), Some(0.0), None)
        .radius(BAR_RADIUS)
        .fill(colors().edge)
        .live_height(&height)
        .live_offset(&top);
    let thumb = draggable::<S>(thumb, place, false, move |tx, y| tx.scroll_to_y(view_key.clone(), y));
    let rail = el().key(format!("{key}-bar")).h_full().shrink_by(0.0).clip_y().live_width(&gutter).child(thumb);
    let mut out = row().key(format!("{key}-row")).w_full().min_h(0.0).child(view).child(rail);
    out = match cap {
        Some(c) => out.max_h(c),
        None => out.grow(1.0),
    };
    out
}
