//! The live text of the workers of one swarm (`marionette_wire::WORKER_TOOL`): one line with
//! their number, shut until the reader opens it. Open, each worker has a label and a capped box
//! that holds at its newest text. The part is `gone` when the swarm action ends.

use rune::{Cursor, El, ScrollSpec, TextStyle, Tx, col, icon, row, text};
use serde_json::Value;

use super::{EDGE, FAINT, MUTED, UI_11, tone};
use crate::TimelineHost;
use crate::style::{MN_CHEVRON_DOWN, MN_CHEVRON_RIGHT, mn_rem};

/// `text-ui-10.5 leading-[1.7] font-mono`.
const MONO_10_5: TextStyle = TextStyle::new(10.5, 400.0).lh(10.5 * 1.7).tracking(crate::style::MN_TRACKING - 0.0155 * 10.5).family(rune::tok::Family::SystemMono);
/// The label over the text of one worker.
const LABEL: TextStyle = TextStyle::new(10.0, 400.0).lh(15.0).family(rune::tok::Family::SystemMono);

/// The number and the text of each worker that a part shows, without blank lines, in the order
/// the workers came. Empty when the part is gone or no worker said anything.
pub fn shown(input: &Value) -> Vec<(usize, String)> {
    if input["gone"] == true {
        return Vec::new();
    }
    let clean = |t: &Value| t.as_str().unwrap_or("").lines().map(str::trim_end).filter(|l| !l.is_empty()).collect::<Vec<_>>().join("\n");
    input["workers"].as_array().into_iter().flatten().map(clean).enumerate().map(|(i, t)| (i + 1, t)).filter(|(_, t)| !t.is_empty()).collect()
}

/// The row of one worker part, or `None`.
pub fn view<S: TimelineHost>(s: &S, key: &str, input: &Value) -> Option<El> {
    let texts = shown(input);
    if texts.is_empty() {
        return None;
    }
    let title = if texts.len() == 1 { "1 worker".to_owned() } else { format!("{} workers", texts.len()) };
    let fold = format!("{key}:fold");
    let open = crate::disclosure::is_open(s, &fold, false);
    let held = key.to_owned();
    let line = row()
        .key("head")
        .role("button")
        .label(title.clone())
        .expanded(open)
        .gap(mn_rem(0.375))
        .center_y()
        .cursor(Cursor::Pointer)
        .child(crate::receipts::spinner(11.0, tone(FAINT, 0.9), s.reduced_motion()))
        .child(text(title).font(UI_11).color(tone(MUTED, 1.0)).single_line())
        .child(icon(if open { &MN_CHEVRON_DOWN } else { &MN_CHEVRON_RIGHT }, 12.0).color(tone(FAINT, 1.0)))
        .on_press(move |s: &mut S, tx: &mut Tx| crate::disclosure::flip_in_place(s, tx, &fold, &held));
    let mut out = col().key(key.to_owned()).w_full().my(mn_rem(0.25)).gap(mn_rem(0.375)).child(row().key("line").child(line));
    if open {
        for (n, body) in texts {
            out = out.child(worker(n, body));
        }
    }
    Some(out)
}

/// The newest text of worker number `n`.
fn worker(n: usize, body: String) -> El {
    let box_ = col()
        .key("text")
        .w_full()
        .max_h(mn_rem(7.5))
        .pl(mn_rem(0.625))
        .border_sides([0.0, 0.0, 0.0, 2.0], tone(EDGE, 0.4))
        .border_layout()
        .clip_fade_linear(mn_rem(1.8), 0.0, 0.0, 0.0)
        .scroll(ScrollSpec { stick_bottom: true })
        .child(text(body).font(MONO_10_5).color(tone(FAINT, 0.7)).wrap_anywhere());
    col()
        .key(format!("w{n}"))
        .w_full()
        .gap(mn_rem(0.125))
        .child(text(format!("Worker {n}")).font(LABEL).color(tone(FAINT, 1.0)).single_line())
        .child(box_)
}

#[cfg(test)]
mod tests {
    use super::shown;
    use serde_json::json;

    #[test]
    fn a_worker_text_has_no_blank_lines() {
        assert_eq!(shown(&json!({"workers": ["\n\nI read it.\n\n\nNow the rest.\n\n\n", "  \n", "ok"]})), [(1, "I read it.\nNow the rest.".to_owned()), (3, "ok".to_owned())]);
        assert!(shown(&json!({"gone": true})).is_empty());
    }
}
