//! The Markdown of a worker instruction (`WorkerInstruction.tsx`: `ReactMarkdown` with
//! `remarkGfm` and `skipHtml`), drawn with the `.swarm-instruction-prose` rules of `index.css`.
//!
//! `pulldown-cmark` reads the CommonMark, the tables, the task items and the strikethrough. This
//! file adds the URL literals of GFM. Raw HTML is dropped, as with `skipHtml`.
//!
//! - A link draws as a link only when the app can open it (`MarkdownLink` with a `none` kind
//!   is plain text). A press opens it as `openAgentLink` does.
//! - An image is its alt text, or "Image reference".

use marionette_ui::links;
use marionette_ui::tokens::colors;
use marionette_ui::{Action, ShellHost};
use pulldown_cmark::{Event, LinkType, Options, Parser, Tag, TagEnd, TextMergeStream};
use rune::{El, Span, Tx, col, el, row, text};
use serde_json::{Value, json};

use crate::{code, sans};

/// One block of the prose.
#[derive(Clone, Debug, PartialEq)]
pub(crate) enum Block {
    Heading(Inline),
    Para(Inline),
    Code(String),
    Quote(Vec<Block>),
    Rule,
    /// `start`: the number of the first item of an ordered list.
    List { start: Option<u64>, items: Vec<Item> },
    /// The header row, then the body rows.
    Table(Vec<Vec<Inline>>),
}

#[derive(Clone, Debug, Default, PartialEq)]
pub(crate) struct Item {
    /// `[ ]` or `[x]` at the start of a GFM task item.
    pub task: Option<bool>,
    pub blocks: Vec<Block>,
}

/// The text of one inline run, its style marks and its link ranges (byte ranges of `text`).
#[derive(Clone, Debug, Default, PartialEq)]
pub(crate) struct Inline {
    pub text: String,
    pub marks: Vec<(usize, usize, Mark)>,
    pub links: Vec<(usize, usize, String)>,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub(crate) enum Mark {
    Strong,
    Em,
    Code,
}

impl Inline {
    fn link(&mut self, start: usize, end: usize, href: String) {
        if links::link_opens(&href) {
            self.links.push((start, end, href));
        }
    }

    /// Links the URL literals of GFM (`https://`, `http://`, `www.`) in the text from byte `i`.
    fn link_literals(&mut self, mut i: usize) {
        while let Some(at) = ["https://", "http://", "www."].iter().filter_map(|p| self.text[i..].find(p)).min().map(|at| i + at) {
            let free = self.text[..at].chars().next_back().is_none_or(|p| p.is_whitespace() || matches!(p, '(' | '*' | '_' | '~'));
            let end = at + url_end(&self.text[at..]);
            let url = &self.text[at..end];
            if free && url.len() > 4 && url.contains('.') {
                let href = if url.starts_with("www.") { format!("http://{url}") } else { url.to_owned() };
                self.link(at, end, href);
                i = end;
            } else {
                i = at + 4;
            }
        }
    }
}

/// The end of a URL literal of GFM: no trailing punctuation and no `)` without its `(`.
fn url_end(s: &str) -> usize {
    let mut end = s.find(|c: char| c.is_whitespace() || c == '<').unwrap_or(s.len());
    loop {
        let t = &s[..end];
        match t.chars().last() {
            Some('?' | '!' | '.' | ',' | ':' | '*' | '_' | '~' | '\'' | '"' | ';') => end -= 1,
            Some(')') if t.matches(')').count() > t.matches('(').count() => end -= 1,
            _ => return end,
        }
    }
}

/// The deepest nesting of quotes, lists and items that draws. The text of a deeper one goes into
/// the last container, so a hostile brief cannot exhaust the stack.
const MAX_DEPTH: usize = 24;

/// Reads the blocks of `src`.
pub(crate) fn parse(src: &str) -> Vec<Block> {
    let options = Options::ENABLE_TABLES | Options::ENABLE_TASKLISTS | Options::ENABLE_STRIKETHROUGH;
    let mut r = Reader::default();
    for event in TextMergeStream::new(Parser::new_ext(src, options)) {
        r.read(event);
    }
    r.top
}

/// An open quote, list or list item.
enum Open {
    Quote(Vec<Block>),
    List(Option<u64>, Vec<Item>),
    Item(Item),
}

#[derive(Default)]
struct Reader {
    top: Vec<Block>,
    open: Vec<Open>,
    /// The open containers past `MAX_DEPTH`.
    over: usize,
    /// The open text run, and the start of each open mark, link (with its target) and image in it.
    run: Inline,
    starts: Vec<(usize, String)>,
    links: usize,
    images: usize,
    code: Option<String>,
    rows: Vec<Vec<Inline>>,
}

impl Reader {
    fn put(&mut self, b: Block) {
        match self.open.last_mut() {
            Some(Open::Quote(bs)) => bs.push(b),
            Some(Open::Item(item)) => item.blocks.push(b),
            // A list holds only items.
            Some(Open::List(..)) | None => self.top.push(b),
        }
    }

