//! Timeline-specific Markdown, reasoning disclosure, and stopped-turn helpers.
//!
//! Shared pure UI tokens, typography, layout metrics, Markdown styling, Find marks, and spinners
//! live in [`opencode_ui::style`] and are re-exported here for compatibility.

use std::hash::{Hash, Hasher};
use std::ops::Range;

use rune::{Color, El, TextStyle, Tx, col, el, icon, row, text};
use rune_kit::{Markdown, MarkdownStyle};
use rune_theme_opencode::icons as ic;

use crate::TimelineHost;
use crate::focus::FocusExt;
use crate::palette::Pal;

pub use opencode_ui::style::*;

// ---------------------------------------------------------------------------------------------
// Marionette look. The items below shadow the items of the same name in `opencode_ui::style`,
// so each caller in this crate draws the Marionette timeline. The values come from the React
// app (computed styles at a 1280 px window).

/// React `html { font-size }` at the 1280 px reference width, before the first layout.
const MN_REM_REFERENCE: f32 = 15.036;

thread_local! {
    /// React `html { font-size }` at the current window width. [`sync_root_font`] sets it.
    static MN_ROOT: std::cell::Cell<f32> = const { std::cell::Cell::new(MN_REM_REFERENCE) };
}

/// React `html { font-size }` at window width `width`: `clamp(11.5px, 0.62vw + 7.1px, 16px)`
/// (the same formula as `marionette_ui::tokens::root_font_at`).
pub fn mn_root_font_at(width: f32) -> f32 {
    (0.0062 * width + 7.1).clamp(11.5, 16.0)
}

/// Reads the window width from the app's full-width `body` row (the last layout) and sets the
/// root font size. This crate has no `marionette-ui` dependency, so it reads the width itself.
pub fn sync_root_font() {
    let width = rune::memo::window_layout_with("body", |r| (r[2] * 4.0).round() as i32)
        .or_else(|| rune::memo::layout_with("body", |r| (r[2] * 4.0).round() as i32));
    if let Some(w) = width.filter(|&w| w > 0) {
        MN_ROOT.with(|c| c.set(mn_root_font_at(w as f32 / 4.0)));
    }
}

/// The root font size of a test.
#[cfg(test)]
pub fn set_root_font(px: f32) {
    MN_ROOT.with(|c| c.set(px));
}

/// `n` rem at the current window width (`marionette_ui::tokens::rem`).
pub fn mn_rem(n: f32) -> f32 {
    n * MN_ROOT.with(std::cell::Cell::get)
}

/// The sans family of the React app (`marionette_ui::tokens::SANS`).
pub const MN_SANS: rune::tok::Family = rune::tok::Family::Named("System Font, -apple-system, Inter");
/// The letter spacing of the React app: `0.005em` of the 12.2 px body.
pub const MN_TRACKING: f32 = 0.061;
/// The widest reading column: `max-w-3xl` (48 rem) less `px-6` on each side, 45 rem
/// (spec: 605.2 at 1024, 676.6 at 1280, 720 at 1680).
pub fn mn_column_max() -> f32 {
    mn_rem(45.0)
}
/// The reading column of this frame (`TimelineHost::content_width`): narrower than
/// [`mn_column_max`] when the chat pane is narrow.
pub fn mn_column_w() -> f32 {
    content_w()
}
/// The reply's words: `max-w-[95%]` of the column less `pr-14` (3.5 rem). At the widest column
/// that is 39.25 rem (527.9, 590.2, 628 in the spec), with the board open at 1280 it is 354.5.
pub fn mn_prose_w() -> f32 {
    (0.95 * mn_column_w() - mn_rem(3.5)).max(0.0)
}

thread_local! {
    /// The room the column keeps on its right for the panel bar pill this frame
    /// (`TimelineHost::column_end_pad`).
    static MN_END_PAD: std::cell::Cell<f32> = const { std::cell::Cell::new(0.0) };
}
/// Sets [`mn_end_pad`] for the frame.
pub fn set_mn_end_pad(pad: f32) {
    MN_END_PAD.with(|c| c.set(pad.max(0.0)));
}
/// The room the column keeps on its right for the panel bar pill (`dockClearancePad` less the
/// base padding).
pub fn mn_end_pad() -> f32 {
    MN_END_PAD.with(std::cell::Cell::get)
}
/// The space between blocks of a reply (`.prose` `margin: 0.5rem 0`).
pub fn mn_block_gap() -> f32 {
    mn_rem(0.5)
}

/// A color from a `#rrggbb` or `#rrggbbaa` literal of the React spec.
pub fn mn_color(hex: &str) -> Color {
    rune::color::hex(hex).unwrap_or(Color::WHITE)
}

/// Reply prose: 0.8125 rem (`marionette_ui::tokens::body_size()`), line height 1.7.
pub fn mn_prose() -> TextStyle {
    let size = mn_rem(0.8125);
    TextStyle::new(size, 400.0).lh(size * 1.7).tracking(size * 0.005).family(MN_SANS)
}
/// Code blocks: `ui-monospace` 0.719 rem, line height 1.55 (`pre code`: 10.81 at 1280).
/// Rune draws SF Mono about 0.0175 em a glyph wider than Chrome draws `ui-monospace` (measured:
/// 0.19 px at 10.81 px), so the tracking takes that back to give the React line width.
pub fn mn_code() -> TextStyle {
    let size = mn_rem(0.719);
    TextStyle::new(size, 400.0).lh(size * 1.55).tracking(MN_TRACKING - size * 0.0175).family(rune::tok::Family::SystemMono)
}
/// The prompt bubble: 13 px, line height 21.125 (px in React at each width).
pub const MN_BUBBLE: TextStyle = TextStyle::new(13.0, 400.0).lh(21.125).tracking(MN_TRACKING).family(MN_SANS);
/// The bubble's sides: `px` 0.75 rem.
pub fn mn_bubble_pad_x() -> f32 {
    mn_rem(0.75)
}
/// The bubble's wrapper: `max-w-[85%]` of the column.
pub fn mn_bubble_wrap_max() -> f32 {
    0.85 * mn_column_w()
}
/// The bubble at its widest: the wrapper less its `pr-1` (0.25 rem).
pub fn mn_bubble_max() -> f32 {
    (mn_bubble_wrap_max() - mn_rem(0.25)).max(0.0)
}
/// The bubble's top and bottom: `py` 0.25 rem.
pub fn mn_bubble_pad_y() -> f32 {
    mn_rem(0.25)
}
/// The bubble's corners: 0.75 rem.
pub fn mn_bubble_radius() -> f32 {
    mn_rem(0.75)
}

/// The "Worked for" time of a settled turn, in ms (React `turn_duration` row, `turnSpanMs`): the larger
/// of `activityWorkDurationMs` (the recorded time of each thought) and `turnSpanMs` (from the
/// prompt, `started`, to the end of the reply). A loaded reply is `completed` at the end of its
/// last row (`marionette_wire::messages_page`), and a live reply at `assistant_done`.
/// `None` when `messages` has no assistant step. The caller shows at least 1 s, as React does.
pub fn worked_ms(messages: &[opencode_kit::model::Message], started: Option<i64>) -> Option<i64> {
    let mut total: Option<i64> = None;
    let mut done: Option<i64> = None;
    for m in messages {
        if let opencode_kit::model::Message::Assistant(a) = m {
            let sum = total.get_or_insert(0);
            for part in a.parts.iter() {
                if let opencode_kit::model::Part::Reasoning { started, completed, .. } = part
                    && let Some(end) = completed.get()
                {
                    *sum += (end - started).max(0);
                }
            }
            if let Some(end) = a.completed.get() {
                done = Some(done.map_or(end, |d: i64| d.max(end)));
            }
        }
    }
    let span = match (started, done) {
        (Some(from), Some(to)) if from > 0 && to > from => Some(to - from),
        _ => None,
    };
    total.map(|t| span.map_or(t, |sp| sp.max(t)))
}

/// The label of a React `FoldHeader` ("Explored" / "1 file"): 12/18, the verb in `text-muted/90`,
/// the rest in `text-faint/60`, 0.25 rem apart.
pub const MN_FOLD: TextStyle = TextStyle::new(12.0, 400.0).lh(18.0).tracking(MN_TRACKING).family(MN_SANS);


/// The words of a React `FoldHeader` (`splitFoldLabel`): the verb in `text-muted/90`
/// (`group-hover/fold:text-txt/90`), then the rest in `text-faint/60`
/// (`group-hover/fold:text-faint/80`), one space apart.
pub fn mn_fold_words(lead: &str, rest: &str) -> El {
    let mut r = row()
        .key("worked")
        .gap(mn_rem(0.25))
        .center_y()
        .min_w(0.0)
        .child(text(lead.to_owned()).key("lead").font(MN_FOLD).color(mn_color("#9aa1abe6")).group_color(mn_color("#ececefe6")));
    if !rest.is_empty() {
        r = r.child(text(rest.to_owned()).key("rest").font(MN_FOLD).color(mn_color("#8b919a99")).group_color(mn_color("#8b919acc")).single_line().truncate());
    }
    r
}

/// The running time beside a live verb, in digits of one width.
pub fn mn_fold_time(time: &str) -> El {
    text(time.to_owned()).key("time").font(MN_FOLD.features("\"tnum\"")).color(mn_color("#8b919a99")).group_color(mn_color("#8b919acc")).single_line()
}

