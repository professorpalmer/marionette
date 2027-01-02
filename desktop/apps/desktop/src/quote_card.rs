//! Highlight and quote (`QuoteReplyCard.tsx`): text selected in one message of the transcript
//! shows a Quote button at the selection. A press on Quote opens the reply card: the quote and
//! a field for the reply. Enter puts the quote and its reply into the composer as one item.
//!
//! The button shows when the press that made the selection is up. A typed reply is never lost:
//! when a new selection or a press elsewhere closes the card, the quote and its reply go to the
//! composer. A card with no reply closes with no item. Escape closes the card with no item.

use std::cell::Cell;

use marionette_ui::tokens::{self, colors};
use rune::tok::TextStyle;
use rune::{Cx, El, Icon, Key, KeyEvent, SelectionChange, TextMark, TextSelection, Tx, col, icon, row, text};

use crate::host::Host;

/// The field of the reply.
const FIELD: &str = "quote.card_reply";
const FIELD_KEY: &str = "quote-card-reply";
/// The message field of the composer (`mn_composer::FIELD_KEY`).
const COMPOSER_FIELD: &str = "composer-field";
/// The reply field grows with its lines up to this height, then scrolls, as the message field does.
const REPLY_MAX_H: f32 = 200.0;

/// `text-ui-12`.
const UI12: TextStyle = tokens::ui(12.0, 400.0).lh(18.0);
/// `text-ui-12 leading-snug`.
const PREVIEW: TextStyle = tokens::ui(12.0, 400.0).lh(16.5);
/// `text-ui-13`.
const UI13: TextStyle = tokens::ui(13.0, 400.0).lh(19.5);

static TEXT_QUOTE: Icon = Icon {
    name: "lucide-text-quote",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 6H3"/><path d="M21 12H8"/><path d="M21 18H8"/><path d="M3 12v6"/></g>"#,
};
static CORNER_DOWN_LEFT: Icon = Icon {
    name: "lucide-corner-down-left",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 10 4 15 9 20"/><path d="M20 4v7a4 4 0 0 1-4 4H4"/></g>"#,
};

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Step {
    /// Only the Quote button.
    Offer,
    /// The card with the quote and the reply field.
    Reply,
}

struct Card {
    session: String,
    /// The message the quote is from (the key of its text).
    source: String,
    quote: String,
    step: Step,
    /// The quoted text, painted while the reply field has the focus.
    marks: Vec<TextMark>,
    /// The box of the selection, in window points, when the view last saw it.
    anchor: Cell<Option<[f32; 4]>>,
}

#[derive(Default)]
pub struct QuoteCard {
    card: Option<Card>,
    /// The quote that Escape closed the card for: the same selection does not open it again.
    closed_for: Option<String>,
}

/// The message body of a selected text (`QUOTE_SOURCE_SELECTOR`): its path up to the body of a
/// reply (`reply-body`) or of a prompt (the first part `text-...`). A tool, a thought or a notice
/// has neither, so it is not a source.
fn source_of(path: &str) -> Option<&str> {
    let mut end = 0;
    for part in path.split('/') {
        end += part.len();
        if part == "reply-body" || part.starts_with("text-") {
            return Some(&path[..end]);
        }
        end += 1;
    }
    None
}

/// The quote of a selection, and its message, or none. The selection must have text in exactly
/// one message body (`quotableRange`).
fn quotable(sel: &TextSelection) -> Option<(String, String)> {
    let mut source: Option<&str> = None;
    for t in sel.texts().iter().filter(|t| t.is_selected() && !t.text().trim().is_empty()) {
        let s = source_of(t.path())?;
        if source.is_some_and(|held| held != s) {
            return None;
        }
        source = Some(s);
    }
    let quote = sel.text().trim().to_owned();
    let source = source?.to_owned();
    (!quote.is_empty()).then_some((source, quote))
}

