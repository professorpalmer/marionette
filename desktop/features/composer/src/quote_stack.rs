//! The quote items of the composer, directly above the field (`ComposerQuoteStack.tsx`): one
//! row for each quote with its reply, in the order made. A press on a row opens its reply, and
//! one reply is open at a time. Enter in the reply closes it and goes to the message field,
//! Escape closes it and goes back to the row.

use marionette_ui::Action;
use marionette_ui::tokens::{self, colors};
use rune::tok::TextStyle;
use rune::{El, Icon, Key, KeyEvent, Tx, col, el, icon, row, text};
use serde_json::json;

use crate::queue::leak;
use crate::{ComposerHost, FIELD_KEY, body, fast, hovered, track_hover};

/// The key of the reply field (`QUOTE_FIELD` of the app).
pub const REPLY_FIELD: &str = "composer.quote_reply";
const REPLY_KEY: &str = "composer-quote-reply";
const LIST_KEY: &str = "composer-quotes";
/// `shell.local`: the quote count that the list last showed, and its chat (`shown.current`).
const SHOWN: &str = "composer.quotes_shown";

/// `text-ui-12`.
const QUOTE: TextStyle = tokens::ui(12.0, 400.0).lh(18.0);
/// `text-ui-10.5`.
const PILL: TextStyle = tokens::ui(10.5, 400.0).lh(15.75);
/// `text-ui-13`.
const REPLY: TextStyle = tokens::ui(13.0, 400.0).lh(19.5);

static REPLY_ICON: Icon = Icon {
    name: "lucide-reply",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 17 4 12 9 7"/><path d="M20 18v-2a4 4 0 0 0-4-4H4"/></g>"#,
};
static X: Icon = Icon {
    name: "lucide-x",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></g>"#,
};

fn row_key(i: usize) -> String {
    format!("composer-quote-row-{i}")
}

/// A new item goes on screen when no reply is open. The first count of a chat does not scroll.
fn scrolls_to_new(shown: Option<u64>, count: u64, reply_open: bool) -> bool {
    !reply_open && shown.is_some_and(|n| count > n)
}

/// The count that the list last showed for `session`.
fn shown_count<S: ComposerHost>(s: &S, session: &str) -> Option<u64> {
    s.shell().local(SHOWN).filter(|v| v["session"].as_str() == Some(session)).and_then(|v| v["count"].as_u64())
}

/// Takes the item count of the chat on screen, and scrolls to the end of the list for a new item.
fn count_changed<S: ComposerHost>(s: &mut S, session: &str, count: u64, tx: &mut Tx) {
    if scrolls_to_new(shown_count(s, session), count, s.open_quote().is_some()) {
        tx.scroll_to_bottom_instant(LIST_KEY);
    }
    s.act(Action::Local(SHOWN.into(), json!({"session": session, "count": count})));
}

/// The hook that follows the item count: a hidden element keyed by the chat and the count, so its
/// `on_mount` runs once for each change.
fn count_hook<S: ComposerHost>(s: &S, count: u64) -> El {
    let session = s.shell().active.clone().unwrap_or_default();
    el().key(format!("composer-quotes-count-{session}-{count}"))
        .pin(Some(0.0), Some(0.0), None, None)
        .size(0.0, 0.0)
        .a11y_hidden()
        .on_mount(move |s: &mut S, tx: &mut Tx| count_changed(s, &session, count, tx))
}

/// The list (`ul max-h-60 flex-col gap-1.5 overflow-y-auto px-2 pt-2`), or none with no item.
pub fn view<S: ComposerHost>(s: &S) -> Option<El> {
    let quotes = s.quotes();
    if quotes.is_empty() {
        // The items went out with a send, or the user removed them: the count starts at 0 again.
        return shown_count(s, s.shell().active.as_deref().unwrap_or_default()).is_some_and(|n| n > 0).then(|| count_hook(s, 0));
    }
    let open = s.open_quote();
    let rows = quotes.iter().enumerate().map(|(i, q)| item::<S>(s, i, &q.quote, &q.reply, open == Some(i)));
    Some(
        col()
            .key(LIST_KEY)
            .role("list")
            .label("Quotes")
            .w_full()
            .max_h(240.0)
            .scroll(rune::ScrollSpec::default())
            .gap(tokens::rem(0.375))
            .px(tokens::rem(0.5))
            .pt(tokens::rem(0.5))
            .children(rows)
            .child(count_hook(s, quotes.len() as u64)),
    )
}

