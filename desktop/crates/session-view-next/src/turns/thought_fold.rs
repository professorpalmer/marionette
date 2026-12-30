//! A thought row inside a fold (React `ThinkingBlock` with `row`, `TranscriptList.tsx`): the
//! words "Thought 3s" and an 11 px chevron that shows on hover. A press opens the reasoning under
//! it at once, with no motion, and a second press shuts it.

use rune::{El, TextStyle, col, el, icon, row, text};

use super::Step;
use crate::TimelineHost;
use crate::palette::Pal;
use crate::style::{MN_CHEVRON_DOWN, MN_CHEVRON_RIGHT, MN_FOLD, MN_SANS, MN_TRACKING, mn_color, mn_rem};

/// `THOUGHT_SNAPSHOT_MIN` (`lib/turnProgress.ts`).
const SNAPSHOT_MIN: usize = 12;

/// `collapseRepeatedThoughtBlocks`: a text that is one paragraph said again and again is that
/// paragraph once.
fn collapse_repeated(text: &str) -> String {
    let t = text.trim();
    let parts: Vec<&str> = paragraphs(t);
    if parts.len() >= 2 && parts[0].chars().count() >= SNAPSHOT_MIN && parts.iter().all(|x| *x == parts[0]) {
        return parts[0].to_owned();
    }
    t.to_owned()
}

/// `text.split(/\n\s*\n/).map(trim).filter(Boolean)`.
fn paragraphs(t: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let mut start = 0;
    let lines: Vec<(usize, &str)> = t.split('\n').scan(0usize, |at, l| {
        let s = *at;
        *at += l.len() + 1;
        Some((s, l))
    }).collect();
    for (i, (at, l)) in lines.iter().enumerate() {
        if i > 0 && l.trim().is_empty() {
            let part = t[start..*at].trim();
            if !part.is_empty() {
                out.push(part);
            }
            start = *at;
        }
    }
    let part = t[start.min(t.len())..].trim();
    if !part.is_empty() {
        out.push(part);
    }
    out
}

/// `joinThoughtFoldText`: the texts of a run of thoughts, a repeat of the one before left out,
/// one blank line apart.
pub(crate) fn join_text<'a>(texts: impl IntoIterator<Item = &'a str>) -> String {
    let mut parts: Vec<String> = Vec::new();
    for raw in texts {
        let next = collapse_repeated(raw);
        if next.is_empty() || parts.last() == Some(&next) {
            continue;
        }
        parts.push(next);
    }
    collapse_repeated(&parts.join("\n\n"))
}

fn is_word(c: Option<&char>) -> bool {
    c.is_some_and(|c| c.is_ascii_alphanumeric() || *c == '_')
}

/// A bold mark with no partner goes away (a line that still streams). Between two words or two
/// spaces it is math.
fn unmark(line: &str) -> String {
    let chars: Vec<char> = line.chars().collect();
    let mut out = String::with_capacity(line.len());
    let mut i = 0;
    while i < chars.len() {
        let run = chars[i..].iter().take_while(|&&c| c == '*').count();
        if run >= 2 {
            let (before, after) = (i.checked_sub(1).and_then(|b| chars.get(b)), chars.get(i + 2));
            let space = |c: Option<&char>| c.is_some_and(|c| c.is_whitespace());
            let words = (is_word(before) || before == Some(&')')) && (is_word(after) || after.is_some_and(|c| "(+-.".contains(*c)));
            if run == 2 && (words || space(before) && space(after)) {
                out.push_str("**");
            }
        } else {
            out.push(chars[i]);
        }
        i += run.max(1);
    }
    out
}

