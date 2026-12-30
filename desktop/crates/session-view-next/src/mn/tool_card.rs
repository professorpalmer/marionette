//! The state and the opened body of one tool row (React `ActionCard`, `TranscriptList.tsx`): a
//! red dot on a call that failed, a gray one on a call that a guard refused, and the facts of the
//! result under the row.

use rune::{El, Link, LinkPaint, Span, Tx, col, el, row, text};
use serde_json::Value;

use super::{ACCENT, EDGE, FAINT, MUTED, PANEL, PANEL2, RISK, TXT, UI_10, UI_11, edit_diff, mono, tone};
use crate::TimelineHost;
use crate::turns::ToolRef;

/// How a call ended.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum End {
    /// It runs, or it worked. React draws no mark: success is silent.
    Plain,
    /// An error, or an exit code that is not 0.
    Failed,
    /// A guard refused the call (React `isGateSuppressed`). It did not run.
    Skipped,
}

/// The facts of result metadata `meta` (`marionette_wire::CARD_KEY`).
pub fn facts(meta: &Value) -> &Value {
    &meta[marionette_wire::CARD_KEY]
}

/// The end of a call with result metadata `meta`.
pub fn end_of(meta: &Value) -> End {
    let f = facts(meta);
    match f["error"].as_str() {
        Some(e) if e.starts_with(marionette_wire::SUPPRESSED) => End::Skipped,
        Some(_) => End::Failed,
        None if f["exit"].as_i64().is_some_and(|c| c != 0) => End::Failed,
        None => End::Plain,
    }
}

/// Whether a guard refused call `t`, so it counts as no work.
pub fn skipped(t: &ToolRef) -> bool {
    // The wire gives each result with an error the error state, so the other calls need no read.
    matches!(t.status, opencode_kit::model::ToolStatus::Error) && end_of(&t.payload.metadata()) == End::Skipped
}

/// The dot before the verb: `w-1.5 h-1.5 mr-0.5 rounded-full`, `bg-risk/70` or `bg-faint/45`.
pub fn dot(end: End) -> Option<El> {
    let (ink, label) = match end {
        End::Plain => return None,
        End::Failed => (tone(RISK, 0.7), "failed"),
        End::Skipped => (tone(FAINT, 0.45), "skipped"),
    };
    Some(el().key("mark").size(6.0, 6.0).mr(2.0).radius(3.0).fill(ink).label(label).help(label))
}

/// React `getCardMeta`, the text at the right end of a row under the pointer: "12ms · exit 0".
pub fn meta_text(meta: &Value) -> Option<String> {
    let f = facts(meta);
    let mut parts: Vec<String> = f["ms"].as_i64().map(|ms| format!("{ms}ms")).into_iter().collect();
    if end_of(meta) == End::Skipped {
        parts.push("blocked".into());
    } else if f["error"].is_string() {
        parts.push("error".into());
    } else if let Some(code) = f["exit"].as_i64() {
        parts.push(format!("exit {code}"));
    } else if let Some(size) = f["artifacts"][0]["headline"].as_str().and_then(headline_size) {
        parts.push(size);
    }
    (!parts.is_empty()).then(|| parts.join(" \u{b7} "))
}

/// "Read 120 chars" is "120 chars", "Wrote 45 bytes" is "45 B".
fn headline_size(headline: &str) -> Option<String> {
    let after = |lead: &str, unit: &str| {
        let low = headline.to_ascii_lowercase();
        let rest = &low[low.find(lead)? + lead.len()..];
        let n: String = rest.chars().take_while(char::is_ascii_digit).collect();
        (!n.is_empty() && rest[n.len()..].starts_with(unit)).then_some(n)
    };
    after("read ", " chars").map(|n| format!("{n} chars")).or_else(|| after("wrote ", " bytes").map(|n| format!("{n} B")))
}