    /// Ends the open text run as a paragraph. The text of a tight item has no paragraph event.
    fn flush(&mut self) {
        let run = std::mem::take(&mut self.run);
        if !run.text.is_empty() {
            self.put(Block::Para(run));
        }
    }

    fn open(&mut self, c: Open) {
        self.flush();
        // A list opens only with room for its items.
        let need = if matches!(c, Open::List(..)) { 2 } else { 1 };
        if self.over > 0 || self.open.len() + need > MAX_DEPTH {
            self.over += 1;
        } else {
            self.open.push(c);
        }
    }

    fn close(&mut self) {
        self.flush();
        if self.over > 0 {
            self.over -= 1;
            return;
        }
        match self.open.pop() {
            Some(Open::Quote(bs)) => self.put(Block::Quote(bs)),
            Some(Open::List(start, items)) => self.put(Block::List { start, items }),
            Some(Open::Item(item)) => {
                if let Some(Open::List(_, items)) = self.open.last_mut() {
                    items.push(item);
                }
            }
            None => {}
        }
    }

    /// An image shows its alt text only, with no marks.
    fn mark(&mut self, start: usize, m: Mark) {
        if self.images == 0 {
            self.run.marks.push((start, self.run.text.len(), m));
        }
    }

    fn read(&mut self, event: Event) {
        let start = self.run.text.len();
        match event {
            Event::Start(tag) => self.start(tag),
            Event::End(tag) => self.end(tag),
            Event::Text(t) => match &mut self.code {
                Some(code) => code.push_str(&t),
                None => {
                    self.run.text.push_str(&t);
                    if self.links + self.images == 0 {
                        self.run.link_literals(start);
                    }
                }
            },
            Event::Code(t) => {
                self.run.text.push_str(&t);
                self.mark(start, Mark::Code);
            }
            // A soft break stays a line break (`white-space: pre-wrap`).
            Event::SoftBreak | Event::HardBreak => self.run.text.push('\n'),
            Event::Rule => {
                self.flush();
                self.put(Block::Rule);
            }
            Event::TaskListMarker(done) => {
                if self.over == 0
                    && let Some(Open::Item(item)) = self.open.last_mut()
                {
                    item.task = Some(done);
                }
            }
            // `skipHtml` drops raw HTML. The options of the other events are off.
            _ => {}
        }
    }

    fn start(&mut self, tag: Tag) {
        let at = self.run.text.len();
        match tag {
            Tag::BlockQuote(_) => self.open(Open::Quote(Vec::new())),
            Tag::List(start) => self.open(Open::List(start, Vec::new())),
            Tag::Item => self.open(Open::Item(Item::default())),
            Tag::CodeBlock(_) => {
                self.flush();
                self.code = Some(String::new());
            }
            Tag::TableHead | Tag::TableRow => self.rows.push(Vec::new()),
            Tag::Paragraph | Tag::Heading { .. } | Tag::HtmlBlock | Tag::Table(_) => self.flush(),
            Tag::Strong | Tag::Emphasis => self.starts.push((at, String::new())),
            Tag::Link { link_type, dest_url, .. } => {
                self.links += 1;
                self.starts.push((at, if link_type == LinkType::Email { format!("mailto:{dest_url}") } else { dest_url.into_string() }));
            }
            Tag::Image { .. } => {
                self.images += 1;
                self.starts.push((at, String::new()));
            }
            // Rune spans have no line through: the text of a strikethrough stays and its marks go.
            _ => {}
        }
    }