/// `normalizePlainTextNarration` with `keepCode`: the reasoning with no marks of links, emphasis
/// and headings, for a text that Markdown draws. Code keeps each character.
fn plain_narration(text: &str) -> String {
    use pulldown_cmark::{Event, LinkType, Parser, Tag, TextMergeWithOffset};
    let raw = text.replace("\r\n", "\n");
    let parser = Parser::new_ext(&raw, markdown());
    let mut edits: Vec<(std::ops::Range<usize>, String)> = parser.reference_definitions().iter().map(|(_, def)| (def.span.clone(), String::new())).collect();
    // The open marks: where their text starts, and where it ends up to now.
    let mut open: Vec<(usize, usize)> = Vec::new();
    let (mut done, mut code) = (0, false);
    // Where the text of the last `[label][]` starts.
    let mut collapsed = None;
    for (event, at) in TextMergeWithOffset::new(parser.into_offset_iter()) {
        if at.end <= done {
            continue;
        }
        if matches!(event, Event::Start(Tag::Emphasis | Tag::Strong)) && is_plain(&raw, &at) {
            done = at.end;
        }
        // The end of the text of the marks around this one.
        if !matches!(event, Event::Start(_)) || done == at.end {
            let around = open.len().wrapping_sub(1 + usize::from(matches!(event, Event::End(_))));
            if let Some((_, to)) = open.get_mut(around) {
                *to = at.end.max(*to);
            }
        }
        if done == at.end {
            continue;
        }
        let part = &raw[at.clone()];
        let marks = |c: char| part.len() - part.trim_start_matches(c).len();
        let mark = match &event {
            Event::Start(Tag::Emphasis) => 1,
            Event::Start(Tag::Strong) => 2,
            Event::Start(Tag::Strikethrough) => marks('~').min(2),
            Event::Start(Tag::Link { link_type, .. }) if !matches!(link_type, LinkType::Autolink | LinkType::Email) => 1,
            Event::Start(Tag::Image { .. }) => 2,
            Event::Start(Tag::Heading { .. }) => marks('#'),
            _ => 0,
        };
        let line = raw[..at.start].rfind('\n').map_or(0, |i| i + 1);
        match event {
            Event::Start(tag) => {
                code |= matches!(tag, Tag::CodeBlock(_));
                let (mut from, mut to) = (at.start, at.start + mark);
                if mark > 0 && matches!(tag, Tag::Heading { .. }) {
                    to += raw[to..].len() - raw[to..].trim_start_matches([' ', '\t']).len();
                    // The spaces before the mark go too.
                    from = if raw[line..from].trim().is_empty() { line } else { from };
                }
                edits.push((from..to, String::new()));
                if let Tag::Link { link_type: LinkType::Collapsed, .. } | Tag::Image { link_type: LinkType::Collapsed, .. } = tag {
                    collapsed = Some(to);
                }
                open.push((to, to));
            }
            Event::End(tag) => {
                let (from, to) = open.pop().unwrap_or((at.end, at.end));
                code &= !matches!(tag, pulldown_cmark::TagEnd::CodeBlock);
                let mut end = at.start + part.trim_end_matches('\n').len();
                // The parser leaves the `[]` of `[label][]` out.
                if collapsed == Some(from) && matches!(tag, pulldown_cmark::TagEnd::Link | pulldown_cmark::TagEnd::Image) && raw[end..].starts_with("[]") {
                    end += 2;
                }
                let marked = edits.iter().any(|(r, _)| r.end == from && !r.is_empty());
                if to < end && (marked || matches!(tag, pulldown_cmark::TagEnd::Heading(_))) {
                    edits.push((to..end, String::new()));
                }
            }
            Event::Text(_) if !code => edits.push((at.clone(), unmark(part))),
            Event::HardBreak => edits.push((at.clone(), part.trim_start_matches([' ', '\\']).to_owned())),
            _ => {}
        }
    }
    edits.sort_by_key(|(r, _)| (r.start, r.end));
    let (mut out, mut from) = (String::with_capacity(raw.len()), 0);
    for (at, new) in edits.into_iter().filter(|(r, _)| !r.is_empty()) {
        out += &raw[from..at.start];
        out += &new;
        from = at.end;
    }
    out += &raw[from..];
    out.trim_start_matches('\n').trim_end().to_owned()
}

fn markdown() -> pulldown_cmark::Options {
    use pulldown_cmark::Options;
    Options::ENABLE_TABLES | Options::ENABLE_STRIKETHROUGH | Options::ENABLE_TASKLISTS | Options::ENABLE_FOOTNOTES
}

