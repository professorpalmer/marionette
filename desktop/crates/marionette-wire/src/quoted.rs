//! The sent text of a user input with quotes (`webapp/src/lib/quotedInput.ts`).
//!
//! An input has two texts. The model text is plain Markdown: each quote as a blockquote, then
//! its reply, then the text of the composer. The literal text is the model text with layout
//! marks: one before each quote line that the quote feature wrote, and one before the text of
//! the composer. The literal text goes to the server as `original_text` and comes back on the
//! transcript row as `literal`. It never goes to the model.
//!
//! For each input: `parse_literal(compose_literal(input))` is `normal_input(input)`, and
//! `compose_message(input)` is the literal text with the marks removed.

/// A quote with the reply that belongs to it. The reply can be empty.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct QuoteItem {
    pub quote: String,
    pub reply: String,
}

/// The content of the composer: the quote items in their order, then the typed text.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct QuotedInput {
    pub items: Vec<QuoteItem>,
    pub text: String,
}

pub const QUOTE_LINE_MARK: char = '\u{FDD0}';
pub const TEXT_START_MARK: char = '\u{FDD1}';

pub fn has_layout_marks(text: &str) -> bool {
    text.contains(QUOTE_LINE_MARK) || text.contains(TEXT_START_MARK)
}

pub fn without_layout_marks(text: &str) -> String {
    text.chars().filter(|c| *c != QUOTE_LINE_MARK && *c != TEXT_START_MARK).collect()
}

/// A quote line as `as_blockquote` writes it: `>` alone, or `>`, a space and the text.
fn is_quote_line(line: &str) -> bool {
    line == ">" || line.starts_with("> ")
}

/// The line with its quote mark (`/^> ?/`) removed.
fn unquote(line: &str) -> &str {
    let rest = line.strip_prefix('>').unwrap_or(line);
    rest.strip_prefix(' ').unwrap_or(rest)
}

/// A Markdown blockquote: each line of the text gets the quote mark.
pub fn as_blockquote(text: &str) -> String {
    text.split('\n').map(|l| if l.is_empty() { ">".to_owned() } else { format!("> {l}") }).collect::<Vec<_>>().join("\n")
}

/// True for a message that starts with a quote line.
pub fn starts_with_quote(message: &str) -> bool {
    is_quote_line(message.split('\n').next().unwrap_or(""))
}

/// The white space of JavaScript `trim` and `\s`: also U+FEFF, and not U+0085.
pub fn is_space(c: char) -> bool {
    (c.is_whitespace() && c != '\u{85}') || c == '\u{FEFF}'
}

fn typed(text: &str) -> String {
    without_layout_marks(text).replace("\r\n", "\n").replace('\r', "\n")
}

/// An item as a send writes it, or none for a blank quote.
pub fn normal_item(quote: &str, reply: &str) -> Option<QuoteItem> {
    let text = typed(quote).trim_matches(is_space).to_owned();
    if text.is_empty() {
        return None;
    }
    // `/^(?:[ \t]*\n)+/`: blank lines before the reply go.
    let reply = typed(reply);
    let mut start = 0;
    for (i, c) in reply.char_indices() {
        match c {
            ' ' | '\t' => {}
            '\n' => start = i + 1,
            _ => break,
        }
    }
    let reply = reply[start..].trim_end_matches(is_space).to_owned();
    Some(QuoteItem { quote: text, reply })
}

/// An input as a send writes it. The typed text keeps its spaces and line ends. Blank text is "".
pub fn normal_input(input: &QuotedInput) -> QuotedInput {
    let items = input.items.iter().filter_map(|i| normal_item(&i.quote, &i.reply)).collect();
    let text = without_layout_marks(&input.text);
    QuotedInput { items, text: if text.trim_matches(is_space).is_empty() { String::new() } else { text } }
}

fn composed(input: &QuotedInput, marked: bool) -> String {
    let QuotedInput { items, text } = normal_input(input);
    let mut parts: Vec<String> = Vec::new();
    for item in &items {
        let quote = as_blockquote(&item.quote);
        parts.push(if marked { quote.split('\n').map(|l| format!("{QUOTE_LINE_MARK}{l}")).collect::<Vec<_>>().join("\n") } else { quote });
        if !item.reply.is_empty() {
            parts.push(item.reply.clone());
        }
    }
    // A message with no mark that starts with a quote line is an old quote message. The mark
    // says that the user typed this one.
    let mark = marked && (!items.is_empty() || starts_with_quote(text.trim_start_matches(is_space)));
    if !text.is_empty() {
        parts.push(if mark { format!("{TEXT_START_MARK}{text}") } else { text });
    }
    parts.join("\n\n")
}

/// The model text: for each item its quote as a blockquote, then its reply, then the typed text.
pub fn compose_message(input: &QuotedInput) -> String {
    composed(input, false)
}

/// The literal text: the model text with the layout marks.
pub fn compose_literal(input: &QuotedInput) -> String {
    composed(input, true)
}

