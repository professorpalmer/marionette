//! A steer: a prompt sent while the turn worked (React `SteerNote`, `TranscriptList.tsx`).
//! It has the bubble of a prompt and a small tag under it. It has no Copy or Edit.

use opencode_kit::model::ToolPayload;
use rune::{Cursor, El, TextStyle, Tx, col, icon, row, text};

use crate::TimelineHost;
use crate::mn::{EDGE, EDGE2, FAINT, MUTED, PANEL, TXT, tone};
use crate::palette::Pal;
use crate::style::{MN_SANS, MN_TRACKING, mn_bubble_pad_x, mn_bubble_pad_y, mn_bubble_radius, mn_color, mn_column_w, mn_rem};

/// The tag under the bubble: `text-ui-10 text-faint`.
const TAG: TextStyle = TextStyle::new(10.0, 400.0).lh(15.0).tracking(MN_TRACKING).family(MN_SANS);

/// `text-ui-10 font-medium` ("Send now").
const NOW: TextStyle = TextStyle::new(10.0, 500.0).lh(15.0).tracking(MN_TRACKING).family(MN_SANS);

/// The row of the steer whose part has `payload` (`{"text", "files"?}` from `marionette_wire`):
/// the files under the `files` key of the `user_files` registry show in the bubble.
pub fn view<S: TimelineHost>(s: &S, p: &Pal, session: &str, key: &str, payload: &ToolPayload) -> El {
    let input = payload.input();
    let tag = Some(tag(p));
    bubble(s, p, session, key, input["text"].as_str().unwrap_or(""), input["files"].as_str(), None, tag)
}

/// "sent while working".
fn tag(p: &Pal) -> El {
    row().key("steer-tag").px(mn_rem(0.25)).child(text("sent while working").font(TAG).color(p.faint))
}

/// A steer that the running turn did not read yet.
#[derive(Clone, Debug, PartialEq)]
pub struct Waiting {
    pub id: String,
    pub text: String,
    /// The key of its files in the `user_files` registry.
    pub files: Option<String>,
    /// The user pressed "Send now", and the turn did not answer yet.
    pub sending: bool,
}

/// The waiting steers, under the work of the turn (React `WaitingSteers`). "Send now" ends the
/// running step, and the turn reads all of them at once. The X takes one back.
pub fn waiting<S: TimelineHost>(s: &S, p: &Pal, session: &str) -> Option<El> {
    let list = s.waiting_steers(session);
    let last = list.len().checked_sub(1)?;
    let sending = list.iter().any(|w| w.sending);
    let rows = list.into_iter().enumerate().map(|(i, w)| {
        // "Send now" sends all of them, so there is one.
        let now = (i == last).then(|| send_now::<S>(w.id.clone(), sending));
        let back = (!sending).then(|| take_back::<S>(w.id.clone()));
        bubble(s, p, session, &format!("wait-{}", w.id), &w.text, w.files.as_deref(), back, now)
    });
    Some(col().key("waiting-steers").w_full().children(rows))
}

/// A quiet X at the left of the bubble. It shows while the pointer is on the line of the message.
/// The area for a press is larger than the X.
fn take_back<S: TimelineHost>(id: String) -> El {
    row()
        .key("take-back")
        .role("button")
        .label("Take back")
        .help("Take this message back. It goes into the message box.")
        .size(20.0, 24.0)
        .center()
        .cursor(Cursor::Pointer)
        .focusable(true)
        .hover_group_pointer()
        .group_opacity(if crate::style::hover_none() { 1.0 } else { 0.0 }, 1.0)
        .child(icon(&crate::mn::plan::X, 9.0).color(tone(FAINT, 1.0)).group_color(tone(TXT, 1.0)))
        .on_press(move |s: &mut S, tx: &mut Tx| s.take_back_steer(&id, tx))
}

fn send_now<S: TimelineHost>(id: String, sending: bool) -> El {
    let b = row()
        .key("send-now")
        .role("button")
        .label("Send now")
        .help("Do not wait for the running step. A running command goes on in the background.")
        .mt(mn_rem(0.125))
        .px(mn_rem(0.5) + 1.0)
        .min_h(24.0)
        .center()
        .radius(mn_rem(0.375))
        .fill(tone(PANEL, 1.0))
        .border(1.0, tone(EDGE, 0.6));
    let words = text("Send now").font(NOW).color(tone(MUTED, 1.0)).nowrap();
    if sending {
        return b.opacity(0.5).child(words);
    }
    b.cursor(Cursor::Pointer)
        .focusable(true)
        .hover_group_pointer()
        .hover_fill(tone(EDGE2, 0.6))
        .child(words.group_color(tone(TXT, 1.0)))
        .on_press(move |s: &mut S, tx: &mut Tx| s.send_steer_now(&id, tx))
}

/// The bubble with its files, `side` at its left and `foot` under it.
#[allow(clippy::too_many_arguments)]
fn bubble<S: TimelineHost>(s: &S, p: &Pal, session: &str, key: &str, body: &str, files: Option<&str>, side: Option<El>, foot: Option<El>) -> El {
    // React: `rounded-xl px-3 py-1 max-w-[85%] text-ui-13 leading-relaxed border bg-accent2
    // border-edge/30`. The 1 px border does not add to Rune's layout, so the padding takes it.
    // The bubble is then 51.8 px tall for two lines, as in React.
    let r = mn_bubble_radius();
    let fill = mn_color("#23262b");
    let quoted = crate::quote_blocks::view::<S>(s, p, key, Some(key), body, p.text, crate::fold::text_width(crate::fold::default_viewport(), false));
    let words = quoted.map(|words| vec![words]).unwrap_or_else(|| {
        let body = &*crate::quote_blocks::shown_text(body);
        let words = text(body.to_owned())
            .key(format!("text-{key}"))
            .font(crate::style::bubble_font(p.dark))
            .color(p.text)
            .wrap_anywhere()
            .text_highlights(s.find_text_highlights(p, key));
        let fold = crate::fold::Fold {
            viewport: if s.fold_user_messages() && crate::fold::needs_viewport(body) {
                crate::fold::viewport_for(s, session, body)
            } else {
                crate::fold::default_viewport()
            },
            past: false,
        };
        let surface = opencode_ui::palette::flat(fill, p.bg_base);
        crate::fold::view(s, p, key, body, words.into(), fold, false, surface)
    });
    let bubble = col()
        .key("bubble")
        .max_w(0.85 * mn_column_w())
        .shrink()
        .px(mn_bubble_pad_x() + 1.0)
        .py(mn_bubble_pad_y() + 1.0)
        .corners([r; 4])
        .fill(fill)
        .border(1.0, mn_color("#2c30364d"))
        .children(words)
        .children(files.and_then(|id| crate::timeline::attachments::in_bubble(s, p, id)));
    // A row, as in `parts::user_bubble`: a wrapped text then fills the bubble to its maximum,
    // as a CSS block does. Under `items-end` it shrank to its longest line.
    col()
        .key(key.to_owned())
        .w_full()
        .gap(mn_rem(0.125))
        .py(mn_rem(0.25))
        .child(row().key("line").w_full().justify_end().center_y().hover_group_pointer().children(side).child(bubble))
        .children(foot.map(|f| row().w_full().justify_end().child(f)))
}