/// How much of a thought its shut line takes: more than the widest column shows.
const LINE: usize = 260;
/// How much of a thought the line reads: a live one is read again with each token.
const READ: usize = 2400;

/// Plain text on one line, with no list, quote, heading, code or table marks (`plainBlocks`,
/// `lib/plainNarration.ts`).
fn flat(text: &str) -> String {
    use pulldown_cmark::{Event, Parser, Tag, TagEnd, TextMergeWithOffset};
    let between = |tag: TagEnd| match tag {
        TagEnd::Emphasis | TagEnd::Strong | TagEnd::Strikethrough | TagEnd::Link | TagEnd::Image => "",
        TagEnd::TableCell => " ",
        _ => "\n",
    };
    let (mut out, mut code, mut done) = (String::with_capacity(text.len()), false, 0);
    for (event, at) in TextMergeWithOffset::new(Parser::new_ext(text, markdown()).into_offset_iter()) {
        if at.end <= done {
            continue;
        }
        match event {
            Event::Start(Tag::Emphasis | Tag::Strong) if is_plain(text, &at) => {
                out.push_str(&text[at.clone()]);
                done = at.end;
            }
            Event::Start(tag) => {
                code = matches!(tag, Tag::CodeBlock(_));
                out.push_str(between(tag.to_end()));
            }
            Event::End(tag) => {
                code = false;
                out.push_str(between(tag));
            }
            Event::Text(t) if !code => push_titles(&mut out, &t),
            Event::Text(t) | Event::Code(t) | Event::Html(t) | Event::InlineHtml(t) => out.push_str(&t),
            Event::SoftBreak | Event::HardBreak => out.push('\n'),
            _ => {}
        }
    }
    // A bullet character is a list mark that Markdown does not know.
    let words = out.lines().map(str::trim_start).flat_map(|l| l.strip_prefix('\u{2022}').unwrap_or(l).split_whitespace());
    words.collect::<Vec<_>>().join(" ")
}

/// Markdown reads these as bold or italic. In a thought they are math (`x**2 + y**2`) and names
/// (`__init__`), so they stay (`isPlain`).
fn is_plain(text: &str, at: &std::ops::Range<usize>) -> bool {
    let word = |c: char| c.is_ascii_alphanumeric() || c == '_';
    let name = text[at.clone()].strip_prefix("__").and_then(|t| t.strip_suffix("__"));
    text[..at.start].ends_with(word) || name.is_some_and(|n| !n.is_empty() && n.chars().all(word))
}

/// Two bold titles with nothing between them (Codex) are two titles (`GLUED_TITLES`).
fn push_titles(out: &mut String, text: &str) {
    let edge = |c: Option<char>| c.is_some_and(|c| c != '*' && !c.is_whitespace());
    let mut from = 0;
    for (i, glue) in text.match_indices("****") {
        let next = i + glue.len();
        if edge(text[..i].chars().next_back()) && edge(text[next..].chars().next()) {
            out.push_str(&text[from..i]);
            out.push(' ');
            from = next;
        }
    }
    out.push_str(&text[from..]);
}

/// At most `most` characters as a reader counts them: no accent or emoji is cut in half.
fn cut(text: &str, most: usize) -> &str {
    use unicode_segmentation::UnicodeSegmentation;
    text.grapheme_indices(true).nth(most).map_or(text, |(i, _)| &text[..i])
}

/// Claude, GPT and Gemini send a short summary of what they think, and its first words make a
/// good row. Each other model sends its raw notes: they start with the request of the user
/// again. The React app has the same rule (`sendsThoughtSummary`, `webapp/src/lib/thoughtLine.ts`):
/// change both together.
pub(crate) fn sends_summary(a: &opencode_kit::model::Assistant) -> bool {
    a.model.as_ref().is_some_and(|m| summary_model(&m.provider) || summary_model(&m.id))
}