impl Host {
    /// A selection change in the transcript.
    pub fn quote_selection(&mut self, change: &SelectionChange, tx: &mut Tx) {
        if change.dragging() {
            return;
        }
        let Some(session) = self.shell.active.clone() else { return };
        match change.selection().and_then(quotable) {
            Some((source, quote)) => {
                let same = self.quote_card.card.as_ref().is_some_and(|c| c.source == source && c.quote == quote);
                if same || self.quote_card.closed_for.as_deref() == Some(quote.as_str()) {
                    return;
                }
                self.dismiss_quote();
                let marks = change.selection().map(|s| s.texts().iter().filter(|t| t.is_selected()).map(|t| t.mark()).collect()).unwrap_or_default();
                self.quote_card.closed_for = None;
                self.quote_card.card = Some(Card { session, source, quote, step: Step::Offer, marks, anchor: Cell::new(None) });
                tx.instant();
            }
            None => {
                // A reply field that took the focus clears the page selection: the card stays.
                let replying = self.quote_card.card.as_ref().is_some_and(|c| c.step == Step::Reply);
                if replying && tx.focused() == Some(FIELD_KEY) {
                    return;
                }
                if change.selection().is_none() {
                    self.quote_card.closed_for = None;
                }
                self.dismiss_quote();
            }
        }
    }

    /// The card goes away. A typed reply goes to the composer with its quote.
    pub fn dismiss_quote(&mut self) {
        let Some(card) = self.quote_card.card.take() else { return };
        let reply = self.fields.remove(FIELD).map(|f| f.text.clone()).unwrap_or_default();
        if card.step == Step::Reply && !reply.trim().is_empty() && self.shell.active.as_deref() == Some(card.session.as_str()) {
            self.add_quote(&card.quote, &reply);
        }
    }

    /// Quote: the card opens with the quote and the reply field.
    fn open_reply(&mut self, tx: &mut Tx) {
        let Some(card) = self.quote_card.card.as_mut() else { return };
        card.step = Step::Reply;
        let mut field = rune::TextEdit::new("");
        field.focused = true;
        self.fields.insert(FIELD.to_owned(), field);
        tx.focus(FIELD_KEY, false);
        tx.instant();
    }

    /// Enter: the quote goes to the composer with its reply, also with no reply.
    fn add_reply(&mut self, tx: &mut Tx) {
        let Some(card) = self.quote_card.card.take() else { return };
        let reply = self.fields.remove(FIELD).map(|f| f.text.clone()).unwrap_or_default();
        if self.shell.active.as_deref() == Some(card.session.as_str()) {
            self.add_quote(&card.quote, &reply);
        }
        tx.focus(COMPOSER_FIELD, false);
        tx.instant();
    }

    /// Escape: no item.
    fn cancel_quote(&mut self, tx: &mut Tx) {
        if let Some(card) = self.quote_card.card.take() {
            self.fields.remove(FIELD);
            self.quote_card.closed_for = Some(card.quote);
        }
        tx.instant();
    }

    /// A chat switch closes the card. A typed reply stays with the chat it was for.
    pub fn quote_session_changed(&mut self) {
        let other = self.quote_card.card.as_ref().is_some_and(|c| self.shell.active.as_deref() != Some(c.session.as_str()));
        if other && let Some(card) = self.quote_card.card.take() {
            let reply = self.fields.remove(FIELD).map(|f| f.text.clone()).unwrap_or_default();
            if card.step == Step::Reply && !reply.trim().is_empty() {
                let sessions = &self.shell.sessions;
                let plain = |id: &str| sessions.iter().any(|r| r.id == id && r.raw.get("sealed").and_then(serde_json::Value::as_bool) != Some(true));
                self.drafts.add_quote(&mut self.storage, &plain, &card.session, &card.quote, &reply);
            }
        }
    }
}

/// The bounding box of the line boxes.
fn bounds(rects: &[[f32; 4]]) -> Option<[f32; 4]> {
    let first = rects.first()?;
    let (mut x0, mut y0, mut x1, mut y1) = (first[0], first[1], first[0] + first[2], first[1] + first[3]);
    for r in &rects[1..] {
        x0 = x0.min(r[0]);
        y0 = y0.min(r[1]);
        x1 = x1.max(r[0] + r[2]);
        y1 = y1.max(r[1] + r[3]);
    }
    Some([x0, y0, x1 - x0, y1 - y0])
}