    fn end(&mut self, tag: TagEnd) {
        match tag {
            TagEnd::BlockQuote(_) | TagEnd::List(_) | TagEnd::Item => self.close(),
            TagEnd::Paragraph => self.flush(),
            TagEnd::Heading(_) => {
                let run = std::mem::take(&mut self.run);
                self.put(Block::Heading(run));
            }
            TagEnd::CodeBlock => {
                let code = self.code.take().unwrap_or_default();
                self.put(Block::Code(code.strip_suffix('\n').unwrap_or(&code).to_owned()));
            }
            TagEnd::TableCell => {
                let cell = std::mem::take(&mut self.run);
                if let Some(row) = self.rows.last_mut() {
                    row.push(cell);
                }
            }
            TagEnd::Table => {
                let rows = std::mem::take(&mut self.rows);
                self.put(Block::Table(rows));
            }
            TagEnd::Strong | TagEnd::Emphasis => {
                let (start, _) = self.starts.pop().unwrap_or_default();
                self.mark(start, if tag == TagEnd::Strong { Mark::Strong } else { Mark::Em });
            }
            TagEnd::Link => {
                self.links -= 1;
                let (start, href) = self.starts.pop().unwrap_or_default();
                if self.images == 0 {
                    self.run.link(start, self.run.text.len(), href);
                }
            }
            TagEnd::Image => {
                self.images -= 1;
                // `img: ({ alt }) => <span>{alt || 'Image reference'}</span>`.
                let (start, _) = self.starts.pop().unwrap_or_default();
                if self.images == 0 && self.run.text.len() == start {
                    self.run.text.push_str("Image reference");
                }
            }
            _ => {}
        }
    }
}

/// `openAgentLink`: a URL opens in the Browser card, a job in the Jobs card, a file in the
/// editor (the same routes as the timeline links of the app).
fn open<S: ShellHost>(s: &mut S, href: &str, tx: &mut Tx) {
    let href = href.trim();
    if links::is_external_url(href) {
        tx.instant();
        s.act(Action::Local(marionette_ui::shell::BROWSER_URL.into(), Value::String(href.to_owned())));
        s.act(Action::Board(marionette_ui::BoardOp::Open("browser".into())));
    } else if links::is_job_id(href) {
        tx.instant();
        s.act(Action::Local(marionette_ui::shell::OPEN_JOB_ARTIFACT.into(), json!(false)));
        s.act(Action::Local(marionette_ui::shell::OPEN_JOB.into(), Value::String(href.to_owned())));
        s.act(Action::Board(marionette_ui::BoardOp::Open("swarm".into())));
    } else if let Some(req) = links::file_target(href).and_then(|t| links::open_request(&t)) {
        tx.instant();
        s.act(Action::Local(marionette_ui::shell::OPEN_FILE.into(), req));
    }
}

/// `font-size: ui-12; line-height: 1.7`.
const SIZE: f32 = 12.0;
const LH: f32 = SIZE * 1.7;
/// `code, pre`: `ui-11` mono.
const CODE: f32 = 11.0;

/// One run of inline text with its marks and its links.
fn run<S: ShellHost>(key: String, ir: &Inline, weight: f32, color: rune::Color, lh: f32) -> El {
    let c = colors();
    let spans: Vec<Span> = ir
        .marks
        .iter()
        .map(|(a, b, m)| match m {
            // `strong`: the bold weight of the browser.
            Mark::Strong => Span::new(*a, *b).weight(700.0),
            Mark::Em => Span::new(*a, *b).italic(),
            // `code`: `bg-panel2`, `rounded-[3px]`, `padding: 1px 3px`.
            Mark::Code => Span::new(*a, *b).mono().size(CODE).bg(c.panel2, 2.0),
        })
        .chain(ir.links.iter().map(|(a, b, _)| Span::new(*a, *b).color(c.accent).underline(c.accent)))
        .collect();
    let mut t = text(ir.text.clone()).key(key).font(sans(SIZE, weight, lh)).color(color).spans(spans).wrap().w_full();
    for (a, b, href) in &ir.links {
        t = t.link(rune::Link::new(*a..*b, href.clone()).href(href.clone()));
    }
    if !ir.links.is_empty() {
        t = t.on_link(|s: &mut S, id: &str, tx: &mut Tx| open(s, id, tx));
    }
    t
}

/// The CSS margins of a block (top, bottom): collapsed between siblings, 0 at the ends.
fn margins(b: &Block, in_item: bool) -> (f32, f32) {
    match b {
        Block::Para(_) if in_item => (0.0, 4.0),
        Block::Para(_) => (0.0, 12.0),
        Block::Heading(_) => (16.0, 6.0),
        Block::List { .. } => (8.0, 12.0),
        Block::Code(_) | Block::Quote(_) => (10.0, 10.0),
        // `<hr>`: 0.5em.
        Block::Rule => (6.0, 6.0),
        Block::Table(_) => (0.0, 0.0),
    }
}

/// The blocks of one container, with collapsed margins.
fn stack<S: ShellHost>(key: &str, bs: &[Block], color: rune::Color, in_item: bool) -> El {
    let mut out = col().key(key.to_owned()).w_full().min_w(0.0);
    let mut prev: Option<f32> = None;
    for (i, b) in bs.iter().enumerate() {
        let (top, bottom) = margins(b, in_item);
        let gap = prev.map_or(0.0, |p| p.max(top));
        out = out.child(block::<S>(format!("{key}-{i}"), b, color).mt(gap));
        prev = Some(bottom);
    }
    out
}

fn block<S: ShellHost>(key: String, b: &Block, color: rune::Color) -> El {
    let c = colors();
    match b {
        Block::Para(t) => run::<S>(key, t, 400.0, color, LH),
        // `h1-h4`: ui-12, weight 650, line height 1.45, `text-txt`.
        Block::Heading(t) => run::<S>(key, t, 650.0, c.txt, SIZE * 1.45),
        Block::Code(t) => col()
            .key(key.clone())
            .w_full()
            .min_w(0.0)
            .padding(9.0)
            .radius(5.0)
            .border(1.0, c.edge)
            .fill(c.bg)
            .child(text(t.clone()).key(format!("{key}-text")).font(code(CODE, 400.0, CODE * 1.7)).color(color).wrap().w_full()),
        // `border-left: 2px edge2; padding-left: 10px; text-muted`.
        Block::Quote(inner) => row()
            .key(key.clone())
            .w_full()
            .min_w(0.0)
            .child(el().key(format!("{key}-bar")).w(2.0).h_full().fill(c.edge2))
            .child(col().key(format!("{key}-body")).grow(1.0).min_w(0.0).pl(10.0).child(stack::<S>(&format!("{key}-q"), inner, c.muted, false))),
        Block::Rule => el().key(key).w_full().h(1.0).fill(c.edge),
        Block::List { start, items } => {
            let mut list = col().key(key.clone()).w_full().min_w(0.0);
            for (n, item) in items.iter().enumerate() {
                let mark = match start {
                    Some(s) => format!("{}.", s + n as u64),
                    None => "\u{2022}".to_owned(),
                };
                // `padding-left: 20px` on the list, `2px` on the item, the marker outside.
                let mut body = row().key(format!("{key}-{n}-row")).w_full().min_w(0.0).gap(6.0);
                if let Some(done) = item.task {
                    body = body.child(
                        el().key(format!("{key}-{n}-box"))
                            .size(10.0, 10.0)
                            .mt((LH - 10.0) / 2.0)
                            .radius(2.0)
                            .border(1.0, c.edge2)
                            .fill(if done { c.accent } else { rune::Color::TRANSPARENT }),
                    );
                }
                let content = stack::<S>(&format!("{key}-{n}-b"), &item.blocks, color, true);
                list = list.child(
                    row()
                        .key(format!("{key}-{n}"))
                        .w_full()
                        .min_w(0.0)
                        .mt(if n == 0 { 0.0 } else { 5.0 })
                        // `list-style: disc` stays on a task item too: the CSS does not remove it.
                        .child(row().key(format!("{key}-{n}-mark")).w(20.0).justify_end().pr(6.0).child(text(mark).key("mark").font(sans(SIZE, 400.0, LH)).color(color).single_line()))
                        .child(col().key(format!("{key}-{n}-col")).grow(1.0).min_w(0.0).pl(2.0).child(body.child(content.grow(1.0)))),
                );
            }
            list
        }
        // `th, td`: `border: 1px solid edge; padding: 5px 7px`.
        Block::Table(rows) => {
            let mut table = col().key(key.clone()).w_full().min_w(0.0).border(1.0, c.edge);
            for (r, cells) in rows.iter().enumerate() {
                let mut line = row().key(format!("{key}-r{r}")).w_full().min_w(0.0);
                for (k, cell) in cells.iter().enumerate() {
                    line = line.child(
                        col()
                            .key(format!("{key}-r{r}-c{k}"))
                            .grow(1.0)
                            .min_w(0.0)
                            .px(7.0)
                            .py(5.0)
                            .border(0.5, c.edge)
                            .child(run::<S>(format!("{key}-r{r}-c{k}-t"), cell, if r == 0 { 700.0 } else { 400.0 }, color, LH)),
                    );
                }
                table = table.child(line);
            }
            table
        }
    }
}

/// The prose of `src` (`.swarm-instruction-prose` content).
pub(crate) fn view<S: ShellHost>(key: &str, src: &str) -> El {
    stack::<S>(key, &parse(src), colors().txt, false)
}

#[cfg(test)]
mod tests {
    use super::*;

