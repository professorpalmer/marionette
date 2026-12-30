//! Compactions in the timeline, as the Marionette React app draws them (`TranscriptList.tsx`
//! `CompactionReceipt`, `conversation/SystemEventRow.tsx`, `streamApply.ts` labels).
//!
//! The Marionette backend sends no OpenCode compaction. `marionette_wire` puts the Marionette
//! row in the OpenCode model: a done row is JSON in the summary, an aborted row is JSON in the
//! error message, and a running row holds `{"compacting": text}` (a stream pass: the React
//! "Summarizing chat context" pill) or `{"manual": true}` (Compact now: the React progress row).
//! Each compaction is one row ([`Piece::Quiet`]). The other pieces stay for the shared divider
//! rhythm of the timeline.

use opencode_kit::model::{Compaction, CompactionStatus};
use rune::{Color, Cursor, El, Icon, LoopSpec, TextStyle, Transition, Tx, col, el, icon, row, text};
use serde_json::Value;

use rune_knobs::{Group, Knob};

use crate::TimelineHost;
use crate::palette::Pal;
use crate::style::{MN_FOLD, MN_SANS, MN_TRACKING, UI, mn_color, mn_rem};

/// One row of a compaction in the timeline.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Piece {
    Quiet,
    Start,
    /// The divider that says how it ended.
    End,
    Error,
}

impl Piece {
    pub fn key(self, id: &str) -> String {
        let name = match self {
            Piece::Quiet => "quiet",
            Piece::Start => "start",
            Piece::End => "end",
            Piece::Error => "error",
        };
        format!("cmp-{id}-{name}")
    }
}

/// The rows `c` takes, top to bottom: one Marionette row.
pub fn pieces(_c: &Compaction) -> Vec<Piece> {
    vec![Piece::Quiet]
}

/// Whether `piece` draws as a divider.
pub fn is_divider(piece: Piece) -> bool {
    piece != Piece::Error
}

/// Piece `piece` of compaction `c` at `run`.
pub fn view<S: TimelineHost>(s: &S, _p: &Pal, c: &Compaction, _piece: Piece, run: Run) -> El {
    let (over, under) = space(s, run);
    // At the top of the session, React's list starts less low than a Rune divider does: the
    // receipt sits 4 px higher, the progress row 1 px (measured on the composer-compact-*
    // references at 1280x820).
    let lift = match (run.over, shown(c)) {
        (Over::Own, Shown::Progress) => 1.0,
        (Over::Own, _) => 4.0,
        _ => 0.0,
    };
    col().w_full().pt((over - lift).max(0.0)).pb(under).child(mn_view(s, c))
}

/// Allocation-free memo stamp for a compaction row.
pub(crate) fn memo_stamp<S: TimelineHost>(s: &S, c: &Compaction, piece: Piece, run: Run) -> u64 {
    use std::hash::{DefaultHasher, Hash, Hasher};
    let open = s.expanded().contains(&Piece::Quiet.key(&c.id));
    let live = s.active_session_id().is_some_and(|id| s.is_session_live(id));
    let mut h = DefaultHasher::new();
    (&c.id, std::mem::discriminant(&c.status), &c.summary, &c.error, c.created, piece, run, open, live, s.knobs().get(&DIVIDER_GAP).to_bits(), mn_rem(1.0).to_bits())
        .hash(&mut h);
    h.finish()
}

/// A compaction the server admitted but hasn't started.
pub fn queued<S: TimelineHost>(s: &S, p: &Pal, run: Run) -> El {
    divider(s, p, opencode_i18n::t!("ui.messagePart.compaction.queued"), run)
}

/// Line to line, in points, for dividers stacked back to back.
pub const DIVIDER_GAP: Knob = Knob::new("Divider gap", 16.0, 48.0, 28.0).step(2.0).about("Line to line for stacked dividers");

pub const GROUP: Group = Group::new("Dividers", "dividers", &[DIVIDER_GAP]).under("Timeline");

/// The height of a divider's words, which its lines run through the middle of.
pub const WORDS: f32 = 16.0;