/// Lucide `chevron-down` (React `FoldHeader`, 11 px, `text-faint/55`).
pub static MN_CHEVRON_DOWN: rune::Icon = rune::Icon {
    name: "lucide-chevron-down",
    view: 24.0,
    body: r#"<path d="m6 9 6 6 6-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
/// Lucide `chevron-right`: the React fold chevron while shut (`-rotate-90` of `chevron-down`).
pub static MN_CHEVRON_RIGHT: rune::Icon = rune::Icon {
    name: "lucide-chevron-right",
    view: 24.0,
    body: r#"<path d="m9 18 6-6-6-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// The chevron of the React `FoldHeader`: 11 px, `text-faint/55`, down while open. Owner change: it
/// shows always, as in Claude Code (React: only under the pointer).
pub fn mn_fold_chevron(open: bool) -> El {
    let glyph = if open { &MN_CHEVRON_DOWN } else { &MN_CHEVRON_RIGHT };
    el().key("chevron").size(11.0, 11.0).child(icon(glyph, 11.0).color(mn_color("#8b919a8c")))
}

/// The React row label of a tool (`toolRowLabel`), from the OpenCode name that the wire gives
/// (`marionette_wire::tool_name`). The wire keeps no other kind, so `list` reads "List Dir".
pub fn mn_tool_label(name: &str) -> String {
    let known = match name {
        "read" => "Read",
        "list" => "List Dir",
        "grep" => "Search Files",
        "glob" => "Glob",
        "bash" => "Run",
        "edit" => "Edit",
        "write" => "Write",
        "webfetch" => "Fetch",
        "websearch" => "Web Search",
        "todowrite" => "Todo",
        _ => "",
    };
    if !known.is_empty() {
        return known.to_owned();
    }
    let words: Vec<String> = name
        .split(['_', '-'])
        .filter(|w| !w.is_empty())
        .map(|w| {
            let mut c = w.chars();
            c.next().map(|f| f.to_uppercase().collect::<String>() + c.as_str()).unwrap_or_default()
        })
        .collect();
    if words.is_empty() { "Tool".to_owned() } else { words.join(" ") }
}

/// The main argument of a tool call: the Marionette `goal`, which the wire puts in a named field.
pub fn mn_tool_goal(input: &serde_json::Value) -> String {
    ["filePath", "path", "pattern", "command", "url", "query", "description"]
        .iter()
        .find_map(|k| input[*k].as_str().filter(|v| !v.is_empty()))
        .unwrap_or("")
        .to_owned()
}

/// The verb of a settled tool row (React `toolVerb(kind, false)`), on the Marionette kind of the
/// OpenCode tool `name` that the wire gives.
pub fn mn_tool_verb(name: &str) -> String {
    let k = crate::turns::work::react_kind(name);
    let past = match k.as_str() {
        "read_file" | "read" => "Read",
        "write_file" => "Wrote",
        "edit_file" | "apply_hashline" | "hash_edit" => "Edited",
        "grep" => "Grepped",
        "search" => "Searched",
        "glob" => "Listed files",
        "run_command" | "run_command_batch" | "run_terminal" | "execute" | "shell" => "Ran",
        "query_wiki" | "wiki" => "Queried wiki",
        "web_fetch" | "fetch" => "Fetched",
        "codegraph_search" | "codegraph_context" | "codegraph" => "Queried graph",
        "call_mcp" | "mcp" => "Called",
        "view_image" => "Viewed",
        "open_project" => "Opened",
        "delete" => "Deleted",
        "move" => "Moved",
        _ => "",
    };
    if !past.is_empty() {
        return past.to_owned();
    }
    // A run_* tool names its verb: "run_swarm" is "Ran swarm".
    if let Some(rest) = k.strip_prefix("run_") {
        return format!("Ran {}", rest.replace('_', " "));
    }
    react_row_label(&k)
}

/// React `toolRowLabel` on a normalized kind.
pub(crate) fn react_row_label(k: &str) -> String {
    let known = match k {
        "read_file" | "read" => "Read",
        "write_file" => "Write",
        "edit_file" | "apply_hashline" | "hash_edit" => "Edit",
        "grep" => "Grep",
        "search" => "Search",
        "glob" => "Glob",
        "run_command" | "run_terminal" | "execute" | "shell" => "Run",
        "query_wiki" | "wiki" => "Query wiki",
        "web_fetch" | "fetch" => "Fetch",
        "codegraph_search" | "codegraph_context" | "codegraph" => "Query",
        "call_mcp" | "mcp" | "get_mcp_tools" | "list_mcp_resources" | "read_mcp_resource" | "mcp_auth" => "MCP",
        "view_image" => "View",
        "open_project" => "Open",
        "relocate_session" => "Relocate",
        "delete" => "Delete",
        "move" => "Move",
        _ => "",
    };
    if !known.is_empty() {
        return known.to_owned();
    }
    if k.is_empty() {
        return "Tool".to_owned();
    }
    // `replace(/\b\w/g, upper)`: each word starts with a capital.
    k.split('_')
        .map(|w| {
            let mut c = w.chars();
            c.next().map(|f| f.to_uppercase().collect::<String>() + c.as_str()).unwrap_or_default()
        })
        .collect::<Vec<_>>()
        .join(" ")
}

/// The goal color of a tool row: `text-faint/60`.
pub fn mn_goal_color() -> Color {
    mn_color("#8b919a99")
}

/// React `shortenGoal(goal, max, kind)`: a goal with a space is a command, shown from its start
/// without a leading `cd <dir> &&`. An address stays whole. Any other goal is a path, shown by its
/// last part, and a file can have a space in its folder.
pub fn mn_shorten_goal(goal: &str, max: usize, kind: &str) -> String {
    let g = goal.split_whitespace().collect::<Vec<_>>().join(" ");
    if g.is_empty() {
        return g;
    }
    let file = matches!(kind, "read_file" | "write_file" | "edit_file" | "hash_edit" | "view_image" | "delete" | "move");
    let address = g.split_once("://").is_some_and(|(s, _)| s.starts_with(|c: char| c.is_ascii_alphabetic()) && s.chars().all(|c| c.is_ascii_alphanumeric() || "+.-".contains(c)));
    let command = matches!(kind, "run_command" | "run_command_batch" | "run_terminal");
    // A search text is no path, also with a slash in it.
    let query = matches!(kind, "search_files" | "web_search" | "search_codegraph" | "codegraph_search" | "search_state" | "search_archive" | "search_tools" | "search_wiki" | "query_wiki" | "wiki");
    let shown = if query {
        g
    } else if !file && (command || g.contains(' ') || address) {
        let rest = command_title::strip_leading_cd(&g);
        if rest.is_empty() { g.clone() } else { rest.to_owned() }
    } else {
        g.trim_end_matches(['/', '\\']).rsplit(['/', '\\']).next().filter(|t| !t.is_empty()).unwrap_or(&g).to_owned()
    };
    command_title::cut_text(&shown, max)
}

/// One tool row of an open React `ActivityGroup` (`ActionCard`): `text-ui-12`, the verb in
/// `text-muted/85` (`group-hover:text-txt/90`), then the goal (`text-faint/60`), 0.25 rem apart,
/// then a chevron-right (11 px, `text-faint/50`) that shows under the pointer. The row is
/// `py-px`. A command row also holds the hidden "Run" button (`text-ui-10`, `py-0.5`, a border),
/// which makes it 22.8 px tall, where another row is 20 px (probed on the React page).
/// `counts`: the "+N -M" of an edit (`EditDiffCounts`), before the chevron. `run`: the Run
/// button of a command, at the right end, then `facts` ("12ms · exit 0"), which show under the
/// pointer. `same`: this many equal failures share the row ("×2"). `end`: a failed call has a red dot and verb, a refused one a gray dot and verb.
#[allow(clippy::too_many_arguments)]
pub fn mn_tool_row(key: String, name: &str, verb: &str, same: usize, end: crate::mn::tool_card::End, goal: Option<El>, counts: Option<El>, open: bool, facts: Option<String>, run: Option<El>) -> El {
    use crate::mn::tool_card::{End, dot};
    // `text-risk/80`, `text-faint/70`, or `text-muted/85 group-hover:text-txt/90`.
    let (ink, hover) = match end {
        End::Failed => ("#e0796bcc", "#e0796bcc"),
        End::Skipped => ("#8b919ab3", "#8b919ab3"),
        End::Plain => ("#9aa1abd9", "#ececefe6"),
    };
    let tail = run.is_some() || facts.is_some();
    let command = matches!(crate::turns::work::react_kind(name).as_str(), "run_command" | "run_ipython" | "shell" | "bash" | "execute");
    row()
        .key(key)
        .w_full()
        .py(1.0)
        .min_h(if command { 22.8 } else { 20.0 })
        .gap(mn_rem(0.25))
        .center_y()
        .min_w(0.0)
        // `group-hover` only: keyboard focus on the goal does not light the row.
        .hover_group_pointer()
        .children(dot(end))
        .child(text(verb.to_owned()).key("verb").font(MN_FOLD).color(mn_color(ink)).group_color(mn_color(hover)).single_line())
        // `text-faint/55 tabular-nums`.
        .children((same > 1).then(|| text(format!("\u{d7}{same}")).key("same").font(MN_FOLD).color(mn_color("#8b919a8c")).single_line().help(format!("{same} identical failures"))))
        .children(goal)
        .children(counts)
        .child(el().key("chevron").size(11.0, 11.0).child(icon(if open { &MN_CHEVRON_DOWN } else { &MN_CHEVRON_RIGHT }, 11.0).color(mn_color("#8b919a80"))))
        .children(tail.then(|| {
            row().key("run-slot").grow(1.0).min_w(0.0).gap(mn_rem(0.5)).center_y().child(rune::spacer()).children(run).children(facts.map(|f| {
                text(f).key("facts").font(TextStyle::new(10.0, 400.0).lh(15.0).tracking(MN_TRACKING).family(MN_SANS).features("'tnum' 1")).color(mn_color("#8b919a80")).single_line().group_opacity(0.0, 1.0)
            }))
        }))
}

/// The plain goal of a tool row.
pub fn mn_goal_text(shown: String) -> El {
    text(shown).key("goal").font(MN_FOLD).color(mn_goal_color()).single_line().truncate()
}

/// Lucide `copy`, from the React SVG in `ref-spec.json`.
pub static MN_COPY: rune::Icon = rune::Icon {
    name: "lucide-copy",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/></g>"#,
};
/// Lucide `pencil`, from the React SVG in `ref-spec.json`.
pub static MN_PENCIL: rune::Icon = rune::Icon {
    name: "lucide-pencil",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z"/><path d="m15 5 4 4"/></g>"#,
};
/// Lucide `refresh-cw` (React "Regenerate response", 13 px).
/// lucide `play`, filled.
pub static MN_PLAY: rune::Icon = rune::Icon {
    name: "lucide-play",
    view: 24.0,
    body: r#"<polygon points="6 3 20 12 6 21 6 3" fill="currentColor" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

pub static MN_REFRESH: rune::Icon = rune::Icon {
    name: "lucide-refresh-cw",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/></g>"#,
};
/// Lucide `check`, shown for a moment after a copy.
pub static MN_CHECK: rune::Icon = rune::Icon {
    name: "lucide-check",
    view: 24.0,
    body: r#"<path d="M20 6 9 17l-5-5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
/// Message action buttons: `p-1 rounded-[0.25rem] text-faint`, a 1 px clear border.
pub fn mn_action_radius() -> f32 {
    mn_rem(0.25)
}

/// One message action button of the React transcript ("Copy message", "Edit message"):
/// `size` square, `glyph` at `icon_px`, `text-faint`, `hover:bg-panel2 hover:text-txt`.
pub fn mn_action(p: &Pal, key: &str, label: &'static str, glyph: &'static rune::Icon, size: f32, icon_px: f32) -> El {
    row()
        .key(key.to_owned())
        .role("button")
        .label(label)
        .help(label)
        .help_above()
        .size(size, size)
        .center()
        .radius(mn_action_radius())
        .focus_default(p)
        .hover(mn_color("#22262b"))
        .press(p.pressed)
        .hover_motion(HOVER_FADE, HOVER_FADE)
        .child(icon(glyph, icon_px).color(mn_color("#8b919a")))
}

/// A "Copy message" button: copies `body`, then shows a check while `copied` holds `key`.
pub fn mn_copy_action<S: TimelineHost>(p: &Pal, key: String, body: &str, size: f32, icon_px: f32, copied: &[String]) -> El {
    let done = copied.contains(&key);
    let body = body.to_owned();
    let label = if done { opencode_i18n::t!("ui.message.copied") } else { "Copy message" };
    mn_action(p, "copy", label, if done { &MN_CHECK } else { &MN_COPY }, size, icon_px)
        .help_open(done)
        .on_press(move |s: &mut S, tx: &mut Tx| {
            tx.copy(body.clone());
            crate::copied::mark_copied(s, key.clone(), tx);
        })
}

/// The built-in highlighter, with one change for the React (highlight.js) look: a macro call
/// `name!` is one `Type` span (orange `#ffa657`, hljs `built_in`), not a function and an operator.
pub fn mn_highlight(lang: Option<&str>, code: &str) -> Vec<rune_kit::syntax::Highlight> {
    use rune_kit::syntax::{Paint, Syntax};
    let spans = rune_kit::syntax::Highlighter::builtin().highlight(lang, code);
    let mut out: Vec<rune_kit::syntax::Highlight> = Vec::with_capacity(spans.len());
    let mut i = 0;
    while i < spans.len() {
        let (r, paint) = spans[i].clone();
        let bang = spans.get(i + 1).filter(|(n, _)| n.start == r.end && code.get(n.clone()) == Some("!"));
        if matches!(paint, Paint::Kind(Syntax::Function)) && let Some((n, _)) = bang {
            out.push((r.start..n.end, Paint::Kind(Syntax::Type)));
            i += 2;
        } else {
            out.push((r, paint));
            i += 1;
        }
    }
    let mut out = color_builtins(lang, code, out);
    // highlight.js gives a class name the color of a function (`title.class`), Python's word
    // operators and the JSON literals the one of a keyword.
    let lang = lang.unwrap_or_default().to_ascii_lowercase();
    let classes = matches!(lang.as_str(), "python" | "py" | "javascript" | "js" | "jsx" | "typescript" | "ts" | "tsx");
    for (r, paint) in &mut out {
        let word = &code[r.clone()];
        let known = crate::builtins::PYTHON.binary_search(&word).is_ok();
        if classes && matches!(paint, Paint::Kind(Syntax::Type)) && !known && word.starts_with(|c: char| c.is_ascii_uppercase()) {
            *paint = Paint::Kind(Syntax::Function);
        } else if matches!(lang.as_str(), "python" | "py") && matches!(word.trim(), "not" | "and" | "or" | "in" | "is")
            || matches!(lang.as_str(), "json" | "jsonc") && matches!(word, "true" | "false" | "null")
        {
            *paint = Paint::Kind(Syntax::Keyword);
        }
    }
    out
}

/// Gives the names that highlight.js knows as built-in their color (`Type`), over the kind that
/// this highlighter gave them. A name in a text or a comment, after a dot or in a longer word
/// (`list-files`) is no built-in.
fn color_builtins(lang: Option<&str>, code: &str, spans: Vec<rune_kit::syntax::Highlight>) -> Vec<rune_kit::syntax::Highlight> {
    use crate::builtins;
    use rune_kit::syntax::{Paint, Syntax};
    let (names, shell) = match lang.unwrap_or_default().to_ascii_lowercase().as_str() {
        "python" | "py" | "python3" => (builtins::PYTHON, false),
        "bash" | "sh" | "shell" | "zsh" => (builtins::SHELL, true),
        "javascript" | "js" | "jsx" | "typescript" | "ts" | "tsx" | "mjs" | "cjs" => (builtins::SCRIPT, false),
        "go" | "golang" => (builtins::GO, false),
        _ => return spans,
    };
    let bytes = code.as_bytes();
    let word = |b: u8| b.is_ascii_alphanumeric() || b == b'_';
    let joined = |b: Option<&u8>| b.is_some_and(|&b| b == b'.' || shell && matches!(b, b'-' | b'/' | b'$' | b'='));
    let mut found: Vec<Range<usize>> = Vec::new();
    let mut i = 0;
    while i < bytes.len() {
        if !word(bytes[i]) {
            i += 1;
            continue;
        }
        let start = i;
        while i < bytes.len() && word(bytes[i]) {
            i += 1;
        }
        let before = start.checked_sub(1).and_then(|b| bytes.get(b));
        let after = bytes.get(i).filter(|&&b| shell && b != b'.');
        if names.binary_search(&&code[start..i]).is_ok() && !joined(before) && !joined(after) {
            found.push(start..i);
        }
    }
    // highlight.js colors no other command (`grep`).
    let spans: Vec<_> = spans.into_iter().filter(|(_, p)| !(shell && matches!(p, Paint::Kind(Syntax::Function)))).collect();
    let quoted = |r: &Range<usize>| spans.iter().any(|(s, p)| s.start < r.end && r.start < s.end && matches!(p, Paint::Kind(Syntax::String | Syntax::Comment | Syntax::Keyword)));
    found.retain(|r| !quoted(r));
    let mut out = Vec::with_capacity(spans.len() + found.len());
    for (span, paint) in spans {
        // The part of a span on each side of a name keeps its kind.
        let mut at = span.start;
        for r in found.iter().filter(|r| r.start < span.end && span.start < r.end) {
            if at < r.start {
                out.push((at..r.start, paint.clone()));
            }
            at = at.max(r.end);
        }
        if at < span.end {
            out.push((at..span.end, paint));
        }
    }
    out.extend(found.into_iter().map(|r| (r, Paint::Kind(Syntax::Type))));
    out.sort_by_key(|(r, _)| r.start);
    out
}

#[cfg(test)]
mod mn_highlight_tests {
    use rune_kit::syntax::{Paint, Syntax};

    fn kind_of(code: &str, word: &str) -> Option<Paint> {
        kind_in("rust", code, word)
    }

    fn kind_in(lang: &str, code: &str, word: &str) -> Option<Paint> {
        let at = code.find(word)?;
        super::mn_highlight(Some(lang), code).into_iter().find(|(r, _)| *r == (at..at + word.len())).map(|(_, p)| p)
    }

    #[test]
    fn built_in_names_have_their_own_color() {
        let is = |lang, code, word| matches!(kind_in(lang, code, word), Some(Paint::Kind(Syntax::Type)));
        assert!(is("python", "def run():\n    print(len(x))\n", "print"));
        assert!(is("python", "def run():\n    print(len(x))\n", "len"));
        assert!(!is("python", "file.print(1)", "print"));
        assert!(!is("python", "s = 'print it'", "print"));
        assert!(is("bash", "cd /tmp && ls -la", "ls"));
        assert!(is("bash", "echo hi", "echo"));
        assert!(!is("bash", "run --echo x", "echo"));
        assert!(!is("bash", "cat ./ls-files", "ls"));
        assert!(is("ts", "const n = parseInt('1')", "parseInt"));
        assert!(kind_in("bash", "ls | grep x", "grep").is_none());
        assert!(matches!(kind_in("python", "class Foo(Base): pass", "Foo"), Some(Paint::Kind(Syntax::Function))));
        assert!(matches!(kind_in("json", "{\"a\": true}", "true"), Some(Paint::Kind(Syntax::Keyword))));
        for (code, lang) in [("cd /tmp && ls | wc -l # count", "bash"), ("print(sum(map(int, open(p))))", "python")] {
            let spans = super::mn_highlight(Some(lang), code);
            assert!(spans.windows(2).all(|w| w[0].0.end <= w[1].0.start), "{spans:?}");
        }
        for names in [crate::builtins::PYTHON, crate::builtins::SHELL, crate::builtins::SCRIPT, crate::builtins::GO] {
            assert!(names.is_sorted());
        }
    }

    #[test]
    fn macro_call_is_one_type_span() {
        let code = "fn main() {\n    println!(\"hello from the stub\");\n}";
        assert!(matches!(kind_of(code, "println!"), Some(Paint::Kind(Syntax::Type))));
        assert!(matches!(kind_of(code, "main"), Some(Paint::Kind(Syntax::Function))));
        assert!(matches!(kind_of(code, "fn "), Some(Paint::Kind(Syntax::Keyword))));
    }
}

/// The prompt bubble's font (Marionette: 13/21.125 in both themes).
pub fn bubble_font(_dark: bool) -> TextStyle {
    MN_BUBBLE
}

/// The syntax colors of a React code block (GitHub dark, `ref-spec.json` `pre code span`).
fn mn_syntax(p: &Pal) -> rune_kit::syntax::SyntaxTheme {
    use rune_kit::syntax::Syntax as K;
    rune_kit::syntax::SyntaxTheme::neutral(p.dark)
        .with(K::Keyword, mn_color("#ff7b72"))
        .with(K::Function, mn_color("#d2a8ff"))
        .with(K::String, mn_color("#a5d6ff"))
        .with(K::Number, mn_color("#79c0ff"))
        .with(K::Type, mn_color("#ffa657"))
        .with(K::Comment, mn_color("#8b949e"))
        .with(K::Punctuation, mn_color("#c9d1d9"))
        .with(K::Operator, mn_color("#c9d1d9"))
        .with(K::Variable, mn_color("#c9d1d9"))
        .with(K::Property, mn_color("#79c0ff"))
        .with(K::Attribute, mn_color("#79c0ff"))
}

/// The parts of OpenCode's `markdown_style` that React shares: links, selection, scroll bars and
/// diagrams. Its table card and its one-color shell blocks cannot be taken off again, so this
/// starts from the kit.
fn mn_markdown_base(p: &Pal, ink: Color, width: f32) -> MarkdownStyle {
    let code = mn_color("#c9d1d9");
    MarkdownStyle::from_kit(&crate::palette::kit(p))
        .text(ink)
        .link(p.accent)
        .link_underline(Color::TRANSPARENT)
        .link_hover(p.accent_hover)
        .code_block_text(code)
        .plain_code_text(code)
        .text_width(width)
        .code_scroll_bar(rune_kit::ScrollBarStyle::table_overlay(p.border_muted, p.q.border_strong))
        .table_scroll_bar(p.border_muted, p.q.border_strong)
        .selection(p.timeline_selection)
        .diagram_max_width(width)
        .diagram_min_scale(opencode_ui::style::DIAGRAM_MIN_SCALE)
        // `<input type="checkbox" disabled>` of Chromium, where the item's text starts.
        .task_checkbox(13.0, 2.0, mn_rem(1.0), Some(4.0), mn_color("#757575"), mn_color("#3b3b3b"), mn_color("#3b3b3b"), mn_color("#626262"))
}

/// Reply Markdown as the React `.prose` draws it: 12.2/20.77 body at 95% ink, bold 600 in
/// full ink, lists 1 rem in with 0.25 rem between items, 0.5 rem between blocks, and code blocks
/// on `#0d1117` with a 20% accent border, 0.375 rem corners and 3 by 5 px inside.
pub fn markdown_style(p: &Pal, color: Color, width: f32) -> MarkdownStyle {
    let ink = if color == p.text { color.alpha(0.95) } else { color };
    let md = mn_markdown_base(p, ink, width.min(mn_prose_w()))
        .body_font(mn_prose())
        .strong_weight(600.0)
        .strong_color(p.text)
        // `ul { list-style: disc }` draws its marker in the list's own ink (95%).
        .muted(p.text.alpha(0.95))
        .paragraph_margin(0.0, mn_block_gap())
        // `li` `leading-[1.65]` (20.16 px in the spec), a paragraph's 1.7 em.
        .list_item_line_height(mn_prose().size * 1.65)
        .list(mn_rem(1.0), mn_rem(0.25))
        // `list-style-position: outside`: the disc ends where the item's text starts.
        .list_markers_outside(true)
        .list_margin(0.0, mn_block_gap())
        .code_block(mn_color("#0d1117"), mn_color("#e0a45a33"))
        .code_block_radius(mn_rem(0.375))
        // React: a 1 px border and `py` 3 px. rune-kit draws a fixed 0.5 px border in the layout
        // (`render/code.rs`), so the padding takes the other 0.5 px (box heights probed equal
        // at each size, 2026-12-10).
        .code_block_padding(5.0, 3.5)
        .code_block_font(mn_code())
        .code_margin(0.0, mn_block_gap())
        .syntax_theme(mn_syntax(p))
        // React `MarkdownCode` inline: `bg-panel2/60 px-1 py-[1px] rounded text-[0.9em]
        // font-mono text-txt/90`, at the body weight (probed: 11.0 px in 12.2 px prose). At 0.9
        // the code ran 0.2 px a character wider than in React (the run takes the body tracking),
        // so lines broke at other words. 0.875 gives the React width (probed, two chips).
        .inline_code_font(0.875, 400.0)
        .inline_code_pad(mn_rem(0.25))
        .inline_code_bg(mn_color("#22262b99"))
        .inline_code_text(p.text.alpha(0.9))
        // A path is a `button`: `bg-accent/[0.08] px-1 py-[1px] rounded`, an inline-block as tall
        // as its line (1.7 x 0.9 em) and its padding (20.7 at 1280). The code's glyph box here is
        // 0.982 em of the prose (12 at 1280), so the chip takes half the rest over and under it.
        // React's box is 2.7 over and 6 under the glyphs, so this one sits about 1.5 px higher.
        // The ink is the `code_link` color.
        .linked_code_chip(mn_color("#e0a45a14"), {
            let size = mn_prose().size;
            (1.53 * size + 2.0 - 0.982 * size) / 2.0
        }, mn_rem(0.25))
        // React `MARKDOWN_COMPONENTS`: h1 `text-sm` (line 1.25 rem), h2 `text-[0.8125rem]`, h3
        // `text-[0.75rem]`, each `font-semibold` at the body leading 1.7. Deeper levels keep the
        // body font (preflight: size and weight inherit). h2 probed: 12.22 / 20.77, 600.
        .heading_font(1, mn_heading(mn_rem(0.875), 600.0, mn_rem(1.25)))
        .heading_font(2, mn_heading(mn_rem(0.8125), 600.0, mn_rem(0.8125) * 1.7))
        .heading_font(3, mn_heading(mn_rem(0.75), 600.0, mn_rem(0.75) * 1.7))
        .heading_font(4, mn_prose())
        // h1 and h2 `text-txt` (full ink), h3 `text-muted`.
        .heading_color(p.text)
        .heading_level_color(3, mn_color("#9aa1ab"))
        // h1 `border-b border-edge pb-0.5`.
        .heading_rule(1, mn_color("#2c3036"), mn_rem(0.125))
        // `mt-3` / `mt-2` above, `mb-1.5` / `mb-1` below. Each block after a heading has
        // `my-2`, which is larger, so the gap under a heading is the block gap (probed: 7.5 at
        // 1280).
        .heading_margin(1, mn_rem(0.75), mn_block_gap())
        .heading_margin(2, mn_rem(0.75), mn_block_gap())
        .heading_margin(3, mn_rem(0.5), mn_block_gap())
        .heading_margin(4, 0.0, mn_block_gap())
        // `.transcript-msg-body` has `py-0.5`, so a heading that opens the reply keeps its `mt`.
        // A paragraph that opens it has none (probed: "PILOT" to the first line, 20 px on both).
        .lead_heading_margin(true)
        // Each list level is `pl-4` in.
        .list_nested_indent(mn_rem(1.0), mn_rem(1.0))
        // React shows no site icon before a link, and asks no icon service for one.
        .link_icons(0.0, 0.0)
        // `blockquote`: the border, the padding and the fill are in `quote_box`.
        .quote(Color::TRANSPARENT, 0.0, 0.0, mn_color("#9aa1ab"))
        .quote_margin(mn_block_gap(), mn_block_gap())
        // `hr`: `border-edge/60 my-2`.
        .rule(mn_color("#2c303699"))
        .rule_margin(mn_block_gap(), mn_block_gap());
    mn_table(md)
}

/// The style of a reply with a table in a row `room` wide, centred on the reading column: the
/// words wrap where they always do ([`mn_prose_w`]), a table takes up to the whole column, and
/// one that needs more breaks out evenly on both sides, up to `room`.
pub fn wide_style(p: &Pal, color: Color, room: f32) -> MarkdownStyle {
    markdown_style(p, color, mn_prose_w())
        .text_width(room)
        .prose_width(mn_column_w())
        .prose_center(true)
        .prose_text_width(mn_prose_w())
}

pub(crate) fn table_font() -> TextStyle {
    let size = mn_rem(0.67);
    TextStyle::new(size, 400.0).lh(size * 1.5).tracking(size * 0.005).family(MN_SANS)
}

/// The space above and below the words of a table cell. React's row lines take 1 px and rune-kit's
/// 0.5 px, so the padding takes the rest.
pub(crate) fn table_pad_y() -> f32 {
    mn_rem(0.25) + 0.25
}

/// The space beside the words of a table cell.
pub(crate) fn table_pad_x() -> f32 {
    mn_rem(0.375)
}

/// `MARKDOWN_COMPONENTS.table`: as wide as the column, `border border-edge rounded bg-panel/40`, `text-[0.719rem]`
/// (at the prose leading, 1.7), a muted semibold header on `bg-panel2/80` over a line, cells
/// `px-2 py-1` between `border-edge/30` lines and rows between `edge/40` ones.
///
/// The layout is Rune's `Optimal` one, not React's (owner change): numbers, ids and short
/// labels stay on one line, prose takes the wraps, a number column aligns right, and a short
/// table is as wide as its words.
fn mn_table(style: MarkdownStyle) -> MarkdownStyle {
    use opencode_ui::readability::{self, TableColumns, TableWidth};
    let font = table_font();
    let shrink = match readability::table_columns() {
        TableColumns::Proportional => rune_kit::TableShrink::Proportional,
        TableColumns::WidestFirst => rune_kit::TableShrink::WidestFirst,
        TableColumns::Optimal => rune_kit::TableShrink::Optimal,
    };
    let bleed = match readability::table_width() {
        TableWidth::Auto => rune_kit::TableBleed::EndFirst,
        _ => rune_kit::TableBleed::Symmetric,
    };
    style
        .table_outline(Some(mn_color("#2c3036")))
        .table_radius(mn_rem(0.25))
        .table_rules(mn_color("#2c303666"))
        .table_column_rules(Some(mn_color("#2c30364d")))
        .table_header_rule(mn_color("#2c3036"))
        .table_header_fill(mn_color("#22262bcc"))
        .table_header_text(mn_color("#9aa1ab"))
        .table_header_weight(600.0)
        .table_font(font)
        .table_cell_padding(table_pad_x(), table_pad_y())
        .table_header_pad(table_pad_x(), table_pad_y())
        .table_shrink(shrink)
        // The words of a short table start where the words of the reply start.
        .table_hang_text(true)
        .table_bleed(bleed)
        .table_full_width(!readability::table_hug())
        .table_column_align(true)
        .table_tabular_figures(true)
        .table_fade(readability::table_fade().points())
        .table_margin(mn_rem(1.0), mn_rem(1.0))
}

/// `MARKDOWN_COMPONENTS.blockquote`: `border-l-2 border-edge pl-2.5 bg-panel2/30 rounded-r-sm
/// py-1`. The text is not italic: Rune has no style for it.
fn quote_box(quote: El) -> El {
    el().w_full().pl(mn_rem(0.625)).py(mn_rem(0.25)).fill(mn_color("#22262b4d")).border_sides([0.0, 0.0, 0.0, 2.0], mn_color("#2c3036")).border_layout().child(quote)
}

/// A reply heading font: the prose family and tracking at `size`.
fn mn_heading(size: f32, weight: f32, lh: f32) -> TextStyle {
    TextStyle::new(size, weight).lh(lh).tracking(size * 0.005).family(MN_SANS)
}

/// A thought's Markdown: 13/20 at the body weight (`message-part.css:677-682`), stepping up to
/// 13.5/21.5 in High-readability mode.
const THOUGHT: TextStyle = TextStyle::new(13.0, 440.0).lh(20.0);

fn thought_font() -> TextStyle {
    if opencode_ui::readability::active() {
        TextStyle::new(13.5, 430.0).lh(21.5).tracking(0.05).features("'cv05' 1")
    } else {
        THOUGHT
    }
}

/// Between the thoughts of one row (`timeline-next.css:40-45`: `gap: 12px`).
const THOUGHT_RUN_GAP: f32 = 12.0;

/// One thought of a row of thoughts ([`reasoning`]): its words, and whether the model is still
/// writing it.
pub struct ThoughtPart<'a> {
    pub body: &'a opencode_kit::model::ReasoningText,
    pub streaming: bool,
    /// When it began (ms), or 0 when unknown.
    pub started: i64,
    /// The text is a summary, not raw notes (`turns::thought_fold::sends_summary`).
    pub summary: bool,
}

/// A thought in a tool group, as Desktop's `AssistantReasoningContent` (`message-content.tsx`)
/// draws it in a compact `BasicTool`: a 28 pt trigger reading "Thought" (plus how long it took
/// once >= 1 s), or "Thinking" shimmering with its latest heading while it streams shut, the
/// disclosure triangle 6 after them, shown under the pointer and while open
/// (`collapsible.css:27-45`); open, the thought in 13/20 muted Markdown 4 below, 12 in
/// (`basic-tool.css:350-354`, `message-part.css:672-709`). `secs` is `None` until it finishes;
/// `live`, the turn still runs.
///
/// The New timeline's `ThoughtRow` (`timeline-next/tools/thought.tsx`) reads like a row of
/// activity: while shut, settled thoughts keep their summary heading in `p.muted` beside
/// "Thought" and omit sub-10 s durations inline (appending a faint `· 14s` once `>= 10 s` and
/// keeping exact seconds on the hover tooltip; intentional difference from official's plain
/// `Thought 4s`), while opening hides the duplicate heading and shows `Thought` plus exact
/// duration above the thought hung from the nested rail ([`nested`]).
///
/// Thoughts one after another are one such row (anomalyco/opencode#66349): `parts` in order,
/// `secs` what they took together, and opening shows each in turn, a paragraph (12) apart
/// (`timeline-next.css:40-45`, `reasoning-part-run`). `thinking`: the row reads Thinking.
#[allow(clippy::too_many_arguments)]
pub fn reasoning<S: TimelineHost>(s: &S, p: &Pal, key: &str, parts: &[ThoughtPart], secs: Option<i64>, thinking: bool, open: bool, fade: f32) -> El {
    reasoning_at(s, p, key, parts, secs, thinking, open, fade, sticky_top())
}

/// Fallback expanded body height estimate (points) for a run of thoughts when the open row has
/// not yet been measured, used by the pinned-end collapse sweep cap (`disclosure::FOLD_TRAVEL_CAP`).
pub(crate) fn thought_height_hint(parts: &[ThoughtPart]) -> f32 {
    const LINE_H: f32 = 20.0;
    const PARA_GAP: f32 = 12.0;
    // Rough average characters per line at the thought font size inside the timeline column.
    const CHARS_PER_LINE: f32 = 68.0;
    let mut total = NESTED_GAP;
    let mut non_empty = 0usize;
    for part in parts {
        let body = part.body.as_cow();
        let trimmed = body.trim();
        if trimmed.is_empty() {
            continue;
        }
        if non_empty > 0 {
            total += THOUGHT_RUN_GAP;
        }
        non_empty += 1;
        let mut paras = 0usize;
        for para in trimmed.split("\n\n") {
            let para = para.trim();
            if para.is_empty() {
                continue;
            }
            if paras > 0 {
                total += PARA_GAP;
            }
            paras += 1;
            for line in para.lines() {
                let chars = line.trim().chars().count().max(1) as f32;
                total += (chars / CHARS_PER_LINE).ceil() * LINE_H;
            }
        }
    }
    if non_empty == 0 { 0.0 } else { total }
}

/// Like [`reasoning`], pinning an open header `sticky` points below the scroll viewport's top
/// (`opencode#65246`, matching open tool groups in `turns::group` and `compaction::quiet_view`).
#[allow(clippy::too_many_arguments)]
pub fn reasoning_at<S: TimelineHost>(s: &S, p: &Pal, key: &str, parts: &[ThoughtPart], secs: Option<i64>, thinking: bool, open: bool, fade: f32, sticky: f32) -> El {
    reasoning_in_row(s, p, key, None, parts, secs, thinking, open, fade, sticky)
}

/// One quiet row for a thought (React `ThinkingBlock`). While the model writes it: "Thinking" and
/// the time. After that: the first words of a summary, as in Claude Code, or "Thought for 8s" for
/// raw notes. Open, the time stays in the row and the whole text is under it, so a press at the same
/// place shuts it.
#[allow(clippy::too_many_arguments)]
pub(crate) fn reasoning_in_row<S: TimelineHost>(s: &S, p: &Pal, key: &str, row_key: Option<&str>, parts: &[ThoughtPart], secs: Option<i64>, thinking: bool, open: bool, fade: f32, _sticky: f32) -> El {
    let default_open = s.timeline_detail().expanded(crate::detail::Category::Thinking);
    let has_details = parts.iter().any(|part| !part.body.is_blank());
    let open = open && has_details;
    let summary = parts.first().is_some_and(|part| part.summary);
    let words = if summary && !thinking && !open { crate::turns::thought_fold::line(parts.iter().map(|part| part.body.as_cow())) } else { String::new() };
    let ms = if thinking { crate::turns::thought_fold::running_ms(s, parts.first().map_or(0, |part| part.started)) } else { secs.unwrap_or(0) * 1000 };
    let (name, took) = crate::turns::thought_fold::label(thinking, ms);
    let glyph = if open { &MN_CHEVRON_DOWN } else { &MN_CHEVRON_RIGHT };
    let chevron = el().key("chevron").size(11.0, 11.0).child(icon(glyph, 11.0).color(mn_color("#8b919a8c")).group_color(p.muted));
    let hold = format!("{key}/head");
    let fold_row = row_key.map(str::to_owned).or_else(|| crate::disclosure::row_key(key)).unwrap_or_else(|| hold.clone());
    // Nothing folds with a motion. The row keeps its top, also at the end of the chat: a long
    // thought grows down from its row.
    let (toggle, kept) = (key.to_owned(), fold_row.clone());
    let press = move |s: &mut S, tx: &mut rune::Tx| {
        tx.instant();
        let open = crate::disclosure::is_open(s, &toggle, default_open);
        crate::disclosure::set_open(s, &toggle, !open);
        crate::disclosure::anchor(s, tx, !open, &kept, &kept);
    };
    let mut line = row()
        .key("trigger")
        .label(format!("{name} {} {words}", if thinking { "" } else { &took }).split_whitespace().collect::<Vec<_>>().join(" "))
        .busy(thinking)
        .max_w_full()
        .min_w(0.0)
        .h(28.0)
        .gap(6.0)
        .center_y();
    if thinking {
        line = line.child(crate::working::shimmer(s, p, name, MN_FOLD).key("thinking")).children((!took.is_empty()).then(|| mn_fold_time(&took)));
    } else if words.is_empty() {
        line = line.child(mn_fold_words(name, &took).key("thought"));
    }
    if !words.is_empty() {
        line = line.child(text(words).key("words").font(thought_font()).color(p.muted).group_color(mn_color("#b9bfc8")).single_line().truncate_fade().shrink().min_w(0.0));
    }
    if !has_details {
        return line.role("group");
    }
    let line = line.role("button").expanded(open).focus_default(p).cursor(rune::Cursor::Pointer).hover_group_pointer().on_press(press).child(chevron);
    let line = row().key("line").w_full().min_w(0.0).child(line);
    let body = open.then(|| col().key("text").w_full().min_w(0.0).pb(1.0).child(reasoning_body::<S>(p, key, default_open, fold_row, hold, 0.0, parts, false, fade, -NESTED_GAP)));
    col().key("fold").w_full().child(line).children(body)
}

/// Expanded reasoning Markdown hung from the interactive nested rail (`ThoughtRow`,
/// `timeline-next/tools/thought.tsx:73-83`), shared by standalone/grouped `reasoning_at` and the
/// unified live `Thinking` status lane in `timeline::tail`.
///
/// `top_offset` pulls the section up inside `body_slot` (for example `-3.0` under `TurnTail`'s
/// 36 pt lane) so a closing `body_slot` (`h(0.0)`) contributes exact `0.0` layout height and
/// never shortens the row while shutting.
#[allow(clippy::too_many_arguments)]
pub(crate) fn reasoning_body<S: TimelineHost>(
    p: &Pal,
    key: &str,
    default_open: bool,
    fold_row: String,
    hold: String,
    hint: f32,
    parts: &[ThoughtPart],
    closing: bool,
    fade: f32,
    top_offset: f32,
) -> El {
    let md = |part: &ThoughtPart| {
        let style = markdown_style(p, p.muted, content_w()).body_font(thought_font()).heading_font(1, THOUGHT).heading_font(2, THOUGHT).heading_font(3, THOUGHT).heading_font(4, THOUGHT);
        // Finished thoughts skip per-paragraph word reveal; only a live streaming part fades
        // in newly arriving tokens, while the whole expanded section fades in at once below.
        let reveal = if part.streaming { fade } else { 0.0 };
        let body = part.body.as_cow();
        markdown_styled::<S, (&[Range<usize>], rune_kit::Highlight)>(p, &body, reveal, part.streaming, style, Vec::new(), Vec::new(), None, &[], None, None)
    };
    // One thought is its words; several stand a paragraph apart, an empty one left out unless
    // the model is writing it (`thought.tsx:73-83`).
    let body = match parts {
        [one] => col().key("thought").w_full().child(md(one)),
        _ => col().key("thought").w_full().gap(THOUGHT_RUN_GAP).children(
            parts.iter().enumerate().filter(|(_, part)| part.streaming || !part.body.is_blank()).map(|(i, part)| col().key(format!("part-{i}")).w_full().child(md(part))),
        ),
    };
    // The whole expanded thought fades in as one section while its height folds open on the
    // fold's spring (`disclosure::set`, 0.20 s): a 0.12 s fade lands under the height's edge
    // rather than trailing it (#1858).
    let fade_in = rune::Transition::asymmetric(rune::Transition::opacity(), rune::Transition::none())
        .springs(rune::SpringPair::new(rune::Spring::new(0.12, 0.0), rune::Spring::NONE));
    // Owner change: the thought reads as plain text under its row, with no rail and no indent.
    let _ = (default_open, fold_row, hold, hint);
    let section = col().key(key.to_owned()).w_full().pt(NESTED_GAP).child(body);
    let section = if top_offset != 0.0 { section.mt(top_offset) } else { section };
    // Opening fades the whole section in as it folds open; shutting skips the fade, so nothing
    // replays it. The section keeps one wrapper open and closing alike: only its height
    // drops on the press frame (its words stay painted under the row's clip), never its
    // place in the tree, which would remount it mid-shut.
    let section = if closing { section } else { section.transition(fade_in).enter_in_instant() };
    crate::disclosure::body_slot(section, closing)
}

/// Per-markdown code-block wrapping state (`Settings › Timeline › Wrap code blocks` plus any
/// per-block hover toggles keyed by `"{scope}:{index}"`).
#[derive(Clone, Default)]
pub struct CodeWrap {
    pub default: bool,
    pub scope: std::rc::Rc<str>,
    pub overrides: Option<std::rc::Rc<std::collections::HashMap<String, bool>>>,
    /// When set, `code_card` evaluates narrow-pane overflow for top-level code blocks via a
    /// boolean `layout_with` predicate on this column frame key instead of reading exact width.
    pub(crate) overflow_frame: Option<std::rc::Rc<str>>,
}

impl CodeWrap {
    pub fn of<S: TimelineHost>(s: &S, scope: &str) -> Self {
        // Only this scope's toggles (`<scope>:<n>`), not every block's the window has.
        let overrides = s
            .code_wrap_overrides()
            .map(|m| m.iter().filter(|(k, _)| k.strip_prefix(scope).is_some_and(|rest| rest.starts_with(':'))).map(|(k, &on)| (k.clone(), on)).collect::<std::collections::HashMap<_, _>>())
            .filter(|m| !m.is_empty())
            .map(std::rc::Rc::new);
        Self { default: s.wrap_code_blocks(), scope: std::rc::Rc::from(scope), overrides, overflow_frame: None }
    }

    pub(crate) fn with_overflow_frame(mut self, frame: Option<std::rc::Rc<str>>) -> Self {
        self.overflow_frame = frame;
        self
    }
}

/// `copied` are the copy buttons showing their ticks (`copied::current`), for code blocks' own.
/// `chips` are the tooltips of the session chips in `src` (`session_chips::tips`), by link.
/// `code_links` is the inline code naming files the host found (`TimelineHost::code_links`).
#[allow(clippy::too_many_arguments)]
pub fn markdown_styled<S: TimelineHost, H: rune_kit::markdown::HighlightItem>(
    p: &Pal,
    src: &str,
    fade: f32,
    streaming: bool,
    style: MarkdownStyle,
    highlights: Vec<H>,
    copied: Vec<String>,
    media: Option<crate::images::markdown::MdMedia>,
    chips: &[(String, String)],
    tentative: Option<rune::Direction>,
    code_links: Option<std::rc::Rc<std::collections::HashMap<String, Option<String>>>>,
) -> El {
    markdown_styled_wrap::<S, H>(p, src, fade, streaming, style, highlights, copied, media, chips, tentative, code_links, CodeWrap::default())
}

/// Link-interaction options differing between assistant reply Markdown and user-bubble Markdown.
pub(crate) struct MarkdownLinkOpts {
    pub check_can_open_session: bool,
    pub instant_external: bool,
    pub session: Option<String>,
    pub message: Option<std::rc::Rc<str>>,
}

fn code_links_key(links: Option<&std::collections::HashMap<String, Option<String>>>) -> Option<u64> {
    let mut entries: Vec<_> = links?.iter().map(|(k, v)| (k.as_str(), v.as_deref())).collect();
    entries.sort_unstable_by_key(|(k, _)| *k);
    let mut h = std::collections::hash_map::DefaultHasher::new();
    entries.hash(&mut h);
    Some(h.finish())
}

/// Wires shared timeline Markdown chrome (selection, wide scrolling, code/diagram cards,
/// per-block wrap overrides, session chips, verified inline-code file links, tooltips, and
/// primary/secondary link handlers) onto `md`.
#[allow(clippy::too_many_arguments)]
pub(crate) fn configure_markdown<S: TimelineHost, H: rune_kit::markdown::HighlightItem>(
    p: &Pal,
    md: Markdown,
    style: MarkdownStyle,
    highlights: Vec<H>,
    copied: Vec<String>,
    tips: Vec<(String, String)>,
    has_session_refs: bool,
    code_links: Option<std::rc::Rc<std::collections::HashMap<String, Option<String>>>>,
    code_wrap: CodeWrap,
    link_opts: MarkdownLinkOpts,
) -> Markdown {
    use crate::user_parts::{session_of_link, session_of_raw_link};
    let style = style.math_scale(crate::scroller::device_scale());
    let (pal, full) = (*p, std::rc::Rc::new(style.clone()));
    let code_key = code_links_key(code_links.as_deref());
    let (code_click, code_help, code_menu) = (code_links.clone(), code_links.clone(), code_links.clone());
    let (wrap_default, wrap_scope, overflow_frame) = (code_wrap.default, code_wrap.scope.clone(), code_wrap.overflow_frame.clone());
    let MarkdownLinkOpts { check_can_open_session, instant_external, session: msg_session, message } = link_opts;
    let mut md = md
        .style(style)
        .highlights(highlights)
        .highlight(mn_highlight)
        .selectable(true)
        .scroll_wide(true)
        // Official Markdown sets `overflow-wrap: break-word` (`packages/session-ui/src/components/markdown.css:54`)
        // so long URLs wrap inside the column while `scroll_wide(true)` keeps code and tables scrolling.
        .wrap_anywhere(true)
        .wrap_code(wrap_default)
        .diagram_frame(move |card, d| crate::diagram::frame::<S>(&pal, card, d, &full))
        .quote_frame(|quote, _| quote_box(quote))
        .diagram_frame_key((pal.theme, pal.generation, pal.dark, pal.forced, pal.readable, opencode_ui::readability::stamp(), opencode_i18n::locale().id(), crate::diagram::shown_id()))
        .code_frame_key((
            pal.theme, pal.generation, pal.dark, pal.forced, pal.readable,
            opencode_ui::readability::stamp(), opencode_i18n::locale().id(),
            &copied, wrap_default, &wrap_scope, overflow_frame.as_deref(),
            crate::scroller::device_scale().to_bits(),
        ))
        .code_frame(move |card, c| code_card::<S>(&pal, card, c, &copied, wrap_default, &wrap_scope, overflow_frame.as_deref()))
        // React's `defaultUrlTransform` empties a `spill:` destination, and `MarkdownLink` then
        // draws the label as plain text. A spill opens from a tool card, not from a reply.
        .link_targets(|url| !url.trim_start().to_ascii_lowercase().starts_with("spill:"))
        .on_link_key((check_can_open_session, instant_external, code_key))
        .on_link_tx(move |s: &mut S, url: &str, tx: &mut Tx| match session_of_link(url) {
            // A session's chip is the app's own address: a middle click opens nothing (Desktop's
            // window-open handler refuses its own pages).
            Some(_) if tx.button() == rune::PointerButton::Middle => {}
            Some(id) if !check_can_open_session || s.can_open_session() => s.open_session(id, tx),
            Some(_) => {}
            None if session_of_raw_link(url).is_some() => {}
            // Block attacker-authored `[click](opencode-code-path:...)` links in Markdown: only
            // app-verified inline code spans present in `code_links` may use `CODE_LINK`.
            None if url.strip_prefix(CODE_LINK).is_some_and(|code| !code_click.as_ref().is_some_and(|f| f.contains_key(code))) => {}
            None => {
                if instant_external { tx.instant(); }
                s.open_link(url, tx);
            }
        });
    if let Some(ver) = S::reply_link_help_version() { md = md.link_help_key((code_key, &tips, ver, opencode_i18n::locale().id())); }
    // A verified inline-code path shows its resolved target when workspace suffix search
    // redirected a bare/partial name (or when shadowed by an external path), and `None` when
    // it opens the exact path written. Attacker-authored `opencode-code-path:` Markdown links
    // NEVER suppress their hover URL.
    md = md.link_help(move |url| {
        if let Some(code) = url.strip_prefix(CODE_LINK)
            && let Some(tip) = code_help.as_ref().and_then(|f| f.get(code))
        {
            return tip.clone();
        }
        if session_of_raw_link(url).is_some() { return None; }
        tips.iter().find(|(l, _)| l == url).map(|(_, t)| t.clone()).or_else(|| S::reply_link_help(url))
    });
    if let Some(overrides) = code_wrap.overrides {
        let scope = code_wrap.scope;
        let mut scoped: Vec<(&str, bool)> = overrides
            .iter()
            .filter_map(|(k, &v)| k.strip_prefix(&*scope).filter(|r| r.starts_with(':')).map(|r| (r, v)))
            .collect();
        scoped.sort_unstable_by_key(|(k, _)| *k);
        md = md
            .code_wrap_key((wrap_default, &scoped))
            .code_wrap(move |index, _| overrides.get(&format!("{scope}:{index}")).copied().unwrap_or(wrap_default));
    }
    if has_session_refs {
        md = md.link_style(move |url| crate::session_chips::look(&pal, url));
    }
    md = md.on_link_secondary_key((code_key, msg_session.as_deref(), message.as_deref()));
    md = md.on_link_secondary(move |s: &mut S, url: &str, press, tx: &mut Tx| {
        if let Some(id) = session_of_link(url).or_else(|| session_of_raw_link(url)) {
            s.session_chip_menu(id, press, tx);
        } else if (url.strip_prefix(CODE_LINK).is_some_and(|code| !code_menu.as_ref().is_some_and(|f| f.contains_key(code)))
            || !s.reply_link_menu(url, press, tx))
            && let Some(mid) = &message
        {
            let at = crate::images::menu::MenuAt {
                session: msg_session.clone().or_else(|| s.active_session_id().map(str::to_owned)),
                message: Some(mid.to_string()),
                image: None,
            };
            s.context_menu(at, press, tx);
        }
    });
    // A path a finished reply names that the host found is a link: React `MarkdownCode`
    // `text-accent/90` on the `bg-accent/[0.08]` chip of `markdown_style`, underlined under the
    // pointer; a press opens it.
    if let Some(found) = code_links {
        md = md.code_link(mn_color("#e0a45ae6"), move |code| {
            let plain = crate::table_fmt::without_path_breaks(code);
            let code = plain.as_deref().unwrap_or(code);
            found.contains_key(code).then(|| format!("{CODE_LINK}{code}"))
        });
    }
    md
}

/// Pre-scanned content hints from `timeline::row_height::TextScan` used to skip redundant
/// table, session-link, image, and favicon wiring on replies without those constructs.
#[derive(Clone, Copy)]
pub(crate) struct MarkdownHints {
    pub(crate) has_pipe: bool,
    pub(crate) has_img: bool,
    pub(crate) has_link: bool,
    pub(crate) has_ses_raw: bool,
}

/// Like [`markdown_styled`], with explicit code-block wrapping preference and per-block overrides.
#[allow(clippy::too_many_arguments)]
pub fn markdown_styled_wrap<S: TimelineHost, H: rune_kit::markdown::HighlightItem>(
    p: &Pal,
    src: &str,
    fade: f32,
    streaming: bool,
    style: MarkdownStyle,
    highlights: Vec<H>,
    copied: Vec<String>,
    media: Option<crate::images::markdown::MdMedia>,
    chips: &[(String, String)],
    tentative: Option<rune::Direction>,
    code_links: Option<std::rc::Rc<std::collections::HashMap<String, Option<String>>>>,
    code_wrap: CodeWrap,
) -> El {
    markdown_styled_wrap_scanned::<S, H>(
        p, src, fade, streaming, style, highlights, copied, None, || media, chips, tentative, code_links, code_wrap, None, None,
    )
}

#[allow(clippy::too_many_arguments)]
pub(crate) fn markdown_styled_wrap_scanned<S: TimelineHost, H: rune_kit::markdown::HighlightItem>(
    p: &Pal,
    src: &str,
    fade: f32,
    streaming: bool,
    style: MarkdownStyle,
    highlights: Vec<H>,
    copied: Vec<String>,
    message: Option<std::rc::Rc<str>>,
    make_media: impl FnOnce() -> Option<crate::images::markdown::MdMedia>,
    chips: &[(String, String)],
    tentative: Option<rune::Direction>,
    code_links: Option<std::rc::Rc<std::collections::HashMap<String, Option<String>>>>,
    code_wrap: CodeWrap,
    hints: Option<MarkdownHints>,
    stream_key: Option<rune_kit::markdown::StreamSourceKey>,
) -> El {
    // Its texts join the timeline's selection group rather than forming one of their own, so
    // a drag runs on out of this reply into the rest of the timeline.
    let rewritten = S::rewrite_markdown(src);
    let raw_src = rewritten.as_deref().unwrap_or(src);
    let hints = if rewritten.is_some() { None } else { hints };
    let build = |enhanced: &crate::table_fmt::EnhancedView<'_>| -> El {
        let md_src = enhanced.text;
        let has_session_refs = !chips.is_empty()
            || hints.map_or_else(|| md_src.contains("session-raw:"), |h| h.has_ses_raw);
        let remapped_highlights: Vec<(Vec<Range<usize>>, rune_kit::Highlight)> = if enhanced.is_edited() {
            highlights
                .into_iter()
                .map(|h| {
                    let (ranges, hl) = h.into_ranges();
                    (ranges.into_iter().map(|r| enhanced.remap_range(r)).collect(), hl)
                })
                .collect()
        } else {
            highlights.into_iter().map(rune_kit::markdown::HighlightItem::into_ranges).collect()
        };
        let (has_img, has_link) = hints.map_or((true, true), |h| (h.has_img, h.has_link));
        let media = if has_img || has_link { make_media() } else { None };
        let link_opts = MarkdownLinkOpts {
            check_can_open_session: false,
            instant_external: false,
            session: None,
            message: message.or_else(|| media.as_ref().and_then(|m| m.message.clone())),
        };
        // Only attach `StreamSourceKey` on unmodified, identity-text streaming Markdown so any
        // host rewrite or `table_fmt` in-place edit falls back cleanly to exact content checks.
        let verified_key = stream_key.filter(|k| streaming && rewritten.is_none() && !enhanced.is_edited() && k.len == md_src.len());
        let base = verified_key.map_or_else(|| Markdown::borrowed().streaming(streaming), Markdown::for_stream);
        let mut md = configure_markdown::<S, _>(
            p, base, style, remapped_highlights,
            copied, chips.to_vec(), has_session_refs, code_links, code_wrap, link_opts,
        );
        // Leave `Markdown`'s `-1.0` sentinel untouched when `fade <= 0.0` so settled
        // replies never register word-reveal state (`rune-kit/src/markdown/render/inline.rs:247`).
        if fade > 0.0 { md = md.reveal(fade); }
        // Each block reads the way its own words do, code always left to right; until a reply's
        // first words arrive it reads the way its prompt does.
        if let Some(d) = tentative { md = md.dir_tentative(d); }
        let md = match media {
            Some(m) if has_img => crate::images::markdown_pictures::<S>(p, md, m),
            _ => md,
        };
        md.build_str(&crate::palette::kit(p), md_src).selection_group(false)
    };
    // The live table keeps its place in the scan, so a number column is on the right from the
    // second row on and not only when the table ends.
    let table_key = stream_key
        .filter(|_| streaming && rewritten.is_none())
        .map(|k| crate::table_fmt::TableCacheKey::new(k.source_id, crate::table_fmt::StreamRole::Full));
    if hints.is_some_and(|h| !h.has_pipe) {
        build(&crate::table_fmt::EnhancedView::borrowed(raw_src))
    } else {
        crate::table_fmt::with_enhanced_tables(raw_src, streaming, table_key, build)
    }
}

/// A code block with Desktop's hover toolbar (`markdown.css`'s `markdown-code-toolbar`): optional
/// plugin actions, per-block Wrap button (when the block overflows), and Copy button, sitting 4 pt
/// in from the top right over an opaque background fade that stops 1 pt inside the block's 0.5 pt
/// border (`anomalyco/opencode#64545`, `#64576`).
fn code_line_width_cached(source: &str) -> f32 {
    use std::cell::{Cell, RefCell};
    const KEPT: usize = 512;
    thread_local! {
        static CACHE: RefCell<crate::timeline::lru::SessionLru<(u64, usize, u64), f32, KEPT>> =
            RefCell::new(crate::timeline::lru::SessionLru::new());
        static PITCH: Cell<Option<(u64, bool, f32)>> = const { Cell::new(None) };
    }
    if source.is_empty() {
        return 0.0;
    }
    let epoch = rune::text::font_epoch();
    let mut h = std::collections::hash_map::DefaultHasher::new();
    source.hash(&mut h);
    let key = (h.finish(), source.len(), epoch);
    CACHE.with_borrow_mut(|c| {
        *c.get_or_insert_with(key, || {
            let (fixed_pitch, wide_ascii) = match PITCH.get() {
                Some((e, fp, wa)) if e == epoch => (fp, wa),
                _ => {
                    let w0 = rune::text::measure("0", &[], CODE, None).0;
                    let wi = rune::text::measure("i", &[], CODE, None).0;
                    let ww = rune::text::measure("W", &[], CODE, None).0;
                    let fp = w0 > 0.0 && (w0 - wi).abs() < 0.01 && (w0 - ww).abs() < 0.01;
                    let wa = w0.max(wi).max(ww).max(CODE.size) * 1.1;
                    PITCH.set(Some((epoch, fp, wa)));
                    (fp, wa)
                }
            };
            let mut max_w = 0.0f32;
            let mut widest_ascii: Option<(usize, &str)> = None;
            for raw in source.split('\n') {
                let trimmed = raw.strip_suffix('\r').unwrap_or(raw);
                for line in trimmed.split('\r') {
                    if line.is_empty() {
                        continue;
                    }
                    let bytes = line.as_bytes();
                    if fixed_pitch && bytes.iter().all(|&b| (0x20..0x7f).contains(&b) || b == b'\t') {
                        let mut cols = 0usize;
                        for &b in bytes {
                            cols += if b == b'\t' { 4 - (cols % 4) } else { 1 };
                        }
                        if widest_ascii.is_none_or(|(best, _)| cols > best) {
                            widest_ascii = Some((cols, line));
                        }
                    } else if !bytes.contains(&b'\t') && bytes.iter().all(|&b| (0x20..0x7f).contains(&b)) && (bytes.len() as f32) * wide_ascii <= max_w {
                        continue;
                    } else {
                        max_w = max_w.max(rune::text::measure(line, &[], CODE, None).0);
                    }
                }
            }
            if let Some((_, line)) = widest_ascii {
                max_w = max_w.max(rune::text::measure(line, &[], CODE, None).0);
            }
            max_w
        }).0
    })
}

fn code_card_overflows(c: &rune_kit::CodeFrame<'_>, scale: f32, overflow_frame: Option<&str>) -> bool {
    if c.overflows_at(scale) {
        return true;
    }
    let Some(frame) = overflow_frame else {
        return false;
    };
    let widest = code_line_width_cached(c.source);
    if widest <= 0.0 {
        return false;
    }
    let s = if scale.is_finite() && scale > 0.0 { scale } else { 1.0 };
    let border_side = (0.5 * s + 1.0 / 64.0).floor().max(1.0) / s;
    let needed = widest + 24.0 + 2.0 * border_side;
    let max_w = content_w().max(0.0);
    let side_pad = sides();
    rune::memo::layout_with(frame, move |r| (r[2] - side_pad).clamp(0.0, max_w) < needed).unwrap_or(false)
}

fn code_card<S: TimelineHost>(p: &Pal, card: El, c: &rune_kit::CodeFrame<'_>, copied: &[String], wrap_default: bool, scope: &str, overflow_frame: Option<&str>) -> El {
    let key = copy_key("code-copy", &(c.index, c.source));
    // React `CodeBlock` "Copy code": 21.5 pt, `rounded-[0.25rem] border border-edge bg-panel2/80
    // p-1`, a 12 pt lucide copy in `text-faint`.
    let copy = {
        let done = copied.contains(&key);
        let text = c.source.to_owned();
        let label = if done { opencode_i18n::t!("ui.message.copied") } else { "Copy code" };
        mn_action(p, "copy", label, if done { &MN_CHECK } else { &MN_COPY }, 21.5, 12.0)
            .fill(mn_color("#22262bcc"))
            .border(1.0, mn_color("#2c3036"))
            .help_open(done)
            .on_press(move |s: &mut S, tx: &mut Tx| {
                tx.copy(text.clone());
                crate::copied::mark_copied(s, key.clone(), tx);
            })
    };
    let actions = if c.open { Vec::new() } else { S::code_block_actions(p, c.language, c.source) };
    // With no scope (a thought, a quote) nothing reads the choice.
    let wrap = (!scope.is_empty() && !c.open && code_card_overflows(c, crate::scroller::device_scale(), overflow_frame))
        .then(|| wrap_button::<S>(p, format!("{scope}:{}", c.index), c.wrapped, wrap_default));
    // React: the buttons sit 7.5 in from the block's top and trailing edges, with no backdrop.
    let buttons = row()
        .key("code-actions")
        .gap(2.0)
        .pin(None, Some(7.5), Some(7.5), None)
        .children(actions)
        .children(wrap)
        .child(copy);
    // It also shows while the keyboard is on it or a plugin's action beside it
    // (`markdown.css:379-382`'s `:focus-within`), and always where nothing hovers: its
    // `opacity: 0` is `@media (hover: hover)` only (`markdown.css:359`).
    let idle = if hover_none() { 1.0 } else { 0.0 };
    let block = col()
        .key("code-block")
        .w_full()
        // A reply with a table has a wider measure (`wide_style`). Its code keeps the width of
        // the words, so a code block does not grow when a table arrives under it.
        .max_w(mn_prose_w())
        .hover_group_focus()
        .hover_motion(HOVER_FADE, HOVER_FADE)
        .child(card)
        .child(buttons.group_opacity(idle, 1.0));
    col().w_full().child(block)
}

/// The 24 pt ghost button that toggles soft-wrapping for one code block (`markdown.tsx:240-264`).
fn wrap_button<S: TimelineHost>(p: &Pal, key: String, wrapped: bool, wrap_default: bool) -> El {
    let label = if wrapped { opencode_i18n::t!("ui.message.unwrapLines") } else { opencode_i18n::t!("ui.message.wrapLines") };
    row()
        .key("wrap")
        .role("button")
        .label(label)
        .help(label)
        .help_above()
        .size(24.0, 24.0)
        .center()
        .radius(6.0)
        .focus_default(p)
        .hover(p.hover)
        .press(p.pressed)
        .hover_motion(INSTANT, INSTANT)
        .on_press(move |s: &mut S, _tx: &mut Tx| {
            let next = !wrapped;
            // Choosing the default again follows Settings › Timeline › Wrap code blocks from then on.
            s.set_code_wrap_override(key.clone(), (next != wrap_default).then_some(next));
        })
        .child(icon(&ic::TEXT_WRAP, 16.0).color(p.icon_muted))
}

/// A copy button's `copied::mark_copied` mark: `prefix` and a hash of `what`.
fn copy_key(prefix: &str, what: &impl Hash) -> String {
    let mut h = std::collections::hash_map::DefaultHasher::new();
    what.hash(&mut h);
    format!("{prefix}-{:016x}", h.finish())
}


/// `markdown_view` with its body text in `color`, its diagrams at most `width` points wide.
pub fn markdown_tinted<S: TimelineHost>(p: &Pal, src: &str, fade: f32, streaming: bool, color: Color, width: f32) -> El {
    markdown_with_highlights::<S>(p, src, fade, streaming, color, width, Vec::new(), Vec::new(), None, &[], None, None)
}

#[allow(clippy::too_many_arguments)]
pub fn markdown_with_highlights<S: TimelineHost>(
    p: &Pal,
    src: &str,
    fade: f32,
    streaming: bool,
    color: Color,
    width: f32,
    highlights: Vec<(&[Range<usize>], rune_kit::Highlight)>,
    copied: Vec<String>,
    media: Option<crate::images::markdown::MdMedia>,
    chips: &[(String, String)],
    tentative: Option<rune::Direction>,
    code_links: Option<std::rc::Rc<std::collections::HashMap<String, Option<String>>>>,
) -> El {
    markdown_styled::<S, _>(p, src, fade, streaming, markdown_style(p, color, width), highlights, copied, media, chips, tentative, code_links)
}

/// A stopped turn's tail: Desktop's quiet Interrupted, the last item of its reply footer
/// (`text-part-meta`: 12/18 at 440, tracking 0.05, faint; `message-part.css:608-623`). It rises
/// out of Working's place as Working goes, so the stop reads as the run settling (Kit's).
pub fn interrupted_label(p: &Pal) -> El {
    use crate::working::{COPY, COPY_AT, H, LANE_PAD};
    use rune::{Spring, SpringPair, Transition};
    let rise = LANE_PAD + H / 2.0 - (COPY_AT.1 + COPY / 2.0);
    let arrive = Transition::offset(0.0, rise).combined(Transition::opacity());
    row()
        .key("interrupted")
        .h(COPY)
        .center_y()
        .transition(Transition::asymmetric(arrive, Transition::opacity()).springs(SpringPair::new(Spring::new(0.24, 0.0), Spring::new(0.12, 0.0))))
        .child(text(opencode_i18n::t!("ui.message.interrupted")).font(TextStyle::new(12.0, 440.0).lh(18.0).tracking(0.05)).color(p.faint))
}