    impl From<&str> for Inline {
        fn from(text: &str) -> Self {
            Self { text: text.into(), ..Self::default() }
        }
    }

    /// The text of the one paragraph of `src`.
    fn inline(src: &str) -> Inline {
        match parse(src).as_slice() {
            [Block::Para(i)] => i.clone(),
            b => panic!("{b:?}"),
        }
    }

    #[test]
    fn blocks_of_a_task_brief() {
        let src = "# Goal\nFix the parser.\nSecond line\n\n- one\n- [x] two\n  more\n\n1. first\n2. second\n\n```rust\nlet a = 1;\n```\n\n> quoted\n\n---\n\n| a | b |\n| - | :-: |\n| 1 | 2 |\n";
        // A brief with Windows line ends reads the same.
        for src in [src.to_owned(), src.replace('\n', "\r\n")] {
            let b = parse(&src);
            assert_eq!(b[0], Block::Heading("Goal".into()));
            assert_eq!(b[1], Block::Para("Fix the parser.\nSecond line".into()));
            let Block::List { start: None, items } = &b[2] else { panic!("{:?}", b[2]) };
            assert_eq!(items.len(), 2);
            assert_eq!(items[1].task, Some(true));
            assert_eq!(items[1].blocks, vec![Block::Para("two\nmore".into())]);
            assert!(matches!(&b[3], Block::List { start: Some(1), items } if items.len() == 2));
            assert_eq!(b[4], Block::Code("let a = 1;".into()));
            assert_eq!(b[5], Block::Quote(vec![Block::Para("quoted".into())]));
            assert_eq!(b[6], Block::Rule);
            assert_eq!(b[7], Block::Table(vec![vec!["a".into(), "b".into()], vec!["1".into(), "2".into()]]));
        }
    }