fn summary_model(id: &str) -> bool {
    id.split([':', '/', '.']).any(|name| {
        let name = name.to_ascii_lowercase();
        let o_series = || name.strip_prefix('o').is_some_and(|n| n.starts_with(|c: char| c.is_ascii_digit()));
        ["claude", "gemini", "codex"].iter().any(|f| name.starts_with(f)) || name.starts_with("gpt-") && !name.starts_with("gpt-oss") || o_series()
    })
}

/// The first words of a run of finished thoughts, with no Markdown marks.
pub(crate) fn line<'a>(bodies: impl Iterator<Item = std::borrow::Cow<'a, str>>) -> String {
    let bodies: Vec<_> = bodies.collect();
    let text = join_text(bodies.iter().map(|b| b.as_ref()));
    cut(&flat(cut(&text, READ)), LINE).to_owned()
}

/// The verb and the time of a row with no words (`thoughtFoldLabel`): "Thinking" and "12s" while
/// the model thinks, then "Thought" and "for 12s". A time below 1 s does not show.
pub(crate) fn label(live: bool, ms: i64) -> (&'static str, String) {
    let time = if ms >= 1000 { crate::turns::elapsed(ms) } else { String::new() };
    match live {
        true => ("Thinking", time),
        false if time.is_empty() => ("Thought", time),
        false => ("Thought", format!("for {time}")),
    }
}

/// The time that a live thought runs, from its first token.
pub(crate) fn running_ms<S: TimelineHost>(s: &S, started: i64) -> i64 {
    if started > 0 { s.now_ms() - started } else { 0 }
}

/// `text-ui-11 leading-[1.65]` in the sans font of the fold.
const BODY: TextStyle = TextStyle::new(11.0, 400.0).lh(11.0 * 1.65).tracking(MN_TRACKING).family(MN_SANS);

/// The open reasoning, as plain text under its row. Owner change: React draws it in a box with a
/// left bar, an indent and a scroll cap (`pl-2.5 ml-1 border-l-2 max-h-[34dvh]`). Here the text
/// runs in the column at full height, `my-1` between paragraphs.
fn body<S: TimelineHost>(p: &Pal, src: &str) -> El {
    let ink = mn_color("#8b919ad9");
    let width = crate::style::mn_column_w();
    let style = crate::style::markdown_style(p, ink, width).body_font(BODY).paragraph_margin(0.0, mn_rem(0.25)).muted(ink);
    let md = crate::style::markdown_styled::<S, (&[std::ops::Range<usize>], rune_kit::Highlight)>(p, src, 0.0, false, style, Vec::new(), Vec::new(), None, &[], None, None);
    col().key("thought-body").mt(mn_rem(0.125)).w_full().min_w(0.0).pb(1.0).child(md)
}

/// The key of the thought row at step `at` of the rows of fold `fold`. It starts with `r-`, as
/// each thought disclosure does, so the memo of a group row (`RowMemoContext::tools_aux`) sees a
/// press on it.
pub(crate) fn key(fold: &str, at: usize) -> String {
    format!("r-{fold}:w{at}")
}