/// The name of the first fact (React `toolInputFieldKey`), by Marionette kind.
fn field(kind: &str) -> &'static str {
    match kind {
        "read_file" | "write_file" | "edit_file" | "hash_edit" | "view_image" | "list_dir" | "open_project" | "delete_file" | "create_file" | "read" => "path",
        "run_command" | "bash" | "shell" => "command",
        "web_search" | "query_wiki" => "query",
        "web_fetch" | "read_pdf" | "fetch" => "url",
        k if k.contains("codegraph") || k.starts_with("search_") || matches!(k, "grep" | "glob" | "search") => "query",
        _ => "goal",
    }
}

/// What a press on a fact opens.
enum Opens {
    Nothing,
    Link,
    Folder,
    /// The goal of the call with this id and tool.
    Goal(String, String),
}

/// React `KV`: `flex gap-2 mb-0.5`, the name in `text-muted w-14`, and the value.
fn fact<S: TimelineHost>(name: &'static str, value: &str, opens: Opens) -> El {
    let rem = crate::style::mn_rem;
    let line = row().key(format!("kv-{name}")).w_full().gap(rem(0.5)).mb(rem(0.125));
    let line = line.child(text(name).font(UI_11).color(tone(MUTED, 1.0)).w(rem(3.5)));
    let shown = text(value.to_owned()).key("v").font(UI_11).wrap_anywhere();
    if matches!(opens, Opens::Nothing) || value.trim().is_empty() {
        return line.child(col().key("value").grow(1.0).min_w(0.0).child(shown.color(tone(MUTED, 1.0))));
    }
    let value = value.to_owned();
    line.child(
        // A column, so the text gets the width of the line and wraps in it.
        col().key("value")
            .grow(1.0)
            .min_w(0.0)
            .role("button")
            .label(format!("{name} {value}"))
            .focusable(true)
            .press_on_return()
            .focus_ring(2.0, -2.0, crate::peek::accent())
            .cursor(rune::Cursor::Pointer)
            .on_press(move |s: &mut S, tx: &mut rune::Tx| match &opens {
                Opens::Link => s.open_link(&value, tx),
                Opens::Folder => s.open_folder(&value, tx),
                Opens::Goal(id, kind) => s.open_goal(id, kind, &value, tx),
                Opens::Nothing => {}
            })
            .child(shown.color(tone(ACCENT, 0.85))),
    )
}

/// React `CARD_TEXT_BOX`, the box of a command and of its output: `max-h-48 overflow-auto
/// whitespace-pre-wrap break-all font-mono text-ui-10 leading-snug bg-panel/60 border
/// border-edge/40 rounded px-2 py-1.5`.
fn text_box(key: String, words: El) -> El {
    let rem = crate::style::mn_rem;
    col()
        .key(key)
        .w_full()
        .max_h(rem(12.0))
        .px(rem(0.5))
        .py(rem(0.375))
        .fill(tone(PANEL, 0.6))
        .border(1.0, tone(EDGE, 0.4))
        .radius(rem(0.25))
        .scroll(rune::ScrollSpec::default())
        .child(words)
}

/// The exact text of a command. The title of the row opens the command; here it is a text to read.
fn command_box(key: &str, command: &str) -> El {
    text_box(format!("{key}-command"), text(command.to_owned()).key("text").font(mono(10.0)).color(tone(TXT, 0.85)).wrap_anywhere())
}

/// The output box, with `mt-1 text-muted`. React `ClickableProcessOutput`: a URL, a spill or a path in the text is a button.
fn output_box<S: TimelineHost>(key: &str, output: &str) -> El {
    let accent = tone(ACCENT, 0.9);
    let mut words = text(output.to_owned()).key("text").font(mono(10.0)).color(tone(MUTED, 1.0)).wrap_anywhere();
    let links = S::output_links(output);
    if !links.is_empty() {
        words = words.spans(links.iter().map(|(r, _)| Span::new(r.start, r.end).color(accent)).collect::<Vec<_>>());
        for (range, target) in links {
            let label = if target.starts_with("spill://") {
                "Open spilled output".to_owned()
            } else if target.contains("://") {
                "Open in browser".to_owned()
            } else {
                format!("Open {target}")
            };
            words = words.link(Link::new(range, target).role("button").label(label).hover(LinkPaint::new().underline(accent)));
        }
        words = words.on_link(|s: &mut S, target: &str, tx: &mut Tx| {
            if target.contains("://") && !target.starts_with("file://") {
                s.open_link(target, tx);
            } else {
                s.open_goal("", "read_file", target, tx);
            }
        });
    }
    text_box(format!("{key}-output"), words).mt(crate::style::mn_rem(0.25))
}