fn item<S: ComposerHost>(s: &S, i: usize, quote: &str, reply: &str, open: bool) -> El {
    let c = colors();
    let preview = marionette_wire::quoted::preview(quote);
    let replied = !reply.trim().is_empty();
    let key = row_key(i);
    let hot = hovered(s, &key);
    let pill = row()
        .key("pill")
        .help(if replied { reply.to_owned() } else { "Add a reply".to_owned() })
        .px(tokens::rem(0.375) + 1.0)
        .py(2.0)
        .radius(999.0)
        .border(1.0, c.edge)
        .child(text(if replied { "With reply" } else { "No reply" }).font(body(PILL)).color(if replied { c.muted } else { c.faint }));
    let words = row()
        .key("words")
        .min_w(0.0)
        .shrink()
        .child(text("\u{201C}").font(body(QUOTE)).color(c.muted))
        .child(text(preview.clone()).key("quote-text").help(quote.to_owned()).font(body(QUOTE)).color(c.muted).nowrap().truncate().shrink().min_w(0.0))
        .child(text("\u{201D}").font(body(QUOTE)).color(c.muted));
    let toggle = row()
        .key(key.clone())
        .role("button")
        .label(format!("Quote: {preview}"))
        .expanded(open)
        .h(32.0)
        .grow(1.0)
        .min_w(0.0)
        .gap(tokens::rem(0.5))
        .pl(tokens::rem(0.625))
        .pr(tokens::rem(0.25))
        .center_y()
        .corners([tokens::rem(0.5), 0.0, 0.0, tokens::rem(0.5)])
        .fill(if hot { c.panel2.alpha(0.6) } else { rune::Color::TRANSPARENT })
        .motion(fast())
        .cursor(rune::Cursor::Pointer)
        .focusable(true)
        .focus_ring(1.0, 1.0, c.accent)
        .child(icon(&REPLY_ICON, 14.0).color(c.faint))
        .child(words)
        .child(pill)
        .on_press(move |s: &mut S, tx: &mut Tx| {
            let next = if s.open_quote() == Some(i) { None } else { Some(i) };
            s.set_open_quote(next);
            if next.is_some() {
                tx.focus(REPLY_KEY, false);
            }
            tx.instant();
        });
    let toggle = track_hover::<S>(toggle, leak(key));
    let x_key = format!("composer-quote-x-{i}");
    let x_hot = hovered(s, &x_key);
    let n = s.quotes().len();
    let remove = row()
        .key("remove")
        .role("button")
        .label(format!("Remove the quote: {preview}"))
        .help("Remove the quote")
        .mx(tokens::rem(0.25))
        .size(24.0, 24.0)
        .center()
        .radius(tokens::rem(0.25))
        .fill(if x_hot { c.panel2 } else { rune::Color::TRANSPARENT })
        .motion(fast())
        .cursor(rune::Cursor::Pointer)
        .focusable(true)
        .focus_ring(1.0, 1.0, c.accent)
        .child(icon(&X, 13.0).color(if x_hot { c.txt } else { c.faint }))
        .on_press(move |s: &mut S, tx: &mut Tx| {
            s.remove_quote(i);
            // The focus goes to the row that takes the place of the removed one, else to the
            // message field.
            if n > 1 {
                tx.focus(&row_key(if i + 1 < n { i } else { i - 1 }), false);
            } else {
                tx.focus(FIELD_KEY, false);
            }
            tx.instant();
        });
    let remove = track_hover::<S>(remove, leak(x_key));
    let head = row().key("head").w_full().min_w(0.0).center_y().child(toggle).child(remove);
    let mut li = col()
        .key(format!("composer-quote-{i}"))
        .role("listitem")
        .w_full()
        .min_w(0.0)
        .radius(tokens::rem(0.5))
        .border(1.0, c.edge)
        .fill(c.panel.alpha(0.5))
        .child(head);
    if open && let Some(edit) = s.field(REPLY_FIELD) {
        let field = rune::text_input(edit, body(REPLY))
            .key(REPLY_KEY)
            .label("Reply to the quote")
            .w_full()
            .pb(tokens::rem(0.375))
            .pl(tokens::rem(2.0))
            .pr(tokens::rem(0.5))
            .color(c.txt)
            .placeholder("Add a reply", c.faint)
            .caret(c.txt, c.accent.alpha(0.3))
            .on_edit(|s: &mut S| s.field_mut(REPLY_FIELD))
            .on_submit(|s: &mut S, tx: &mut Tx| {
                s.set_open_quote(None);
                tx.focus(FIELD_KEY, false);
                tx.instant();
            });
        let reply_box = col()
            .key("reply-box")
            .w_full()
            .max_h(96.0)
            .scroll(rune::ScrollSpec::default())
            .child(field)
            .on_key(move |s: &mut S, k: &KeyEvent, tx: &mut Tx| {
                if k.key != Key::Escape {
                    return false;
                }
                s.set_open_quote(None);
                tx.focus(&row_key(i), false);
                tx.instant();
                true
            });
        li = li.child(reply_box);
    }
    li
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_new_quote_scrolls_the_list_to_its_end() {
        assert!(scrolls_to_new(Some(6), 7, false));
        // The items of a draft that just came on screen, a removed item, and an open reply.
        assert!(!scrolls_to_new(None, 7, false));
        assert!(!scrolls_to_new(Some(7), 6, false));
        assert!(!scrolls_to_new(Some(7), 7, false));
        assert!(!scrolls_to_new(Some(6), 7, true));
    }
}
