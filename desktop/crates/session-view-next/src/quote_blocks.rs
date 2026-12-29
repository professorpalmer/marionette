//! The quote items of a sent prompt in its bubble (`TranscriptList.tsx` `ClampedProse`,
//! `ClampedSegment`): each quote behind a 2 px bar in muted text, its reply directly under it,
//! then the typed text. A quote past 120 px folds with "Show more" under it.

use marionette_wire::quoted::{Segment, SegmentKind, segments};
use rune::{Color, El, Tx, col, el, icon, row, text};

use crate::TimelineHost;
use crate::palette::Pal;
use crate::style::{mn_color, mn_rem};

/// `TRANSCRIPT_QUOTE_CLAMP_PX`.
const QUOTE_CLAMP: f32 = 120.0;
/// `pl-2.5` after the 2 px bar (`border-l-2`).
const BAR: f32 = 2.0;
const PAD: f32 = 10.0;
/// `text-ui-11` of the Show more toggle.
const TOGGLE: rune::TextStyle = rune::TextStyle::new(11.0, 400.0).lh(16.5);

static CHEVRON_UP: rune::Icon = rune::Icon {
    name: "lucide-chevron-up",
    view: 24.0,
    body: r#"<path d="m18 15-6-6-6 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// The `expanded` key of quote `n` of message `id` (the row memo reads the `quote-open:` keys).
fn open_key(id: &str, n: usize) -> String {
    format!("quote-open:{id}:m{n}")
}

/// The words of a prompt with at least one quote, or none for a prompt with no quote.
/// `width`: the wrap width of the bubble text.
pub fn view<S: TimelineHost>(s: &S, p: &Pal, id: &str, body: &str, ink: Color, width: f32) -> Option<El> {
    if !marionette_wire::quoted::has_quote(body) {
        return None;
    }
    let parts = segments(body, None);
    let font = crate::style::bubble_font(p.dark);
    let mut out = col().key(format!("text-{id}")).min_w(0.0);
    for (n, Segment { kind, text: words }) in parts.into_iter().enumerate() {
        let first = n == 0;
        // `segmentSpace`: a new quote or the typed text starts a new unit.
        let (top, bottom) = match kind {
            SegmentKind::Quote => (if first { mn_rem(0.375) } else { mn_rem(0.75) }, mn_rem(0.25)),
            SegmentKind::Reply => (0.0, 0.0),
            SegmentKind::Text => (if first { 0.0 } else { mn_rem(0.75) }, 0.0),
        };
        let part = match kind {
            SegmentKind::Quote => quote_block::<S>(s, p, id, n, &words, width),
            _ => text(words).key(format!("text-{id}-{n}")).font(font).color(ink).wrap_anywhere().into(),
        };
        out = out.child(col().key(format!("part-{n}")).w_full().min_w(0.0).mt(top).mb(bottom).child(part));
    }
    Some(out)
}

fn quote_block<S: TimelineHost>(s: &S, p: &Pal, id: &str, n: usize, words: &str, width: f32) -> El {
    let inner_w = (width - BAR - PAD).max(1.0);
    let h = crate::user_markdown::visual_height(words, inner_w);
    let over = h > QUOTE_CLAMP + 4.0;
    let key = open_key(id, n);
    let open = s.expanded().contains(&key);
    let block = row()
        .key("quote")
        .w_full()
        .min_w(0.0)
        .child(el().key("bar").w(BAR).self_stretch().fill(mn_color("#3b4046")))
        .child(
            // The text of a quote is Markdown of the message it came from.
            col().key("quote-text").grow(1.0).min_w(0.0).pl(PAD).child(
                col().key(format!("text-{id}-{n}")).w_full().min_w(0.0).child(crate::style::markdown_tinted::<S>(p, words, 1.0, false, p.muted, inner_w)),
            ),
        );
    if !over {
        return block;
    }
    let mut clip = col().key("quote-clip").w_full().min_w(0.0).child(block);
    if !open {
        clip = clip.max_h(QUOTE_CLAMP).clip_soft(0.0).child(
            el().key("quote-fade")
                .inert()
                .a11y_hidden()
                .pin(None, None, Some(0.0), Some(0.0))
                .w_full()
                .h(32.0)
                .linear_gradient(std::f32::consts::PI, [(0.0, mn_color("#23262b00")), (1.0, mn_color("#23262b"))]),
        );
    }
    let hot = mn_color("#ececef");
    let held = format!("text-{id}-{n}");
    let label = if open { "Show less" } else { "Show more" };
    let glyph = if open { &CHEVRON_UP } else { &crate::style::MN_CHEVRON_DOWN };
    let toggle = row()
        .key("quote-toggle")
        .role("button")
        .label(label)
        .mt(4.0)
        .gap(2.0)
        .center_y()
        .cursor(rune::Cursor::Pointer)
        .hover_group()
        .child(icon(glyph, 12.0).color(p.muted.alpha(0.9)).group_color(hot))
        .child(text(label).font(TOGGLE).color(p.muted.alpha(0.9)).group_color(hot))
        .on_press(move |s: &mut S, tx: &mut Tx| {
            crate::disclosure::flip_in_place(s, tx, &key, &held);
        });
    col().key("quote-fold").w_full().min_w(0.0).child(clip).child(toggle)
}