/// The Quote button or the reply card, over the window, 6 pt above the selection
/// (`FloatingBar side="top" sideOffset={6} align="center"`). With no room there it is under the
/// selection, and with no room at both sides it starts at the top of the window.
pub fn view(s: &Host, cx: &mut Cx<Host>) -> Option<El> {
    let card = s.quote_card.card.as_ref()?;
    if s.shell.active.as_deref() != Some(card.session.as_str()) {
        return None;
    }
    if card.step == Step::Offer {
        if let Some(b) = bounds(&cx.selection_rects()) {
            card.anchor.set(Some(b));
        }
    } else {
        cx.mark_texts(card.marks.iter().cloned());
    }
    let [ax, ay, aw, ah] = card.anchor.get()?;
    let (win_w, win_h) = cx.window_size();
    let c = colors();
    // `room`: the most height that the bar can get.
    let (body, w, room) = match card.step {
        Step::Offer => (offer().keeps_text_selection(), 84.0, 40.0),
        Step::Reply => (reply_card(s, &card.quote), (win_w - 32.0).min(320.0), REPLY_MAX_H + 80.0),
    };
    let x = (ax + aw / 2.0 - w / 2.0).clamp(16.0, (win_w - w - 16.0).max(16.0));
    let shell = match card.step {
        Step::Offer => row().radius(tokens::rem(0.5)).padding(2.0),
        Step::Reply => col().w(w).radius(tokens::rem(0.75)).padding(tokens::rem(0.625)).gap(tokens::rem(0.5)),
    };
    let bar = shell
            .key("quote-bar")
            .role("dialog")
            .label(if card.step == Step::Offer { "Selection" } else { "Reply to the selected text" })
            .fill(c.panel)
            .border(1.0, c.edge2)
            .shadow(10.0, 15.0, rune::Color::BLACK.alpha(0.3))
            .child(body);
    // The holder ends 6 pt above the selection, and the bar sits at its bottom, so the bar does
    // not need to know its own height.
    let (above, below) = (ay - 6.0, ay + ah + 6.0);
    let holder = if above >= room {
        col().absolute(x, 0.0).h(above).justify_end()
    } else {
        col().absolute(x, if below + room <= win_h { below.max(8.0) } else { 8.0 })
    };
    Some(holder.key("quote-holder").w(w).items_center().child(bar))
}

fn offer() -> El {
    let c = colors();
    row()
        .key("quote-offer")
        .role("button")
        .label("Quote")
        .gap(tokens::rem(0.375))
        .px(tokens::rem(0.625))
        .py(tokens::rem(0.25))
        .center_y()
        .radius(tokens::rem(0.375))
        .cursor(rune::Cursor::Pointer)
        .hover_fill(c.panel2)
        // The page keeps its selection while the pointer is on the button (`preventDefault` on
        // `mousedown`).
        .keeps_text_selection()
        .child(icon(&TEXT_QUOTE, 13.0).color(c.txt))
        .child(text("Quote").font(UI12).color(c.txt))
        .on_press(|s: &mut Host, tx: &mut Tx| s.open_reply(tx))
}

