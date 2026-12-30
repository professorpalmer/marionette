//! The live token stream of one swarm worker (React `Bubble` with `workerStream`,
//! `TranscriptList.tsx:4103`): a "worker streaming" label, then a capped box that holds at its
//! newest text and fades the older lines at the top. The wire gives it as a part of tool
//! `marionette_wire::WORKER_TOOL` and drops it (`gone`) when the swarm action ends.

use rune::{El, ScrollSpec, TextStyle, col, row, text};
use serde_json::Value;

use super::{EDGE, FAINT, tone};
use crate::TimelineHost;
use crate::style::mn_rem;

/// `text-ui-10.5 leading-[1.7] font-mono`.
const MONO_10_5: TextStyle = TextStyle::new(10.5, 400.0).lh(10.5 * 1.7).tracking(crate::style::MN_TRACKING - 0.0155 * 10.5).family(rune::tok::Family::SystemMono);
/// `font-mono` of the label, `text-ui-10 uppercase tracking-wider` (0.05 em).
const LABEL: TextStyle = TextStyle::new(10.0, 400.0).lh(15.0).tracking(0.05 - 0.0155 * 10.0).family(rune::tok::Family::SystemMono);

/// The text a worker part shows: none when the part is gone or holds only white space
/// (React returns `null` for an empty preview).
pub fn shown(input: &Value) -> Option<&str> {
    if input["gone"] == true {
        return None;
    }
    input["text"].as_str().filter(|t| !t.trim().is_empty())
}

/// The bubble of one worker part, or `None`.
pub fn view<S: TimelineHost>(s: &S, key: &str, input: &Value) -> Option<El> {
    let body = shown(input)?;
    let label = row()
        .key("label")
        .gap(mn_rem(0.375))
        .center_y()
        .px(mn_rem(0.125))
        .child(crate::receipts::spinner(10.0, tone(FAINT, 0.7), s.reduced_motion()))
        .child(text("WORKER STREAMING").font(LABEL).color(tone(FAINT, 1.0)).single_line());
    let ticker = col()
        .key("ticker")
        .w_full()
        .max_h(mn_rem(7.5))
        .pl(mn_rem(0.625))
        .border_sides([0.0, 0.0, 0.0, 2.0], tone(EDGE, 0.4))
        .border_layout()
        .clip_fade_linear(mn_rem(1.8), 0.0, 0.0, 0.0)
        .scroll(ScrollSpec { stick_bottom: true })
        .child(text(body.to_owned()).font(MONO_10_5).color(tone(FAINT, 0.7)).wrap_anywhere());
    Some(
        col()
            .key(key.to_owned())
            .w_full()
            .my(mn_rem(0.25))
            .gap(mn_rem(0.125))
            .child(label)
            .child(row().key("cap").w_full().child(col().key("box").w_full().child(ticker))),
    )
}

#[cfg(test)]
mod tests {
    use super::shown;
    use serde_json::json;

    #[test]
    fn gone_or_blank_shows_nothing() {
        assert_eq!(shown(&json!({"worker_id": "w1", "text": "hi"})), Some("hi"));
        assert_eq!(shown(&json!({"worker_id": "w1", "text": "  \n"})), None);
        assert_eq!(shown(&json!({"worker_id": "w1", "gone": true, "text": "hi"})), None);
    }
}