    #[test]
    fn a_setext_heading_and_skipped_html() {
        assert_eq!(parse("Title\n=====\n\n<div>\nraw\n</div>\n\ntext"), vec![Block::Heading("Title".into()), Block::Para("text".into())]);
        assert_eq!(parse("## Head ##"), vec![Block::Heading("Head".into())]);
        assert_eq!(parse("#nohash"), vec![Block::Para("#nohash".into())]);
    }

    #[test]
    fn a_nested_list_and_a_list_after_text() {
        let b = parse("Steps:\n- a\n  - b\n- c");
        assert_eq!(b[0], Block::Para("Steps:".into()));
        let Block::List { items, .. } = &b[1] else { panic!() };
        assert_eq!(items.len(), 2);
        assert!(matches!(&items[0].blocks[1], Block::List { items, .. } if items.len() == 1));
    }

    #[test]
    fn inline_marks_and_code() {
        let i = inline("Use **bold** and _em_ with `a*b`");
        assert_eq!(i.text, "Use bold and em with a*b");
        assert_eq!(i.marks, vec![(4, 8, Mark::Strong), (13, 15, Mark::Em), (21, 24, Mark::Code)]);
        // `_` inside a word is text.
        assert_eq!(inline("snake_case_name").text, "snake_case_name");
        assert_eq!(inline(r"\*not em\*").text, "*not em*");
        // Spaces at a line end are not text, but the space of a code span is.
        let i = inline("a \n`b `\nc");
        assert_eq!((i.text.as_str(), i.marks), ("a\nb \nc", vec![(2, 4, Mark::Code)]));
    }

    #[test]
    fn links_only_when_the_app_can_open_them() {
        let i = inline("See [docs](https://example.com/a) and [here](nowhere).");
        assert_eq!(i.text, "See docs and here.");
        assert_eq!(i.links, vec![(4, 8, "https://example.com/a".into())]);
        let i = inline("Go to https://example.com/x_y.");
        assert_eq!(i.text, "Go to https://example.com/x_y.");
        assert_eq!(i.links, vec![(6, 29, "https://example.com/x_y".into())]);
        // A mail address opens nothing.
        assert_eq!(inline("<dev@example.com>").links, vec![]);
    }