/// The input of a literal text. The parser reads each text and does not fail.
pub fn parse_literal(literal: &str) -> QuotedInput {
    let text_at = literal.find(TEXT_START_MARK);
    let head = text_at.map_or(literal, |i| &literal[..i]);
    if !head.contains(QUOTE_LINE_MARK) {
        return normal_input(&QuotedInput { items: Vec::new(), text: literal.to_owned() });
    }
    struct Block<'a> {
        quote: Vec<&'a str>,
        reply: Vec<&'a str>,
    }
    let mut blocks: Vec<Block> = Vec::new();
    let mut loose: Vec<&str> = Vec::new();
    for line in head.split('\n') {
        if let Some(rest) = line.strip_prefix(QUOTE_LINE_MARK) {
            if blocks.last().is_none_or(|b| !b.reply.is_empty()) {
                blocks.push(Block { quote: Vec::new(), reply: Vec::new() });
            }
            blocks.last_mut().expect("pushed").quote.push(unquote(rest));
        } else if let Some(b) = blocks.last_mut() {
            b.reply.push(line);
        } else {
            loose.push(line);
        }
    }
    let mut items = Vec::new();
    let mut texts = vec![loose.join("\n").trim_matches(is_space).to_owned()];
    for b in &blocks {
        let reply = b.reply.join("\n");
        match normal_item(&b.quote.join("\n"), &reply) {
            Some(item) => items.push(item),
            None => texts.push(reply.trim_matches(is_space).to_owned()),
        }
    }
    let typed = text_at.map_or("", |i| &literal[i + TEXT_START_MARK.len_utf8()..]);
    let mut all: Vec<&str> = texts.iter().map(String::as_str).filter(|t| !t.is_empty()).collect();
    all.push(typed);
    normal_input(&QuotedInput { items, text: all.join("\n\n") })
}

/// One part of a user message on screen. A `Reply` is typed text that belongs to the quote
/// before it. A `Text` is the typed text of the composer.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SegmentKind {
    Quote,
    Reply,
    Text,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Segment {
    pub kind: SegmentKind,
    pub text: String,
}

fn seg(kind: SegmentKind, text: impl Into<String>) -> Segment {
    Segment { kind, text: text.into() }
}

/// A message with no layout mark: only quote lines at its start are quotes. The text after
/// them is one text run, unchanged.
fn unmarked_segments(message: &str) -> Vec<Segment> {
    let lines: Vec<&str> = message.split('\n').collect();
    let mut out = Vec::new();
    let mut at = 0;
    while at < lines.len() && is_quote_line(lines[at]) {
        let mut quote = Vec::new();
        while at < lines.len() && is_quote_line(lines[at]) {
            quote.push(unquote(lines[at]));
            at += 1;
        }
        out.push(seg(SegmentKind::Quote, quote.join("\n")));
        while at < lines.len() && lines[at].trim_matches(is_space).is_empty() {
            at += 1;
        }
    }
    if out.is_empty() {
        return vec![seg(SegmentKind::Text, message)];
    }
    if at < lines.len() {
        out.push(seg(SegmentKind::Text, lines[at..].join("\n")));
    }
    out
}

/// The composer content of a sent message that an edit opens (`sentComposerContent`): its quote
/// items from the literal text, and its typed text from the model text. None for a message with no
/// item, and for a model text that does not start with the items: the edit then opens the model
/// text as typed text.
pub fn sent_composer_content(literal: &str, model_text: &str) -> Option<QuotedInput> {
    let items = parse_literal(literal).items;
    if items.is_empty() {
        return None;
    }
    let text = sent_typed_text(&items, model_text)?;
    Some(QuotedInput { items, text })
}

/// The typed text of a sent message as the model got it, or none for a model text that does
/// not start with the items. Beside items it keeps the spaces and line ends at its end.
pub fn sent_typed_text(items: &[QuoteItem], model_text: &str) -> Option<String> {
    let quoted = compose_message(&QuotedInput { items: items.to_vec(), text: String::new() });
    let sent = model_text.trim_matches(is_space);
    if quoted.is_empty() || sent == quoted {
        return Some(if quoted.is_empty() { sent.to_owned() } else { String::new() });
    }
    model_text.trim_start_matches(is_space).strip_prefix(&format!("{quoted}\n\n")).map(str::to_owned)
}

/// A user message as the transcript shows it (`quoteSegments`): its quotes, their replies and
/// the typed text. `model_text` is the model text when `message` is the literal text.
pub fn segments(message: &str, model_text: Option<&str>) -> Vec<Segment> {
    if !has_layout_marks(message) {
        return unmarked_segments(message);
    }
    let literal = parse_literal(message);
    let text = model_text.and_then(|m| sent_typed_text(&literal.items, m)).unwrap_or(literal.text);
    let mut out = Vec::new();
    for item in literal.items {
        out.push(seg(SegmentKind::Quote, item.quote));
        if !item.reply.is_empty() {
            out.push(seg(SegmentKind::Reply, item.reply));
        }
    }
    if !text.is_empty() {
        out.push(seg(SegmentKind::Text, text));
    }
    out
}