/// The row of a run of thoughts `steps`. `key`: the element key and the disclosure it opens.
/// `live`: the turn still runs.
pub(crate) fn view<S: TimelineHost>(s: &S, p: &Pal, key: &str, steps: &[Step], live: bool) -> El {
    let ms: i64 = steps.iter().map(|st| match st {
        Step::Thought { took_ms: Some(ms), .. } => (*ms).max(0),
        _ => 0,
    }).sum();
    let streaming = live && steps.iter().any(|st| matches!(st, Step::Thought { took_ms: None, .. }));
    let bodies: Vec<std::borrow::Cow<'_, str>> = steps.iter().filter_map(|st| match st {
        Step::Thought { body, .. } => Some(body.as_cow()),
        _ => None,
    }).collect();
    let raw = join_text(bodies.iter().map(|b| b.as_ref()));
    let first = match steps.first() {
        Some(Step::Thought { started, summary, .. }) => Some((*started, *summary)),
        _ => None,
    };
    let (started, summary) = first.unwrap_or_default();
    let (lead, time) = label(streaming, if streaming { running_ms(s, started) } else { ms });
    let name = if time.is_empty() || streaming { lead.to_owned() } else { format!("{lead} {time}") };
    let open = crate::disclosure::is_open(s, key, false);
    let words = if summary && !streaming && !open { line(bodies.iter().cloned()) } else { String::new() };
    // `if (!text || !text.trim()) return null`.
    if raw.trim().is_empty() {
        return el().key(key.to_owned());
    }
    let glyph = if open { &MN_CHEVRON_DOWN } else { &MN_CHEVRON_RIGHT };
    let chevron = el().key("chevron").size(11.0, 11.0).child(icon(glyph, 11.0).color(mn_color("#8b919a80")));
    let toggle = key.to_owned();
    let button = row()
        .key("trigger")
        .role("button")
        .label(if words.is_empty() { name } else { format!("{name}: {words}") })
        .expanded(open)
        .min_w(0.0)
        .gap(mn_rem(0.25))
        .center_y()
        .cursor(rune::Cursor::Pointer)
        .hover_group_pointer()
        .on_press(move |s: &mut S, tx: &mut rune::Tx| {
            // React flips `expanded` with no transition.
            tx.instant();
            let open = crate::disclosure::is_open(s, &toggle, false);
            crate::disclosure::set_open(s, &toggle, !open);
            crate::disclosure::anchor(s, tx, !open, &toggle, &toggle);
        });
    let holder = col().key(key.to_owned()).w_full().min_w(0.0).pt(2.0).pb(1.8);
    if words.is_empty() {
        let verb = if streaming { crate::working::shimmer(s, p, lead, MN_FOLD).key("thinking") } else { crate::style::mn_fold_words(lead, "") };
        let row_words = row().key("label").gap(mn_rem(0.25)).center_y().min_w(0.0).child(verb).children((!time.is_empty()).then(|| crate::style::mn_fold_time(&time)));
        // Open, the text is under the row, so a press at the same place shuts it.
        return holder.child(row().w_full().min_w(0.0).child(button.max_w_full().child(row_words).child(chevron))).children(open.then(|| body::<S>(p, &plain_narration(&raw))));
    }
    let shown = text(words).key("words").font(MN_FOLD).color(mn_color("#8b919abf")).group_color(mn_color("#9aa1ab")).single_line().truncate_fade().shrink().min_w(0.0);
    holder.child(row().w_full().min_w(0.0).child(button.max_w_full().child(shown).child(chevron)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn narration_drops_markdown_chrome() {
        assert_eq!(plain_narration("## Plan:\n**Read** `a.py` and [the doc](x.md).\n"), "Plan:\nRead `a.py` and the doc.");
        assert_eq!(plain_narration("an *emphasis* here, a*b*c stays"), "an emphasis here, a*b*c stays");
        assert_eq!(plain_narration("\n\nx  \n"), "x");
        assert_eq!(plain_narration("  # Title ##\n# C#\n#tag\n##\nx"), "Title\nC#\n#tag\n\nx");
        assert_eq!(plain_narration("see [a](https://x.y/a_(b)) and \"*hi*\"[](x.md)"), "see a and \"hi\"");
        assert_eq!(plain_narration("[a](x.md)[] b"), "a[] b");
        assert_eq!(plain_narration("[d][] and [d]\n\n[d]: x.md"), "d and d");
        assert_eq!(plain_narration("See [the *doc*][d] now.\n\n[d]: x.md"), "See the doc now.");
        assert_eq!(plain_narration("Title\n===\n- # a\n- **b**  \n  c"), "Title\n- a\n- b\n  c");
        assert_eq!(plain_narration("![shot](a.png) ok"), "shot ok");
        assert_eq!(plain_narration("***both*** and **one****two**"), "both and onetwo");
        assert_eq!(plain_narration("**Still streams"), "Still streams");
        assert_eq!(plain_narration("it ends **"), "it ends");
        for same in ["compute 2 * 3 * 4 now", "compute 2**3 and 4 ** 5 here", "2**3 and 4**5", "rename my__var__name in __init__"] {
            assert_eq!(plain_narration(same), same);
        }
        for same in ["pass `**kwargs` and `*args*` on", "`# comment` explains", "use ``a`b`` here", "use `` `a` `` here"] {
            assert_eq!(plain_narration(same), same);
        }
        assert_eq!(plain_narration("**use `a**b` now**"), "use `a**b` now");
        assert_eq!(plain_narration("2**-1 and x**.5"), "2**-1 and x**.5");
        assert_eq!(plain_narration("__two words__ and ~~old~~"), "two words and old");
        assert_eq!(plain_narration("\u{5148}**\u{68c0}\u{67e5}**\u{6587}\u{4ef6}"), "\u{5148}\u{68c0}\u{67e5}\u{6587}\u{4ef6}");
    }

    #[test]
    fn an_open_thought_keeps_its_code() {
        let src = "**Plan** with `__init__`:\n\n```py\n# install deps\ndef f(a, **kwargs):\n    handlers[name](event)\n```\n## Then";
        assert_eq!(plain_narration(src), src.replace("**Plan**", "Plan").replace("## Then", "Then"));
    }

    #[test]
    fn a_shut_line_is_the_first_words() {
        let l = |t: &'static str| line([std::borrow::Cow::Borrowed(t)].into_iter());
        assert_eq!(l("Already seeing issues:\n\n- **Sidebar** has 14 items\n- Modal"), "Already seeing issues: Sidebar has 14 items Modal");
        assert_eq!(l("\n  "), "");
        assert_eq!(l("```python\nimport os\n```\nThen I run it"), "import os Then I run it");
        assert_eq!(l("> first line\n>\n> second line"), "first line second line");
        assert_eq!(l(">> nested\n>tight\n\n`>=` is code\n```\n>>> x\n```"), "nested tight >= is code >>> x");
        assert_eq!(l("Checking the config file.\n\nChecking the config file."), "Checking the config file.");
        assert_eq!(l("| File | Change |\n| --- | --- |\n| a.ts | rename |"), "File Change a.ts rename");
        assert_eq!(l("---"), "");
        assert_eq!(l("Intro\n\u{2022}\nrest"), "Intro rest");
        // Code keeps its characters, but not its runs of spaces.
        assert_eq!(l("Setup:\n```py\n# install deps\n- x  = 1\n```\n`-` means read\tstdin"), "Setup: # install deps - x = 1 - means read stdin");
        assert_eq!(l("**One****Two** and x**2 + y**2 in __init__ with ``a ` b`` and **a `**` b**"), "One Two and x**2 + y**2 in __init__ with a ` b and a ** b");
        assert_eq!(l(&"e\u{301}".repeat(600).leak()[..]), "e\u{301}".repeat(LINE));
        assert_eq!(l(&"\u{1f600}".repeat(600).leak()[..]).chars().count(), LINE);
    }

    #[test]
    fn only_claude_gpt_and_gemini_send_summaries() {
        for id in ["claude-opus-5-5", "anthropic/claude-sonnet-5-5", "claude-fable-5-high", "us.anthropic.claude-sonnet-4-5-20250929-v1:0", "gpt-6.1-sol", "o3", "gemini-3.8-flash"] {
            assert!(summary_model(id), "{id}");
        }
        for id in ["deepseek-v4.1-flash", "kimi-k3.2-flash", "glm-5.3", "openai/gpt-oss-120b", "deepseek/deepseek-r2-distill-o3", ""] {
            assert!(!summary_model(id), "{id}");
        }
    }

    #[test]
    fn join_drops_repeats() {
        assert_eq!(join_text(["one thought here", "one thought here", "two"]), "one thought here\n\ntwo");
        assert_eq!(join_text(["same paragraph x\n\nsame paragraph x"]), "same paragraph x");
        assert_eq!(join_text(["", "  "]), "");
    }

    #[test]
    fn labels_follow_react() {
        assert_eq!(label(true, 12_000), ("Thinking", "12s".to_owned()));
        assert_eq!(label(true, 400), ("Thinking", String::new()));
        assert_eq!(label(false, 999), ("Thought", String::new()));
        assert_eq!(label(false, 3000), ("Thought", "for 3s".to_owned()));
    }
}
