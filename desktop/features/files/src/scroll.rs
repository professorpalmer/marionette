//! `overflow-y-auto` with the React scroll bar (`index.css` `::-webkit-scrollbar`): a 7 px gutter
//! while the content overflows, and a `#2c3036` thumb with radius 4 in it. The pattern is the one
//! of the History panel.

use marionette_ui::tokens::colors;
use rune::{El, Live, ScrollPos, ScrollSpec, col, el, row};

const BAR_W: f32 = 7.0;
const BAR_RADIUS: f32 = 4.0;
/// The shortest thumb that Chromium draws.
const BAR_MIN: f32 = 18.0;

thread_local! {
    static BAR: (Live<f32>, Live<[f32; 2]>, Live<f32>) = (Live::new(0.0), Live::new([0.0, 0.0]), Live::new(0.0));
}

/// A vertical scroll box that fills the height that its parent gives it. `view` adds handlers
/// to the scroll view, which covers the empty space below the content too.
pub fn scroller(key: &str, body: El, view: impl FnOnce(El) -> El) -> El {
    let (gutter, top, height) = BAR.with(|b| b.clone());
    let (g, t, h) = (gutter.clone(), top.clone(), height.clone());
    let port = col()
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
    row().key(format!("{key}-row")).w_full().min_h(0.0).grow(1.0).child(view(port)).child(rail)
}