/// The opened body of row `key` of call `id`: `mt-1 ml-5 pl-3 border-l border-edge/50 py-1.5 pr-3
/// bg-panel2/25 text-ui-11 text-muted space-y-1`. `None` when the call has nothing to show yet.
pub fn body<S: TimelineHost>(key: &str, id: &str, kind: &str, goal: &str, input: &Value, meta: &Value) -> Option<El> {
    let rem = crate::style::mn_rem;
    let f = facts(meta);
    let diff = edit_diff::EditDiff::of_metadata(meta).filter(|d| !d.patch.is_empty());
    let mut parts: Vec<El> = Vec::new();
    let goal = goal.trim();
    // The row of a write with a diff names the file, so its facts only repeat it.
    if diff.is_none() {
        if matches!(kind, "run_command" | "run_ipython" | "shell" | "bash" | "execute") && !goal.is_empty() {
            parts.push(command_box(key, goal));
        } else if !goal.is_empty() {
            let opens = match kind {
                _ if S::goal_opens(kind, goal) => Opens::Goal(id.to_owned(), kind.to_owned()),
                _ => Opens::Nothing,
            };
            parts.push(fact::<S>(field(kind), goal, opens));
        }
        if let Some(cwd) = input[marionette_wire::CWD_KEY].as_str() {
            parts.push(fact::<S>("cwd", cwd, Opens::Folder));
        }
    }
    if let Some(d) = &diff {
        parts.push(edit_diff::patch(&format!("{key}:diff"), &d.patch, d.truncated));
    }
    if let Some(code) = f["exit"].as_i64() {
        parts.push(fact::<S>("exit", &code.to_string(), Opens::Nothing));
    }
    let error = f["error"].as_str();
    if let Some(e) = error {
        let (shown, ink) = if end_of(meta) == End::Skipped { (e.to_owned(), tone(FAINT, 0.8)) } else { (format!("error: {e}"), tone(RISK, 1.0)) };
        parts.push(text(shown).key("error").font(UI_11).color(ink).mt(rem(0.25)).w_full().wrap_anywhere());
    }
    if let Some(out) = f["output"].as_str() {
        parts.push(output_box::<S>(key, out));
    }
    if let Some(uri) = f["spill"].as_str() {
        let label = f["chars"].as_u64().map_or_else(|| "Full output".to_owned(), |n| format!("Full output ({} chars)", thousands(n)));
        let uri = uri.to_owned();
        parts.push(
            el().key("spill")
                .self_start()
                .mt(rem(0.25))
                .role("button")
                .label(label.clone())
                .focusable(true)
                .press_on_return()
                .focus_ring(2.0, -2.0, crate::peek::accent())
                .cursor(rune::Cursor::Pointer)
                .on_press(move |s: &mut S, tx: &mut rune::Tx| crate::peek::open_spill(s, &uri, tx))
                .child(text(label).font(UI_11).color(tone(ACCENT, 0.85))),
        );
    }
    if error.is_none() && diff.is_none() {
        if let Some(job) = f["job"].as_str() {
            parts.push(fact::<S>("job", job, if S::goal_opens("job", job) { Opens::Link } else { Opens::Nothing }));
        }
        for k in ["found", "status"] {
            if let Some(v) = f[k].as_str() {
                parts.push(fact::<S>(k, v, Opens::Nothing));
            }
        }
        for (i, a) in f["artifacts"].as_array().into_iter().flatten().enumerate() {
            parts.push(artifact(i, a["type"].as_str().unwrap_or(""), a["headline"].as_str().unwrap_or("")));
        }
    }
    if parts.is_empty() {
        return None;
    }
    Some(
        row()
            .key(format!("{key}:card"))
            .w_full()
            .mt(rem(0.25))
            .pl(rem(1.25))
            .child(el().key("rule").w(1.0).self_stretch().fill(tone(EDGE, 0.5)))
            .child(col().key("facts").grow(1.0).min_w(0.0).pl(rem(0.75)).pr(rem(0.75)).py(rem(0.375)).gap(rem(0.25)).fill(tone(PANEL2, 0.25)).children(parts)),
    )
}

