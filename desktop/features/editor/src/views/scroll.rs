//! `overflow-auto` with the React scroll bar (`index.css` `::-webkit-scrollbar`): a 7 px gutter
//! while the content overflows, and a `#2c3036` thumb with radius 4 in it. The pattern is the
//! one of the History panel, with one bar for each scroll key.

use std::cell::RefCell;
use std::collections::HashMap;

use marionette_ui::tokens::colors;
use rune::{El, Live, ScrollPos, ScrollSpec, col, el, row};

const BAR_W: f32 = 7.0;
const BAR_RADIUS: f32 = 4.0;
/// The shortest thumb that Chromium draws.
const BAR_MIN: f32 = 18.0;

/// The bar of one scroll box. The scroll offset moves it without a new view.
#[derive(Clone)]
struct Bar {
    gutter: Live<f32>,
    top: Live<[f32; 2]>,
    height: Live<f32>,
}

thread_local! {
    static BARS: RefCell<HashMap<String, Bar>> = RefCell::new(HashMap::new());
}

fn bar(key: &str) -> Bar {
    BARS.with(|b| {
        b.borrow_mut()
            .entry(key.to_owned())
            .or_insert_with(|| Bar { gutter: Live::new(0.0), top: Live::new([0.0, 0.0]), height: Live::new(0.0) })
            .clone()
    })
}

/// A vertical scroll box around `body`, `h` high (or the height its parent gives it when
/// `h` is none).
pub fn scroller(key: &str, body: El, h: Option<f32>) -> El {
    let Bar { gutter, top, height } = bar(key);
    let (g, t, hh) = (gutter.clone(), top.clone(), height.clone());
    let view = col()
        .key(format!("{key}-view"))
        .w(0.0)
        .grow(1.0)
        .min_w(0.0)
        .h_full()
        .scroll(ScrollSpec::default())
        .on_scroll_offset(move |at: ScrollPos| {
            let (offset, max, port) = (at.offset[1], at.max[1], at.viewport[1]);
            if max <= 0.5 || port <= 0.0 {
                g.set(0.0);
                hh.set(0.0);
                return;
            }
            let thumb = (port * port / (port + max)).max(BAR_MIN).min(port);
            g.set(BAR_W);
            hh.set(thumb);
            t.set([0.0, (offset / max).clamp(0.0, 1.0) * (port - thumb)]);
        })
        .child(body);
    let thumb = el()
        .key(format!("{key}-thumb"))
        .pin(Some(0.0), Some(0.0), Some(0.0), None)
        .radius(BAR_RADIUS)
        .fill(colors().edge)
        .live_height(&height)
        .live_offset(&top);
    let rail = el().key(format!("{key}-bar")).h_full().shrink_by(0.0).clip_y().live_width(&gutter).child(thumb);
    let out = row().key(format!("{key}-row")).w_full().min_h(0.0).child(view).child(rail);
    match h {
        Some(h) => out.h(h).shrink_by(0.0),
        None => out.h_full().grow(1.0),
    }
}

/// A horizontal scroll box around `body`, as high as its content. A 7 px bar goes under the
/// content while the content is wider than the box.
pub fn hscroller(key: &str, body: El) -> El {
    let Bar { gutter, top, height: width } = bar(key);
    let (g, t, ww) = (gutter.clone(), top.clone(), width.clone());
    let view = row()
        .key(format!("{key}-view"))
        .w_full()
        .min_w(0.0)
        .scroll_x()
        .on_scroll_offset(move |at: ScrollPos| {
            let (offset, max, port) = (at.offset[0], at.max[0], at.viewport[0]);
            if max <= 0.5 || port <= 0.0 {
                g.set(0.0);
                ww.set(0.0);
                return;
            }
            let thumb = (port * port / (port + max)).max(BAR_MIN).min(port);
            g.set(BAR_W);
            ww.set(thumb);
            t.set([(offset / max).clamp(0.0, 1.0) * (port - thumb), 0.0]);
        })
        .child(body);
    let thumb = el()
        .key(format!("{key}-thumb"))
        .pin(Some(0.0), Some(0.0), None, Some(0.0))
        .radius(BAR_RADIUS)
        .fill(colors().edge)
        .live_width(&width)
        .live_offset(&top);
    let rail = el().key(format!("{key}-bar")).w_full().shrink_by(0.0).clip_x().live_height(&gutter).child(thumb);
    col().key(format!("{key}-col")).w_full().min_w(0.0).child(view).child(rail)
}
