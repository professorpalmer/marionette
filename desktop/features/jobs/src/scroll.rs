//! `overflow-y-auto` with the React scroll bar (`index.css` `::-webkit-scrollbar`): a 7 px gutter
//! while the content overflows, and a thumb with radius 4 in it. The pattern is the one of the
//! History and Economics panels.

use marionette_ui::tokens::colors;
use rune::{El, Live, ScrollPos, ScrollSpec, col, el, row};
use std::cell::RefCell;

const BAR_W: f32 = 7.0;
const BAR_RADIUS: f32 = 4.0;
/// The shortest thumb that Chromium draws.
const BAR_MIN: f32 = 18.0;

/// The bar of the list. The scroll offset moves it without a new view.
#[derive(Clone)]
struct Bar {
    gutter: Live<f32>,
    top: Live<[f32; 2]>,
    height: Live<f32>,
}

thread_local! {
    static BAR: RefCell<Option<Bar>> = const { RefCell::new(None) };
}

fn bar() -> Bar {
    BAR.with(|b| {
        b.borrow_mut()
            .get_or_insert_with(|| Bar { gutter: Live::new(0.0), top: Live::new([0.0, 0.0]), height: Live::new(0.0) })
            .clone()
    })
}

/// A vertical scroll box around `body` that fills the height its parent gives it. The scrolling
/// column has the key `key`, so `Tx::scroll_into_view_in(key, ..)` works on it.
pub fn scroller(key: &str, body: El) -> El {
    let Bar { gutter, top, height } = bar();
    let (g, t, h) = (gutter.clone(), top.clone(), height.clone());
    let view = col()
        .key(key.to_owned())
        .w(0.0)
        .grow(1.0)
        .min_w(0.0)
        .h_full()
        .scroll(ScrollSpec::default())
        .on_scroll_offset(move |at: ScrollPos| {
            let (offset, max, port) = (at.offset[1], at.max[1], at.viewport[1]);
            if max <= 0.5 || port <= 0.0 {
                g.set(0.0);
                h.set(0.0);
                return;
            }
            let thumb = (port * port / (port + max)).max(BAR_MIN).min(port);
            g.set(BAR_W);
            h.set(thumb);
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
    row().key(format!("{key}-row")).w_full().min_h(0.0).grow(1.0).child(view).child(rail)
}