/// True when the message shows at least one quote block.
pub fn has_quote(message: &str) -> bool {
    if has_layout_marks(message) { message.contains(QUOTE_LINE_MARK) } else { starts_with_quote(message) }
}

/// The quote preview of the composer and the reply card (`quotePreview`): no fence lines, no
/// backticks, whitespace collapsed, at most 240 characters.
pub fn preview(quote: &str) -> String {
    let lines: Vec<&str> = quote.split('\n').filter(|l| !l.starts_with("```")).collect();
    let flat: String = lines.join(" ").replace('`', "");
    let flat = flat.split(is_space).filter(|w| !w.is_empty()).collect::<Vec<_>>().join(" ");
    if flat.chars().count() > 240 {
        let cut: String = flat.chars().take(240).collect();
        format!("{}...", cut.trim_end())
    } else {
        flat
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn item(q: &str, r: &str) -> QuoteItem {
        QuoteItem { quote: q.into(), reply: r.into() }
    }

    #[test]
    fn the_literal_parses_back_to_the_input() {
        let inputs = [
            QuotedInput { items: vec![item("a quote", "my reply"), item("line 1\nline 2", "")], text: "typed".into() },
            QuotedInput { items: vec![item("  x  ", "\n\n  reply\n")], text: String::new() },
            QuotedInput { items: vec![], text: "> typed quote line".into() },
            QuotedInput { items: vec![item("q", "> a typed > line")], text: "t\n\n> also typed".into() },
            QuotedInput { items: vec![item("", "lost")], text: "only text".into() },
        ];
        for input in inputs {
            let literal = compose_literal(&input);
            assert_eq!(parse_literal(&literal), normal_input(&input), "{literal:?}");
            assert_eq!(without_layout_marks(&literal), compose_message(&input));
        }
        assert_eq!(normal_item("\u{FEFF}", "x"), None);
        // JavaScript `trim` keeps U+0085.
        assert_eq!(normal_item("\u{85}", "x"), Some(item("\u{85}", "x")));
    }

    #[test]
    fn the_model_text_is_markdown() {
        let input = QuotedInput { items: vec![item("a\nb", "why?")], text: "do it".into() };
        assert_eq!(compose_message(&input), "> a\n> b\n\nwhy?\n\ndo it");
    }

    #[test]
    fn segments_keep_each_reply_under_its_quote() {
        let input = QuotedInput { items: vec![item("one", "r1"), item("two", "")], text: "t".into() };
        let literal = compose_literal(&input);
        let kinds: Vec<_> = segments(&literal, Some(&compose_message(&input))).into_iter().map(|s| (s.kind, s.text)).collect();
        assert_eq!(
            kinds,
            vec![
                (SegmentKind::Quote, "one".into()),
                (SegmentKind::Reply, "r1".into()),
                (SegmentKind::Quote, "two".into()),
                (SegmentKind::Text, "t".into()),
            ]
        );
    }

    #[test]
    fn an_unmarked_message_has_quotes_only_at_its_start() {
        let s = segments("> q\n\nrest\n> not a quote", None);
        assert_eq!(s, vec![seg(SegmentKind::Quote, "q"), seg(SegmentKind::Text, "rest\n> not a quote")]);
        assert_eq!(segments("plain", None), vec![seg(SegmentKind::Text, "plain")]);
        // Typed text that starts with `>` has a mark and no quote item.
        let typed = compose_literal(&QuotedInput { items: vec![], text: "> typed".into() });
        assert!(!has_quote(&typed));
        assert_eq!(segments(&typed, None), vec![seg(SegmentKind::Text, "> typed")]);
    }

    #[test]
    fn the_preview_is_one_short_line() {
        assert_eq!(preview("```rust\nlet `x` = 1;\n```\n  more   text"), "let x = 1; more text");
        let long = "w ".repeat(200);
        assert!(preview(&long).ends_with("...") && preview(&long).chars().count() <= 243);
    }

    #[test]
    fn an_edit_opens_the_items_and_the_typed_text() {
        let input = QuotedInput {
            items: vec![QuoteItem { quote: "a line\n\n- a point".into(), reply: "Name the port.".into() }],
            text: "And the host.  \n".into(),
        };
        let model = compose_message(&input);
        let literal = compose_literal(&input);
        assert_eq!(sent_composer_content(&literal, &model), Some(input));
        assert_eq!(without_layout_marks(&literal), model);
        assert_eq!(sent_composer_content("plain", "plain"), None);
        // A row as the backend stores it.
        let literal = "\u{FDD0}> is what I found in the workspace.\n\u{FDD0}>\n\u{FDD0}> - The Rune client attaches to\n\nName the port too.\n\n\u{FDD1}And the host.";
        let got = sent_composer_content(literal, &without_layout_marks(literal)).expect("items");
        assert_eq!(got.items.len(), 1);
        assert_eq!(got.items[0].reply, "Name the port too.");
        assert_eq!(got.text, "And the host.");
    }
}
