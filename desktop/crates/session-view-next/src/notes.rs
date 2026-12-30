//! The report of a nested session in its parent timeline (React `SessionNoteRow`).
//!
//! A row of its own at its place in the stream, so a fold cannot hide it. A press on the name
//! opens the child session.

use rune::{Cursor, El, TextStyle, Tx, col, el, row, text};

use crate::TimelineHost;
use crate::style::{MN_SANS, MN_TRACKING, mn_color, mn_rem};

/// `nestStatusLabel` and `nestStatusDot` (`lib/nestedSessions.ts`): an unknown status is done.
fn status(raw: &str) -> (&'static str, &'static str) {
    match raw {
        "working" => ("Working", "#9aa1ab"),
        "failed" => ("Failed", "#e0796b"),
        "stopped" => ("Stopped", "#8b919a"),
        _ => ("Done", "#4ec08a"),
    }
}

/// `plainReport`: the markdown emphasis and code marks come off.
pub fn plain_report(report: &str) -> String {
    report.replace("**", "").replace("__", "").replace('`', "")
}

const TXT: &str = "#ececef";
const MUTED: &str = "#9aa1ab";
const FAINT: &str = "#8b919a";
/// `border-edge/30`.
const EDGE_30: &str = "#2c30364d";
/// `bg-panel2/15`.
const PANEL2_15: &str = "#22262b26";

/// `text-ui-11`.
const UI_11: TextStyle = TextStyle::new(11.0, 400.0).lh(16.5).tracking(MN_TRACKING).family(MN_SANS);
/// `font-medium`.
const UI_11_MEDIUM: TextStyle = TextStyle::new(11.0, 500.0).lh(16.5).tracking(MN_TRACKING).family(MN_SANS);
/// `line-clamp-3`.
const REPORT_LINES: usize = 3;

/// The row of the note part with `payload` (`marionette_wire::NOTE_TOOL`).
pub fn view<S: TimelineHost>(payload: &opencode_kit::model::ToolPayload) -> El {
    let input = payload.input();
    let field = |k: &str| input[k].as_str().unwrap_or("").to_owned();
    let child = field("child_id");
    let name = Some(field("name")).filter(|n| !n.is_empty()).unwrap_or_else(|| child.clone());
    let (label, dot) = status(input["status"].as_str().unwrap_or(""));
    let by_user = if input["driver"] == "user" { " \u{b7} you drove this turn" } else { "" };
    let report = plain_report(&field("report"));
    let open = child.clone();
    let head = row()
        .key("note-head")
        .role("button")
        .label(format!("Open {name}"))
        .help(format!("Open {name}"))
        .max_w_full()
        .gap(mn_rem(0.375))
        .center_y()
        .radius(mn_rem(0.375))
        .cursor(Cursor::Pointer)
        .focusable(true)
        .child(el().key("note-dot").size(6.0, 6.0).radius(3.0).fill(mn_color(dot)).a11y_hidden())
        .child(text(name).key("note-name").font(UI_11_MEDIUM).color(mn_color(TXT)).truncate().shrink().min_w(0.0))
        .child(text(format!("\u{b7} {label}{by_user}")).key("note-status").font(UI_11).color(mn_color(FAINT)).single_line())
        .on_press(move |s: &mut S, tx: &mut Tx| S::open_child_session(s, &open, tx));
    let body = (!report.is_empty()).then(|| text(report).key("note-report").font(UI_11).color(mn_color(MUTED)).wrap_anywhere().max_lines(REPORT_LINES).mt(mn_rem(0.25)));
    col().key(format!("note-{child}")).w_full().my(mn_rem(0.25)).child(
        col()
            .key("session-note")
            .w_full()
            .px(mn_rem(0.75))
            .py(mn_rem(0.5))
            .radius(mn_rem(0.5))
            .border(1.0, mn_color(EDGE_30))
            .fill(mn_color(PANEL2_15))
            .child(head)
            .children(body),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reports_lose_their_marks_and_statuses_follow_react() {
        assert_eq!(plain_report("**Done** with `x` and __y__"), "Done with x and y");
        assert_eq!(status("working").0, "Working");
        assert_eq!(status("weird").0, "Done");
        assert_eq!(status("failed").0, "Failed");
    }
}