    #[test]
    fn deep_nesting_stays_plain_text() {
        let deep = parse(&format!("{} x", ">".repeat(5000)));
        let (mut bs, mut depth) = (&deep, 0);
        while let [Block::Quote(inner)] = bs.as_slice() {
            (bs, depth) = (inner, depth + 1);
        }
        assert_eq!((bs, depth), (&vec![Block::Para("x".into())], MAX_DEPTH));
        let lists = (0..200).map(|n| format!("{}- x", "  ".repeat(n))).collect::<Vec<_>>().join("\n");
        assert_eq!(format!("{:?}", parse(&lists)).matches("\"x\"").count(), 200);
        let brackets = format!("{}x{}", "[".repeat(3000), "](https://example.com)".repeat(3000));
        assert!(inline(&brackets).text.contains('x'));
        let stars = format!("a{}x{}", " *a".repeat(3000), " a*".repeat(3000));
        assert!(inline(&stars).text.contains('x'));
    }

    #[test]
    fn a_line_that_only_looks_like_html_is_text() {
        assert_eq!(parse("<sid> is the session id\nread it"), vec![Block::Para(" is the session id\nread it".into())]);
        assert_eq!(parse("</br\ntext"), vec![Block::Para("</br\ntext".into())]);
        assert_eq!(parse("<p\u{a0}text"), vec![Block::Para("<p\u{a0}text".into())]);
        assert_eq!(parse("<!-- a\n\nb -->\ntext"), vec![Block::Para("text".into())]);
        assert_eq!(parse("<my-tag a=\"1\">\nraw\n\ntext"), vec![Block::Para("text".into())]);
        assert_eq!(inline("Vec<u8, A> and x <y && z> w").text, "Vec<u8, A> and x <y && z> w");
        assert_eq!(inline("a <a href=\"x>y\">b</a> <!-- c --> d").text, "a b  d");
    }

    #[test]
    fn runs_of_three_and_marks_in_marks() {
        let i = inline("***never*** delete");
        assert_eq!(i.text, "never delete");
        assert!(i.marks.contains(&(0, 5, Mark::Strong)) && i.marks.contains(&(0, 5, Mark::Em)));
        let i = inline("**keep *this***");
        assert_eq!((i.text.as_str(), i.marks), ("keep this", vec![(5, 9, Mark::Em), (0, 9, Mark::Strong)]));
        let i = inline("*a **b** c*");
        assert_eq!((i.text.as_str(), i.marks), ("a b c", vec![(2, 3, Mark::Strong), (0, 5, Mark::Em)]));
        assert_eq!(inline("**a* b").text, "*a b");
        assert_eq!(inline("2 * 3 ** 4").text, "2 * 3 ** 4");
        // The `*` of a link target closes nothing.
        let i = inline("*a [b](https://example.com/u*) c*");
        assert_eq!((i.text.as_str(), i.marks, i.links.len()), ("a b c", vec![(0, 5, Mark::Em)], 1));
    }

    #[test]
    fn a_quote_starts_and_ends_as_in_commonmark() {
        assert_eq!(parse("> Important\n```\na\n\nb\n```\ntext"), vec![Block::Quote(vec![Block::Para("Important".into())]), Block::Code("a\n\nb".into()), Block::Para("text".into())]);
        // A quote ends a list item, and a line after an empty quoted line is not quoted.
        assert_eq!(parse("- a\n> b\n>\nc")[1..], [Block::Quote(vec![Block::Para("b".into())]), Block::Para("c".into())]);
    }

    #[test]
    fn images_and_html_follow_the_react_parts() {
        assert_eq!(inline("![a chart](x.png)").text, "a chart");
        assert_eq!(inline("![](x.png)").text, "Image reference");
        assert_eq!(inline("a ![ ](x.png) b").text, "a   b");
        assert_eq!(inline("![a ![](x.png)](y.png)").text, "a ");
        assert_eq!(parse("a\n\n&nbsp;\n\nb")[1], Block::Para("\u{a0}".into()));
        assert_eq!(inline("a <b>bold</b> c").text, "a bold c");
        assert_eq!(inline("1 < 2").text, "1 < 2");
    }
}