/// What sits beside a divider, on one side.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Hash)]
pub enum Beside {
    /// Rows with no room of their own toward it, as a reply's text: the turn's usual 16.
    #[default]
    Other,
    /// A row that brings its own room: a prompt (its copy line under it), Working, the end.
    Spaced,
    /// Another divider: the two lines sit [`DIVIDER_GAP`] apart.
    Divider,
}

/// What sits above and below a divider, and who holds the room over its words.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Hash)]
pub struct Run {
    pub above: Beside,
    pub below: Beside,
    pub over: Over,
}

/// Who holds the room over a divider's words. The row above holds the room between two rows,
/// never the lower row (official `timeline-next/spacing.ts` `timelineGaps`, where a divider is a
/// row like any other; `packages/app/AGENTS.md` "Rows that load above the reader"): a divider
/// that took it on top would change when the row before it loads, and move what is on screen.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Hash)]
pub enum Over {
    /// The divider: it starts the session, and nothing loads above it.
    #[default]
    Own,
    /// The divider: it follows the running turn's tail (`Working` lane), so a queued compaction
    /// arriving beneath the tail carries its own `L` clearance without altering the tail's height.
    Tail,
    /// The row above it, under what that row shows.
    Above,
    /// Nobody yet: older messages are still to load above it, and the row that lands there will.
    Waiting,
}

/// Stack half-gap when `beside` is another divider ([`DIVIDER_GAP`] line to line); non-divider
/// block spacing (`L` 32 pt / `S` 16 pt) is owned by `timeline::rhythm` (`timeline-next/spacing.ts`,
/// `separator.tsx`, `compaction.tsx`).
pub fn side<S: TimelineHost>(s: &S, beside: Beside) -> f32 {
    match beside {
        Beside::Other | Beside::Spaced => 0.0,
        Beside::Divider => (s.knobs().get(&DIVIDER_GAP).max(WORDS) - WORDS) / 2.0,
    }
}

/// The room over and under a divider's words at `run`, in its own row: 8 pt when it starts the
/// session (`timeline_top` supplies the other 8 pt), `L - LANE_TEXT_BOTTOM` below an active turn
/// tail, else none where the row above holds it ([`Over`]).
pub fn space<S: TimelineHost>(s: &S, run: Run) -> (f32, f32) {
    let over = match run.over {
        Over::Own => 8.0,
        Over::Tail => (crate::timeline::rhythm::L - crate::working::LANE_TEXT_BOTTOM).max(0.0).round(),
        Over::Above | Over::Waiting => 0.0,
    };
    (over, side(s, run.below))
}

/// Flat muted hairlines flank the label (OpenCode b181df309d, `timeline-separator.tsx`).
pub fn divider<S: TimelineHost>(s: &S, p: &Pal, label: &str, run: Run) -> El {
    divider_of(s, p, text(label.to_owned()).key("label").font(UI).color(p.faint).truncate_fade(), run)
}

/// The divider around any `words`, such as a label with its value (a moved session's folder).
pub fn divider_of<S: TimelineHost>(s: &S, p: &Pal, words: El, run: Run) -> El {
    // The lines keep some length when long words (a moved session's folder) fill the row.
    let line = |key: &'static str| el().key(key).h(1.0).grow(1.0).min_w(24.0).fill(p.border_muted);
    let (over, under) = space(s, run);
    col().w_full().child(row().w_full().pt(over).pb(under).gap(12.0).center_y().child(line("start")).child(words).child(line("end")).key("separator"))
}

// ---------------------------------------------------------------------------------------------
// The Marionette row

/// What a compaction of this client draws.
#[derive(Clone, Debug, PartialEq)]
pub enum Shown {
    /// Compact now in flight: the React `thinking` row "Compacting session context on
    /// backend..." and the busy footer.
    Progress,
    /// A stream pass in flight: the React compacting pill with its text.
    Compacting(String),
    /// A settled pass: the React `CompactionItem` fields.
    Row(Value),
}