fn reply_card(s: &Host, quote: &str) -> El {
    let c = colors();
    let preview = row()
        .key("quote-card-preview")
        .w_full()
        .child(rune::el().w(2.0).self_stretch().fill(c.edge2))
        .child(
            text(marionette_wire::quoted::preview(quote))
                .help(quote.to_owned())
                .font(PREVIEW)
                .color(c.muted)
                .max_lines(2)
                .pl(tokens::rem(0.5))
                .shrink()
                .min_w(0.0),
        );
    let field = s.fields.get(FIELD).map(|edit| {
        rune::text_input(edit, UI13)
            .key(FIELD_KEY)
            .label("Reply to the quote")
            .py(tokens::rem(0.25))
            .color(c.txt)
            .placeholder("Reply to the pilot", c.faint)
            .caret(c.txt, c.accent.alpha(0.3))
            .on_edit(|s: &mut Host| s.fields.entry(FIELD.to_owned()).or_default())
            .on_submit(|s: &mut Host, tx: &mut Tx| s.add_reply(tx))
    });
    let add = row()
        .key("quote-card-add")
        .role("button")
        .label("Add to the message")
        .help("Add to the message (Enter)")
        .size(28.0, 28.0)
        .center()
        .radius(tokens::rem(0.375))
        .cursor(rune::Cursor::Pointer)
        .hover_fill(c.panel2)
        .child(icon(&CORNER_DOWN_LEFT, 14.0).color(c.faint))
        .on_press(|s: &mut Host, tx: &mut Tx| s.add_reply(tx));
    let bottom = row()
        .key("quote-card-row")
        .w_full()
        .gap(tokens::rem(0.375))
        .items_end()
        .children(field.map(|f| marionette_ui::field_box("quote-card-reply-box", REPLY_MAX_H, f).grow(1.0).min_w(0.0)))
        .child(add);
    col()
        .key("quote-card")
        .w_full()
        .gap(tokens::rem(0.5))
        .child(preview)
        .child(bottom)
        .on_key(|s: &mut Host, k: &KeyEvent, tx: &mut Tx| {
            if k.key != Key::Escape {
                return false;
            }
            s.cancel_quote(tx);
            true
        })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A long reply stays in its box, and the box shows the line that the user types.
    #[test]
    fn a_long_reply_stays_in_the_card() {
        let mut h = Host::new();
        h.shell.active = Some("a".into());
        h.fields.insert(FIELD.to_owned(), rune::TextEdit::new("one\n"));
        let anchor = Cell::new(Some([300.0, 500.0, 100.0, 20.0]));
        h.quote_card.card = Some(Card { session: "a".into(), source: "m".into(), quote: "the quote".into(), step: Step::Reply, marks: vec![], anchor });
        let root = |s: &Host, cx: &mut Cx<Host>| col().w_full().h_full().children(view(s, cx));
        let mut rt = rune::Runtime::new(h, root, (800.0, 700.0), rune::Env::new(true, 1.0));
        rt.frame(0.1);
        rt.update(|_, tx| tx.focus(FIELD_KEY, false));
        rt.frame(0.2);
        for i in 0..12 {
            rt.key(KeyEvent { key: Key::Enter, mods: rune::Mods { shift: true, ..Default::default() } });
            rt.frame(0.3 + f64::from(i) * 0.1);
        }
        (2..8).for_each(|t| _ = rt.frame(f64::from(t)));
        let rect = |key: &str| rt.presented(key).expect(key).0;
        let (bar, area, field) = (rect("quote-bar"), rect("quote-card-reply-box"), rect(FIELD_KEY));
        let end = |r: [f32; 4]| r[1] + r[3];
        assert!(field[3] > area[3] && end(area) < end(bar), "{field:?} {area:?} {bar:?}");
        assert!(end(field) - end(area) < 4.0, "the last line is out of sight: {field:?} {area:?}");
        // A selection near the top of the window leaves no room over it.
        rt.update(|h, _| h.quote_card.card.as_ref().expect("card").anchor.set(Some([300.0, 60.0, 100.0, 20.0])));
        rt.frame(9.0);
        let (bar, _) = rt.presented("quote-bar").expect("bar");
        assert_eq!(bar[1], 86.0, "not under the selection: {bar:?}");
        assert!(bar[3] < REPLY_MAX_H + 80.0, "`room` is too small: {bar:?}");
    }

    #[test]
    fn a_source_is_one_message_body() {
        let reply = "root/timeline/t-msg_a-1/#0/reply-body/#0/#0/b1/i0/#1/b0";
        assert_eq!(source_of(reply), Some("root/timeline/t-msg_a-1/#0/reply-body"));
        let prompt = "root/timeline/u-msg_u/#1/#0/user-wrap/bubble/text-msg_u/text-msg_u-m0";
        assert_eq!(source_of(prompt), Some("root/timeline/u-msg_u/#1/#0/user-wrap/bubble/text-msg_u"));
        assert_eq!(source_of("root/timeline/step-call_1/#0/out"), None);
    }
}