/// One artifact: `flex gap-2 py-0.5 border-t border-edge/30 mt-1`, its type chip and headline.
fn artifact(i: usize, kind: &str, headline: &str) -> El {
    let rem = crate::style::mn_rem;
    col()
        .key(format!("a{i}"))
        .w_full()
        .mt(rem(0.25))
        .child(el().key("line").w_full().h(1.0).fill(tone(EDGE, 0.3)))
        .child(
            row()
                .key("row")
                .w_full()
                .gap(rem(0.5))
                .py(rem(0.125))
                .center_y()
                .child(
                    el().key("type")
                        .px(rem(0.375))
                        .py(rem(0.125))
                        .radius(rem(0.25))
                        .fill(tone(PANEL2, 1.0))
                        .border(1.0, tone(EDGE, 0.5))
                        .child(text(kind.to_uppercase()).font(UI_10.lh(10.0)).color(tone(FAINT, 1.0)).single_line()),
                )
                .child(text(headline.to_owned()).key("headline").font(UI_11).color(tone(MUTED, 1.0)).single_line().truncate()),
        )
}

/// JavaScript `toLocaleString` of a count.
fn thousands(n: u64) -> String {
    let s = n.to_string();
    let mut out = String::new();
    for (i, c) in s.chars().enumerate() {
        if i > 0 && (s.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(c);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn meta(result: Value) -> Value {
        marionette_wire::tool_metadata(&result)
    }

    #[test]
    fn an_error_and_an_exit_code_are_failures_and_a_refusal_is_not() {
        assert_eq!(end_of(&meta(json!({"exit_code": 0, "output": "ok"}))), End::Plain);
        assert_eq!(end_of(&meta(json!({"exit_code": 2}))), End::Failed);
        assert_eq!(end_of(&meta(json!({"error": "no such file"}))), End::Failed);
        assert_eq!(end_of(&meta(json!({"error": "(SUPPRESSED: per-turn tool-call budget exhausted)"}))), End::Skipped);
        assert_eq!(end_of(&json!({"output": ""})), End::Plain);
    }

    #[test]
    fn the_row_end_reads_as_react() {
        let t = |r| meta_text(&meta(r));
        assert_eq!(t(json!({"duration_ms": 12.4, "exit_code": 0})).as_deref(), Some("12ms \u{b7} exit 0"));
        assert_eq!(t(json!({"duration_ms": 0, "error": "(SUPPRESSED: x)"})).as_deref(), Some("0ms \u{b7} blocked"));
        assert_eq!(t(json!({"error": "x"})).as_deref(), Some("error"));
        assert_eq!(t(json!({"artifacts": [{"type": "read", "headline": "Read 120 chars from a.md"}]})).as_deref(), Some("120 chars"));
        assert_eq!(t(json!({"artifacts": [{"type": "write", "headline": "Wrote 45 bytes"}]})).as_deref(), Some("45 B"));
        assert_eq!(t(json!({})), None);
    }

    #[test]
    fn counts_have_commas() {
        assert_eq!([thousands(7), thousands(1200), thousands(1_234_567)], ["7", "1,200", "1,234,567"]);
    }
}