/// Reads what `c` draws (see the module text).
pub fn shown(c: &Compaction) -> Shown {
    let parse = |t: &str| serde_json::from_str::<Value>(t).unwrap_or(Value::Null);
    match c.status {
        CompactionStatus::Running => {
            let v = parse(&c.summary);
            match v["compacting"].as_str() {
                Some(t) => Shown::Compacting(t.to_owned()),
                None => Shown::Progress,
            }
        }
        CompactionStatus::Completed => Shown::Row(parse(&c.summary)),
        CompactionStatus::Failed => {
            let mut v = c.error.as_ref().map(|e| parse(&e.1)).unwrap_or(Value::Null);
            if !v.is_object() {
                v = serde_json::json!({"aborted": true});
            }
            v["aborted"] = true.into();
            Shown::Row(v)
        }
    }
}

/// React `compactionSuccessLabel`.
pub fn success_label(row: &Value) -> String {
    let aged = row["aged_results"].as_u64().unwrap_or(0);
    if aged > 0 {
        return format!("Aged {aged} old tool result{}", if aged == 1 { "" } else { "s" });
    }
    if row["mode"] == "tool_result_aging" {
        return "Trimmed earlier reasoning".to_owned();
    }
    "Context compacted".to_owned()
}

/// React `compactionRowChrome(it).label`.
pub fn row_label(row: &Value) -> String {
    if row["aborted"] == true {
        if let Some(m) = row["message"].as_str().filter(|m| !m.is_empty()) {
            return m.to_owned();
        }
        return match row["reason"].as_str() {
            Some(r) => format!("Compaction aborted ({r})"),
            None => "Compaction aborted".to_owned(),
        };
    }
    success_label(row)
}

fn list(row: &Value, key: &str) -> Vec<String> {
    row[key].as_array().map(|a| a.iter().map(|x| x.as_str().unwrap_or("").to_owned()).collect()).unwrap_or_default()
}

/// React `compactionKeptDroppedLine`.
pub fn kept_dropped(row: &Value) -> Option<String> {
    let (kept, dropped) = (list(row, "kept").len(), list(row, "dropped").len());
    (kept + dropped > 0).then(|| format!("kept {kept} · dropped {dropped}"))
}

/// `SystemEventRow.compactTokens`: "14.3k", under 1000 exact.
pub fn compact_tokens(n: f64) -> String {
    if !n.is_finite() {
        return String::new();
    }
    if n.abs() < 1000.0 {
        return format!("{}", n.round() as i64);
    }
    let k = n / 1000.0;
    let v = if k >= 100.0 { k.round() } else { (k * 10.0).round() / 10.0 };
    if v.fract() == 0.0 { format!("{v:.0}k") } else { format!("{v:.1}k") }
}

// Colors of the React tokens (`tailwind.config.js`).
const FAINT: &str = "#8b919a";
const FAINT_80: &str = "#8b919acc";
const FAINT_90: &str = "#8b919ae6";
const MUTED: &str = "#9aa1ab";
const MUTED_90: &str = "#9aa1abe6";
const TXT: &str = "#ececef";
const WARN_90: &str = "#e0a94ee6";
const EDGE_40: &str = "#2c303666";
const ACCENT: &str = "#e0a45a";
const PANEL2_15: &str = "#22262b26";
const EDGE_20: &str = "#2c303633";
/// The underline of the summary toggle, from the bottom of its 16.5 px line: Chrome puts the
/// `underline-offset-2` line 2 px under the baseline (measured on the React reference at 2x).
const UNDERLINE_BOTTOM: f32 = 1.25;

/// `text-ui-11`: 11 px sans at the body line height (1.5).
const UI_11: TextStyle = TextStyle::new(11.0, 400.0).lh(16.5).tracking(MN_TRACKING).family(MN_SANS);
/// `font-mono text-ui-11`.
const MONO_11: TextStyle = TextStyle::new(11.0, 400.0).lh(16.5).tracking(crate::style::MN_TRACKING - 0.0155 * 11.0).family(rune::tok::Family::SystemMono);
/// `font-mono text-ui-11.5 tracking-tight` of the busy footer.
const MONO_115: TextStyle = TextStyle::new(11.5, 400.0).lh(17.25).tracking(-0.2875).family(rune::tok::Family::SystemMono);

