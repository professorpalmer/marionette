//! `overflow-y-auto` with the React scroll bar (`index.css` `::-webkit-scrollbar`): a 7 px gutter
//! while the content overflows, and a `#2c3036` thumb with radius 4 in it. The pattern is the one
//! of the Economics panel. Each scroll box has its own bar, keyed by the box.

use marionette_ui::tokens::colors;
use marionette_ui::ShellHost;
use rune::{Drag, El, Live, Phase, ScrollPos, ScrollSpec, col, el, row};
use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::rc::Rc;

pub const BAR_W: f32 = 7.0;
const BAR_RADIUS: f32 = 4.0;
/// The shortest thumb that Chromium draws for this 7 px bar: 26 CSS px, measured on the
/// thumb of a 3100-line diff in the Electron reference (`show-more.ref.png`).
const BAR_MIN: f32 = 26.0;
/// `::-webkit-scrollbar-thumb:hover { background: #3b4046 }` (`index.css`).
const THUMB_HOVER: &str = "#3b4046";

/// The bar of one scroll box. The scroll offset moves it without a new view.
#[derive(Clone)]
struct Bar {
    gutter: Live<f32>,
    top: Live<[f32; 2]>,
    height: Live<f32>,
    /// The last scroll position: offset, maximum offset, viewport height, thumb height.
    at: Rc<Cell<[f32; 4]>>,
}

thread_local! {
    static BARS: RefCell<HashMap<String, Bar>> = RefCell::new(HashMap::new());
}

fn bar(key: &str) -> Bar {
    BARS.with(|b| {
        b.borrow_mut()
            .entry(key.to_owned())
            .or_insert_with(|| Bar { gutter: Live::new(0.0), top: Live::new([0.0, 0.0]), height: Live::new(0.0), at: Rc::new(Cell::new([0.0; 4])) })
            .clone()
    })
}

/// A vertical scroll box around `body`. With `cap`, the box is as tall as its content up to
/// `cap` (CSS `max-height`); without it, the box fills the height that its parent gives it.
pub fn scroller<S: ShellHost>(key: &str, body: El, cap: Option<f32>) -> El {
    view_scroller::<S>(key, col().child(body), cap)
}

/// [`scroller`] whose view is `view` itself, a flex column: a child with `grow` fills the
/// height that the other children leave, down to its own `min_h`, as in a CSS
/// `flex flex-col overflow-y-auto` box.
pub fn view_scroller<S: ShellHost>(key: &str, view: El, cap: Option<f32>) -> El {
    let Bar { gutter, top, height, at } = bar(key);
    let (g, t, h, pos) = (gutter.clone(), top.clone(), height.clone(), at.clone());
    let view_key = format!("{key}-view");
    let mut view = view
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
                pos.set([0.0; 4]);
                return;
            }
            let thumb = (port * port / (port + max)).max(BAR_MIN).min(port);
            pos.set([offset, max, port, thumb]);
            g.set(BAR_W);
            h.set(thumb);
            t.set([0.0, (offset / max).clamp(0.0, 1.0) * (port - thumb)]);
        });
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
        .live_offset(&top)
        // A drag of the thumb scrolls the box, as Chromium's thumb does: the content moves
        // `max / (port - thumb)` points for each point of pointer travel.
        .hover_fill(marionette_ui::tokens::hex(THUMB_HOVER))
        .on_drag(move |s: &mut S, d: &mut Drag, tx: &mut rune::Tx| {
            let [offset, max, port, thumb] = at.get();
            if d.phase == Phase::Down {
                // A press outside the file rows takes the focus from them, as in the page.
                crate::blur_row(s);
                d.data = offset;
                return;
            }
            let track = port - thumb;
            if max > 0.0 && track > 0.0 {
                tx.scroll_to_y(view_key.clone(), (d.data + d.dy * max / track).clamp(0.0, max));
            }
        });
    let rail = el().key(format!("{key}-bar")).h_full().shrink_by(0.0).clip_y().live_width(&gutter).child(thumb);
    let mut out = row().key(format!("{key}-row")).w_full().min_h(0.0).child(view).child(rail);
    out = match cap {
        Some(c) => out.max_h(c),
        None => out.grow(1.0),
    };
    out
}
