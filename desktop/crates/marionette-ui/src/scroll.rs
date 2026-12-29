//! `overflow-y-auto` with the React scroll bar (`index.css` `::-webkit-scrollbar`): a 7 px gutter
//! while the content overflows, and a `#2c3036` thumb with radius 4 in it. Each scroll box has its
//! own bar, found by its key. The scroll offset moves the bar without a new view.

use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::rc::Rc;

use rune::{Drag, El, Live, Phase, ScrollPos, ScrollSpec, Tx, col, el, row};

use crate::ShellHost;
use crate::tokens::colors;

/// The width of the gutter (`::-webkit-scrollbar { width: 7px }`).
pub const BAR_W: f32 = 7.0;
const BAR_RADIUS: f32 = 4.0;
/// The shortest thumb that Chromium draws.
const BAR_MIN: f32 = 18.0;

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
            .or_insert_with(|| Bar {
                gutter: Live::new(0.0),
                top: Live::new([0.0, 0.0]),
                height: Live::new(0.0),
                at: Rc::default(),
            })
            .clone()
    })
}

/// The thumb height and top in a viewport of `port` px with `max` px to scroll, at `offset`.
/// `None` when nothing overflows.
fn thumb(offset: f32, max: f32, port: f32) -> Option<(f32, f32)> {
    if max <= 0.5 || port <= 0.0 {
        return None;
    }
    let h = (port * port / (port + max)).max(BAR_MIN).min(port);
    Some((h, (offset / max).clamp(0.0, 1.0) * (port - h)))
}

/// A vertical scroll box around `body` that fills the height its parent gives it. The scrolling
/// column has the key `key`, so `Tx::scroll_into_view_in(key, ..)` works on it.
pub fn scroller<S: ShellHost>(key: &str, body: El) -> El {
    scroller_with::<S>(key, body, |view| view)
}

/// [`scroller`] for the main content of a modal: a press in it focuses it, so Space pages it
/// (Shift+Space back) and Up and Down move it a line, as Chromium does. No Tab stop and no ring.
/// A switch that disables itself while it saves parks its focus on its own
/// (`mn_settings_general::parking`).
pub fn focusable_scroller<S: ShellHost>(key: &str, body: El) -> El {
    scroller_with::<S>(key, body, |view| view.label("Content").focusable(true).tab_index(-1).no_focus_ring())
}

/// The last scroll position of one axis: the offset, the farthest offset, and the free length of
/// the track (the viewport less the thumb).
pub type Place = Rc<Cell<[f32; 3]>>;

/// `thumb` with a drag: over the whole track it scrolls from the start to the end. `to` puts the
/// scroll at an offset.
pub fn draggable<S: ShellHost>(thumb: El, place: Place, horizontal: bool, to: impl Fn(&mut Tx, f32) + 'static) -> El {
    thumb.on_drag(move |_: &mut S, d: &mut Drag, tx: &mut Tx| {
        let [offset, max, track] = place.get();
        if d.phase == Phase::Down {
            d.data = offset;
        } else if track > 0.0 {
            let delta = if horizontal { d.dx } else { d.dy };
            to(tx, (d.data + delta * max / track).clamp(0.0, max));
        }
    })
}

/// [`scroller`] where `more` adds handlers to the scrolling column.
pub fn scroller_with<S: ShellHost>(key: &str, body: El, more: impl FnOnce(El) -> El) -> El {
    let Bar {
        gutter,
        top,
        height,
        at: place,
    } = bar(key);
    let (g, t, h, pos) = (gutter.clone(), top.clone(), height.clone(), place.clone());
    let view_key = key.to_owned();
    let view = col()
        .key(key.to_owned())
        .w(0.0)
        .grow(1.0)
        .min_w(0.0)
        .h_full()
        .scroll(ScrollSpec::default())
        .on_scroll_offset(move |at: ScrollPos| {
            match thumb(at.offset[1], at.max[1], at.viewport[1]) {
                None => {
                    g.set(0.0);
                    h.set(0.0);
                    pos.set([0.0; 3]);
                }
                Some((th, tt)) => {
                    pos.set([at.offset[1], at.max[1], at.viewport[1] - th]);
                    g.set(BAR_W);
                    h.set(th);
                    t.set([0.0, tt]);
                }
            }
        })
        .child(body);
    let view = more(view);
    let thumb_el = el()
        .key(format!("{key}-thumb"))
        .pin(Some(0.0), Some(0.0), Some(0.0), None)
        .radius(BAR_RADIUS)
        .fill(colors().edge)
        .live_height(&height)
        .live_offset(&top);
    let thumb_el = draggable::<S>(thumb_el, place, false, move |tx, y| tx.scroll_to_y(view_key.clone(), y));
    let rail = el()
        .key(format!("{key}-bar"))
        .h_full()
        .shrink_by(0.0)
        .clip_y()
        .live_width(&gutter)
        .child(thumb_el);
    row()
        .key(format!("{key}-row"))
        .w_full()
        .min_h(0.0)
        .grow(1.0)
        .child(view)
        .child(rail)
}

#[cfg(test)]
mod tests {
    use super::thumb;

    #[test]
    fn thumb_follows_chromium() {
        assert_eq!(thumb(0.0, 0.0, 500.0), None);
        assert_eq!(thumb(0.0, 0.4, 500.0), None);
        // 500 px port, 500 px to scroll: half-height thumb, at the top, then at the end.
        assert_eq!(thumb(0.0, 500.0, 500.0), Some((250.0, 0.0)));
        assert_eq!(thumb(500.0, 500.0, 500.0), Some((250.0, 250.0)));
        // A long page gets the shortest thumb.
        assert_eq!(thumb(0.0, 100000.0, 500.0).unwrap().0, 18.0);
    }
}