/// Lucide `minimize-2`.
static MINIMIZE: Icon = Icon {
    name: "lucide-minimize-2",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 14 10 14 10 20"/><polyline points="20 10 14 10 14 4"/><line x1="14" x2="21" y1="10" y2="3"/><line x1="3" x2="10" y1="21" y2="14"/></g>"#,
};
/// Lucide `triangle-alert` (`AlertTriangle`).
static ALERT: Icon = Icon {
    name: "lucide-triangle-alert",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/></g>"#,
};
/// Lucide `repeat` (`Repeat`).
static REPEAT: Icon = Icon {
    name: "lucide-repeat",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m17 2 4 4-4 4"/><path d="M3 11v-1a4 4 0 0 1 4-4h14"/><path d="m7 22-4-4 4-4"/><path d="M21 13v1a4 4 0 0 1-4 4H3"/></g>"#,
};
/// Lucide `loader-circle` (`Loader2`).
static LOADER: Icon = Icon {
    name: "lucide-loader-circle",
    view: 24.0,
    body: r#"<path d="M21 12a9 9 0 1 1-6.219-8.56" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// `animate-spin`: one turn a second.
fn spinner(size: f32, color: Color, calm: bool) -> El {
    let i = icon(&LOADER, size).key("spin").color(color);
    let i = if calm { i } else { i.looping(LoopSpec::rotation(1.0).fps(rune::AnimRate::DEFAULT_ICON_FPS)) };
    el().size(size, size).child(i)
}

fn mn_view<S: TimelineHost>(s: &S, c: &Compaction) -> El {
    match shown(c) {
        Shown::Progress => progress(s),
        Shown::Compacting(t) => {
            // The pill shows while the turn runs (`compactingStatus`).
            if s.active_session_id().is_some_and(|id| s.is_session_live(id)) { compacting_pill(s, &t) } else { el().key("compacting-done") }
        }
        Shown::Row(row) => receipt(s, c, &row),
    }
}

/// The React progress row of Compact now: the collapsed `thinking` item ("Thinking", the
/// FoldHeader title) and the busy footer "Still working…".
fn progress<S: TimelineHost>(s: &S) -> El {
    let head = row().key("thinking").py(mn_rem(0.125)).center_y().child(text("Thinking").font(MN_FOLD).color(mn_color(MUTED_90)));
    let footer = row()
        .key("busy")
        // `mt-1` under the activity fold, which keeps about 5 px of its own room below.
        .mt(mn_rem(0.25) + 5.0)
        .py(mn_rem(0.25))
        .pl(mn_rem(0.125))
        .gap(mn_rem(0.375))
        .center_y()
        .child(spinner(12.0, mn_color(MUTED), s.reduced_motion()))
        .child(text("Still working…").font(MONO_115).color(mn_color(MUTED)).single_line());
    col().key("compact-progress").w_full().child(head).child(footer)
}

/// The React compacting pill: `rounded-full bg-panel2/15 border border-edge/20 text-ui-11
/// text-faint`, a spinning `Loader2` in the accent color.
fn compacting_pill<S: TimelineHost>(s: &S, label: &str) -> El {
    row()
        .key("compacting")
        .my(mn_rem(0.25))
        .px(mn_rem(0.75))
        .py(mn_rem(0.25))
        .gap(mn_rem(0.375))
        .center_y()
        .radius(999.0)
        .fill(mn_color(PANEL2_15))
        .border(1.0, mn_color(EDGE_20))
        .child(spinner(11.0, mn_color(ACCENT), s.reduced_motion()))
        .child(text(label.to_owned()).font(UI_11).color(mn_color(FAINT)).single_line())
}

/// React `CompactionReceipt` in a `SystemEventRow`: a rule on each side, the icon, the label
/// with its detail, and "View summary" when it has a summary.
fn receipt<S: TimelineHost>(s: &S, c: &Compaction, row_v: &Value) -> El {
    let aborted = row_v["aborted"] == true;
    let tone = mn_color(if aborted { WARN_90 } else { FAINT });
    let before = row_v["before_tokens"].as_f64().unwrap_or(0.0);
    let after = row_v["after_tokens"].as_f64().unwrap_or(0.0);
    let shrank = !aborted && before > 0.0 && after >= 0.0;
    let counts = if aborted { None } else { kept_dropped(row_v) };
    let handles = list(row_v, "handles");
    let story = list(row_v, "story");
    let has_summary = counts.is_some() || !handles.is_empty() || !story.is_empty();
    let key = Piece::Quiet.key(&c.id);
    let open = has_summary && s.expanded().contains(&key);
    let rule = |k: &'static str| el().key(k).h(1.0).grow(1.0).fill(mn_color(EDGE_40));
    let mut words = row().key("label").min_w(0.0).shrink().child(text(row_label(row_v)).font(UI_11).color(tone).single_line());
    if shrank {
        words = words.child(text(format!(" · {} to {} tokens", compact_tokens(before), compact_tokens(after))).font(UI_11).color(mn_color(FAINT_80)).single_line());
    }
    let mut line = row()
        .key("status")
        .w_full()
        .gap(mn_rem(0.5))
        .center_y()
        .role("status")
        .child(rule("start"))
        .child(el().size(12.0, 12.0).child(icon(if aborted { &ALERT } else { &MINIMIZE }, 12.0).color(tone)))
        .child(words);
    if has_summary {
        let id = key.clone();
        let toggle = text(if open { "Hide summary" } else { "View summary" })
            .font(UI_11)
            .color(mn_color(MUTED))
            .group_color(mn_color(TXT));
        line = line.child(
            row()
                .key("more")
                .role("button")
                .label(if open { "Hide summary" } else { "View summary" })
                .expanded(open)
                .cursor(Cursor::Pointer)
                .hover_group_focus()
                .on_press(move |s: &mut S, tx: &mut Tx| {
                    crate::disclosure::flip_in_place(s, tx, &id, &id);
                })
                // React `hover:underline underline-offset-2`: a 1 px line under the text while
                // the pointer is on the toggle.
                .child(el().child(toggle).child(
                    el().key("underline")
                        .pin(Some(0.0), None, Some(0.0), Some(UNDERLINE_BOTTOM))
                        .h(1.0)
                        .fill(mn_color(TXT))
                        .a11y_hidden()
                        .group_opacity(0.0, 1.0),
                )),
        );
    }
    let line = line.child(rule("end"));
    let mut out = col().key("compaction-event").w_full().my(mn_rem(0.5)).gap(mn_rem(0.25)).transition(Transition::none()).child(line);
    if open {
        let mut body = col().key("compaction-summary").gap(mn_rem(0.25));
        if let Some(c) = counts {
            body = body.child(text(c).font(MONO_11).color(mn_color(FAINT)).wrap_anywhere());
        }
        if !handles.is_empty() {
            body = body.child(text(handles.join(" · ")).font(MONO_11).color(mn_color(FAINT_90)).wrap_anywhere());
        }
        for l in story {
            body = body.child(text(l).font(MONO_11).color(mn_color(FAINT)).wrap_anywhere());
        }
        out = out.child(row().w_full().child(el().grow(1.0)).child(body.w_frac(0.85)).child(el().grow(1.0)));
    }
    out
}

/// React `shortPilotModelLabel`: the model part of a pilot spec, its last path part, at most
/// 28 characters.
pub fn short_model_label(spec: &str) -> String {
    let model = spec.split_once(':').map_or(spec, |(_, m)| m);
    let leaf = model.rsplit('/').next().filter(|l| !l.is_empty()).unwrap_or(model);
    if leaf.chars().count() > 28 { format!("{}\u{2026}", leaf.chars().take(26).collect::<String>()) } else { leaf.to_owned() }
}

/// The pilot spec of `m` (`provider:model`), as the backend stores it on a prompt.
fn spec(m: &opencode_kit::model::ModelRef) -> String {
    if m.provider.is_empty() { m.id.clone() } else { m.key() }
}

/// React `TranscriptList` `model_switch` in a `SystemEventRow`: the prompt below it runs on
/// another model than the prompt before it.
pub fn model_switch<S: TimelineHost>(s: &S, to: &opencode_kit::model::ModelRef, from: Option<&opencode_kit::model::ModelRef>, run: Run) -> El {
    let (over, under) = space(s, run);
    let lift = if run.over == Over::Own { 4.0 } else { 0.0 };
    let (from, to) = (from.map(spec).unwrap_or_default(), spec(to));
    let tone = mn_color(FAINT);
    let rule = |k: &'static str| el().key(k).h(1.0).grow(1.0).fill(mn_color(EDGE_40));
    let words = row()
        .key("label")
        .min_w(0.0)
        .shrink()
        .child(text("Model switched").font(UI_11).color(tone).single_line())
        .child(text(format!(" \u{b7} {} to {}", short_model_label(&from), short_model_label(&to))).font(UI_11).color(mn_color(FAINT_80)).single_line());
    let line = row()
        .key("status")
        .w_full()
        .gap(mn_rem(0.5))
        .center_y()
        .role("status")
        .help(format!("{from} \u{2192} {to}"))
        .child(rule("start"))
        .child(el().size(12.0, 12.0).child(icon(&REPEAT, 12.0).color(tone)))
        .child(words)
        .child(rule("end"));
    let event = col().key("model-switch-event").w_full().my(mn_rem(0.5)).transition(Transition::none()).child(line);
    col().w_full().pt((over - lift).max(0.0)).pb(under).child(event)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn labels_follow_react() {
        assert_eq!(row_label(&json!({"before_tokens": 1, "after_tokens": 0})), "Context compacted");
        assert_eq!(row_label(&json!({"mode": "tool_result_aging", "aged_results": 1})), "Aged 1 old tool result");
        assert_eq!(row_label(&json!({"mode": "tool_result_aging", "aged_results": 4})), "Aged 4 old tool results");
        assert_eq!(row_label(&json!({"mode": "tool_result_aging"})), "Trimmed earlier reasoning");
        assert_eq!(row_label(&json!({"aborted": true, "message": "Compaction summary rejected: history unchanged"})), "Compaction summary rejected: history unchanged");
        assert_eq!(row_label(&json!({"aborted": true, "reason": "x"})), "Compaction aborted (x)");
        assert_eq!(row_label(&json!({"aborted": true})), "Compaction aborted");
    }

    #[test]
    fn model_labels_follow_react() {
        assert_eq!(short_model_label("anthropic:claude-opus-5-5"), "claude-opus-5-5");
        assert_eq!(short_model_label("openrouter:deepseek/deepseek-v4.1-flash"), "deepseek-v4.1-flash");
        assert_eq!(short_model_label("local:abcdefghijklmnopqrstuvwxyz0123"), "abcdefghijklmnopqrstuvwxyz\u{2026}");
        assert_eq!(short_model_label("bare-model"), "bare-model");
    }

    #[test]
    fn tokens_and_title() {
        assert_eq!(compact_tokens(162400.0), "162k");
        assert_eq!(compact_tokens(41200.0), "41.2k");
        assert_eq!(compact_tokens(14000.0), "14k");
        assert_eq!(compact_tokens(999.0), "999");
        assert_eq!(kept_dropped(&json!({"kept": ["a"], "dropped": []})).as_deref(), Some("kept 1 · dropped 0"));
        assert_eq!(kept_dropped(&json!({})), None);
    }

    #[test]
    fn shown_reads_the_wire_forms() {
        let mut c = Compaction { summary: r#"{"compacting":"Summarizing chat context"}"#.into(), ..Default::default() };
        assert_eq!(shown(&c), Shown::Compacting("Summarizing chat context".into()));
        c.summary = r#"{"manual":true}"#.into();
        assert_eq!(shown(&c), Shown::Progress);
        c.status = CompactionStatus::Failed;
        c.error = Some(("marionette".into(), r#"{"message":"m","aborted":true}"#.into()));
        assert_eq!(shown(&c), Shown::Row(json!({"message": "m", "aborted": true})));
    }
}
