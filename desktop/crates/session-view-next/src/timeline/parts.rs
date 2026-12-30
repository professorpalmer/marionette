use opencode_kit::model::{self, InboxItem, Message, Part, Transcript};
use rune::{Color, El, TextStyle, Tx, col, el, row, text};

use crate::TimelineHost;
use crate::focus::FocusExt as _;
use crate::fold::Fold;
use crate::palette::Pal;
use crate::style::INSTANT;
pub use crate::style::{BUBBLE_MAX, markdown_style, markdown_tinted, markdown_with_highlights, readable};

/// Where a prompt's bubble sits in its run (see `user_bubble`), and where it lays out.
#[derive(Clone, Copy)]
pub struct Place {
    pub above: bool,
    pub below: bool,
    /// The room over the bubble in its own row: none under a row that holds it (`rhythm`), 8
    /// where it starts the session.
    pub top: f32,
    pub fold: Fold,
}

/// Whether prompt `b` joins the run of prompt `a` just above it: both have words and `b` brings
/// no files (Desktop's `user-runs.ts`).
pub fn joins(a: &Message, b: &Message) -> bool {
    match (a, b) {
        (Message::User { text: x, .. }, Message::User { id, text: y }) => {
            !x.is_blank() && !y.is_blank() && !super::attachments::any(id)
        }
        _ => false,
    }
}

/// Whether pending steer `b` joins the run of the prompt (or steer) with text `a` above it.
pub fn prompts_join(a: &str, b: &InboxItem) -> bool {
    !a.trim().is_empty() && !b.text.trim().is_empty() && b.files.is_empty() && !super::attachments::any(&b.id)
}

pub(super) fn prompts_join_prose(a: &model::ProseText, b: &InboxItem) -> bool {
    !a.is_blank() && !b.text.trim().is_empty() && b.files.is_empty() && !super::attachments::any(&b.id)
}

/// A read-only host's corner button for a user prompt: Copy message (`copied::glyph`), as
/// [`user_menu_button`] lays it out.
pub fn default_user_menu<S: TimelineHost>(s: &S, p: &Pal, id: &str, body: &str) -> Option<El> {
    if body.trim().is_empty() {
        return None;
    }
    let copy_key = format!("copy-u-{id}");
    let copied = body.to_owned();
    let glyph = crate::copied::glyph(s, &copy_key, 14.0, p.icon_muted);
    Some(
        user_menu_button(p, format!("copy-{id}"), opencode_i18n::t!("ui.message.copyMessage"), false)
            .on_press(move |s: &mut S, tx: &mut Tx| {
                tx.copy(copied.clone());
                crate::copied::mark_copied(s, copy_key.clone(), tx);
            })
            .child(glyph),
    )
}

/// The bubble's corner button (`Menu.Trigger` as a small ghost-muted `IconButton`,
/// `icon-button.css`): 20 pt with 4 pt corners, the overlay's hover and press fills, and the
/// pressed fill while its menu is `open`, which no hover or press adds to, as
/// `:not([data-expanded])` keeps Desktop's hover off it. The host adds the glyph and the press.
pub fn user_menu_button(p: &Pal, key: String, label: &str, open: bool) -> El {
    let b = row().key(key).role("button").label(label.to_owned()).size(20.0, 20.0).center().radius(4.0).focus_inset(p);
    if open { b.fill(p.pressed) } else { b.hover(p.hover).press(p.pressed).hover_motion(INSTANT, INSTANT) }
}

/// The meta line under a prompt (`user-message-meta-wrap`): 12/18 at 440, tracking 0.05, faint
/// (`message-part.css:329-338`).
const PROMPT_META: TextStyle = TextStyle::new(12.0, 440.0).lh(18.0).tracking(0.05);

/// The model a prompt ran with, for its meta line: the last its turn's replies named, else the
/// last one named before it (`projection.ts`'s `indexUserContext`), and a variant other than
/// default after it.
pub fn prompt_meta<S: TimelineHost>(s: &S, t: &Transcript, message: Option<usize>) -> Vec<(String, bool)> {
    let model_of = |m: &Message| match m {
        Message::Assistant(a) => a.model.clone().filter(|m| !m.id.is_empty() || !m.provider.is_empty()),
        _ => None,
    };
    let turn = message.and_then(|i| {
        let end = t.messages[i + 1..].iter().position(|m| matches!(m, Message::User { .. } | Message::Note { .. })).map_or(t.messages.len(), |n| i + 1 + n);
        t.messages[i + 1..end].iter().rev().find_map(model_of)
    });
    let before = t.messages[..message.unwrap_or(t.messages.len())].iter().rev().find_map(model_of);
    // A narrow window shows the agent and model in the composer instead (`message-content.tsx:339`).
    let Some(m) = turn.or(before).filter(|_| !crate::style::narrow()) else { return Vec::new() };
    let mut items = vec![(s.model_name(&m), false)];
    if !m.variant.is_empty() && m.variant != "default" {
        let mut v = m.variant.chars();
        items.push((v.next().map(|c| c.to_uppercase().chain(v).collect()).unwrap_or_default(), true));
    }
    items
}

/// A prompt's bubble, as Desktop's `user-message` (`message-part.css:10-567`): 14/21 text on
/// `layer-02`, 8 by 12 inside, 10 pt corners, at most `min(82%, 64ch)` wide. A run of prompts
/// sits 4 apart with the trailing corners tightened where they meet (`above`, `below`).
///
/// Its actions open from a chevron in its top trailing corner, shown while the bubble is
/// hovered (or its menu is open) over a 16 pt fade of the bubble's colour.
///
/// `pending` (`RowContent::Pending`) draws an undelivered steer on `layer-01`, while the shared
/// `RowContent::PendingFooter` renders "Pending" below the run so it never rides the bubble's
/// flight in from the composer.
///
/// `quotes` are the prompt's comment cards: inside the bubble under its words (`message-content.tsx:697-699`,
/// `message-part.css:1931-1967`), or in its place when it has none.
#[allow(clippy::too_many_arguments)]
pub fn user_bubble<S: TimelineHost>(s: &S, p: &Pal, session: &str, id: &str, body: &str, place: Place, glow: f32, pending: bool, quotes: Option<El>) -> El {
    let Place { above, below, top: over, fold } = place;
    // React `UserBubble`: `rounded-[0.75rem]`, `px-3 py-1`, `bg-accent2`, 1 px `border-edge/30`.
    let r = crate::style::mn_bubble_radius();
    let (top, end) = (if above { 4.0 } else { r }, if below { 4.0 } else { r });
    let fill = if pending { p.layer1 } else { crate::style::mn_color("#23262b") };
    let mut bubble = col()
        .key("bubble")
        .max_w(crate::style::mn_bubble_max())
        .shrink()
        // The 1 px border adds to the CSS box and not to Rune's layout, so the padding takes it.
        .px(crate::style::mn_bubble_pad_x() + 1.0)
        // The snapshot drew the bubble 28 tall against 30.6 in the spec: the 1 px border does
        // not add to Rune's layout, so the padding takes its place (plus the line rounding).
        .py(crate::style::mn_bubble_pad_y() + 1.3)
        .corners([r, top, end, r])
        .fill(fill)
        .border(1.0, crate::style::mn_color("#2c30364d"))
        .hover_group_focus()
        // The bubble stays in the timeline's direction, so its tightened corners always face the
        // timeline's outer wall; its lines read their own way inside it (`dir_by_paragraph`).
        .hover_motion(INSTANT, INSTANT);
    if glow > 0.0 {
        // A quiet surface lift under the text, with no glow rim.
        let lift = p.lift;
        bubble = bubble.child(
            el().key("glow").absolute(0.0, 0.0).w_full().h_full().corners([r, top, end, r])
                .fill(lift.alpha(0.1))
                .opacity(glow)
                .opacity_motion(INSTANT),
        );
    }
    let ink = if pending { p.muted } else { p.text };
    let inline = quotes.is_some() && s.inline_quotes();
    let has_body = !body.trim().is_empty();
    let quotes_beside = !inline && quotes.is_some() && has_body;
    // A prompt with quote items (React `ClampedProse`): quote blocks, replies, typed text.
    let find = (!pending).then(|| format!("u-{id}"));
    let quoted = crate::quote_blocks::view::<S>(s, p, id, find.as_deref(), body, ink, crate::fold::text_width(fold.viewport, quotes_beside));
    let is_quoted = quoted.is_some();
    // The literal text, with its layout marks: Copy and Edit read it.
    let literal = body;
    let shown = crate::quote_blocks::shown_text(body);
    let body = &*shown;
    let use_md = !is_quoted && crate::user_markdown::active_on(body);
    let (words, plain_shown, fold) = if let Some(words) = quoted {
        (words, None, fold)
    } else if use_md {
        let resolved_fold = if fold.viewport == 0.0 {
            let vp = if s.fold_user_messages() && crate::fold::needs_viewport(body) {
                crate::fold::viewport_for(s, session, body)
            } else {
                crate::fold::default_viewport()
            };
            crate::fold::Fold { viewport: vp, past: fold.past }
        } else {
            fold
        };
        let wrap_w = crate::fold::text_width(resolved_fold.viewport, quotes_beside);
        let md = crate::user_markdown::view::<S>(s, p, session, id, body, pending, ink, wrap_w);
        (md, None, resolved_fold)
    } else {
        // Mentions read as badges (copying as their text); plain http(s) URLs become clickable links
        // (`packages/session-ui/src/message/message-content.tsx` `CurrentHighlightedText`,
        // `packages/session-ui/src/components/message-part.css:195-213`).
        let (shown, badges, spans, links, paths) = crate::user_parts::bubble_badges(s, p, id, body, ink);
        let highlights = if !pending { s.find_text_highlights(p, &format!("u-{id}")) } else { Vec::new() };
        // File and folder badges, and (when the prompt contains RTL text) the paths, calls, flags
        // and file names typed around them, each keep their own left-to-right order in the line.
        // Pure-LTR text needs no LRI/PDI isolates around ASCII tokens (`message-part.css:176,192-198`),
        // avoiding unnecessary run splits that perturb kerning and subpixel glyph placement.
        let units: Vec<_> = if has_rtl(&shown) {
            rune::text::ltr_units(&shown)
                .into_iter()
                .filter(|u| !badges.iter().any(|(r, _)| r.start < u.end && u.start < r.end))
                .collect()
        } else {
            Vec::new()
        };
        let mut words = text(shown.clone()).key(format!("text-{id}")).font(crate::style::bubble_font(p.dark)).color(ink).wrap_anywhere().pills(badges).text_highlights(highlights);
        if !spans.is_empty() {
            words = words.spans(spans);
        }
        for r in paths.into_iter().chain(units) {
            words = words.isolate(r, rune::Direction::Ltr);
        }
        if !links.is_empty() {
            for link in links {
                words = words.link(link);
            }
            let msg_session = (!session.is_empty()).then(|| session.to_owned());
            let msg_id = id.to_owned();
            words = words
                .on_link(|s: &mut S, link: &str, tx: &mut Tx| {
                    if let Some(sid) = crate::user_parts::session_of_link(link) {
                        // A chip, not an address: a middle click on it does nothing.
                        if tx.button() != rune::PointerButton::Middle {
                            s.open_session(sid, tx);
                        }
                    } else {
                        tx.instant();
                        s.open_link(link, tx);
                    }
                })
                .on_link_secondary(move |s: &mut S, link: &str, press, tx: &mut Tx| {
                    if let Some(sid) = crate::user_parts::session_of_link(link) {
                        s.session_chip_menu(sid, press, tx);
                    } else if !s.reply_link_menu(link, press, tx) {
                        let at = crate::images::menu::MenuAt {
                            session: msg_session.clone().or_else(|| s.active_session_id().map(str::to_owned)),
                            message: Some(msg_id.clone()),
                            image: None,
                        };
                        s.context_menu(at, press, tx);
                    }
                });
        }
        // Each line reads in the direction of its own words, inside the bubble's
        // (`message-part.css:176`, `:224`: `unicode-bidi: plaintext`).
        let words = readable(p, words).dir_by_paragraph();
        // A `0.0` sentinel requests exact boolean threshold evaluation against badge-expanded `shown`.
        let resolved_fold = if fold.viewport == 0.0 {
            let vp = if s.fold_user_messages() && crate::fold::needs_viewport(&shown) {
                crate::fold::viewport_for(s, session, &shown)
            } else {
                crate::fold::default_viewport()
            };
            crate::fold::Fold { viewport: vp, past: fold.past }
        } else {
            fold
        };
        (words, Some(shown), resolved_fold)
    };
    // Inline quotes follow the words inside the fold, 8 pt under them, so Collapse long messages
    // folds the whole bubble; without words they give the message a bubble of its own
    // (`message-content.tsx` `renderBody`, `bubble`).
    let (words, quotes) = if inline && has_body {
        (col().key("body").min_w(0.0).child(words).children(quotes.map(|q| q.mt(8.0))), None)
    } else {
        (words, quotes)
    };
    let fold_src = plain_shown.as_deref().unwrap_or(body);
    let base_surface = opencode_ui::palette::flat(fill, p.bg_base);
    let surface = if glow > 0.0 {
        opencode_ui::palette::flat(p.lift.alpha(0.1 * glow), base_surface)
    } else {
        base_surface
    };
    // Each part of a quoted prompt folds by itself (`quote_blocks`).
    let words = if is_quoted { vec![words] } else { crate::fold::view(s, p, id, fold_src, words, fold, quotes.is_some() && has_body, surface) };
    // Marionette has no corner menu on the bubble: Copy and Edit sit beside it (`actions` below).
    let face = match quotes {
        Some(quotes) if inline => bubble.child(quotes),
        Some(cards) if !has_body => cards.key("bubble"),
        Some(cards) => bubble.w(342.0).pb(12.0).children(words).child(cards),
        None => bubble.children(words),
    };
    // A right-click anywhere on the bubble opens the chevron's menu, at the pointer.
    let face = crate::images::menu::on_message::<S>(face, session, id);
    let status = s.user_status(p, id);
    // React `UserBubble`: "Copy message" and "Edit message" (21.5 pt, 12 pt lucide icons,
    // 0.125 rem apart) directly left of the bubble, centred on it, shown while the row is hovered.
    let actions = (!pending && has_body).then(|| {
        let (sess, mid, words) = (session.to_owned(), id.to_owned(), literal.to_owned());
        // React copies the model text. The literal text has only a label for a terminal mention.
        let (prompt, plain) = (id.to_owned(), marionette_wire::quoted::without_layout_marks(literal));
        let copied_text = move |s: &S| s.prompt_text(&prompt).unwrap_or_else(|| plain.clone());
        let copy = crate::style::mn_copy_action(p, format!("copy-u-{id}"), copied_text, 21.5, 12.0, &crate::copied::current(s));
        // Only a stored prompt (`marionette_wire::user_id`) can go back: a typed slash command is
        // not in the backend.
        let edit = id.ends_with("_u").then(|| {
            crate::style::mn_action(p, "edit", "Edit message", &crate::style::MN_PENCIL, 21.5, 12.0)
                .on_press(move |s: &mut S, tx: &mut Tx| s.edit_user_message(&sess, &mid, &words, tx))
        });
        let idle = if crate::style::hover_none() { 1.0 } else { 0.0 };
        row().key("user-actions").gap(crate::style::mn_rem(0.125)).center_y().child(copy).children(edit).group_opacity(idle, 1.0)
    });
    // React: the bubble's wrapper is at most 85% of the column with `pr-1` (0.25 rem) inside it.
    // Copy and Edit are out of flow at its left edge (`absolute right-full`), so they take no
    // room from the bubble: a zero-width anchor there holds them, pinned to its right edge.
    let anchor = actions.map(|a| el().key("user-actions-anchor").w(0.0).self_stretch().child(a.pin(None, Some(0.0), Some(0.0), Some(0.0))));
    let c = col()
        .w_full()
        .pt(over)
        .child(
            row()
                .w_full()
                .justify_end()
                .hover_group_focus()
                .hover_motion(crate::style::HOVER_FADE, crate::style::HOVER_FADE)
                .child(row().key("user-wrap").max_w(crate::style::mn_bubble_wrap_max()).pr(crate::style::mn_rem(0.25)).min_w(0.0).children(anchor).child(face)),
        );
    match status {
        Some(status) => c.child(row().key("actions").w_full().h(20.0).mt(8.0).justify_end().child(status)),
        None => c,
    }
}

/// Dedicated right-aligned "Pending" row rendered once below all undelivered steers
/// (`RowContent::PendingFooter`). Presence enter/exit runs on the stable row root in `wrap.rs`
/// (rather than `Fades::pending_gate`) so the first steer fades `"Pending"` in as its rising
/// bubble clears the footer band, subsequent steers glide the already-mounted label smoothly down
/// at full opacity without blinking out, and delivery unmount fades it smoothly out.
pub fn pending_footer_row<S: TimelineHost>(_s: &S, p: &Pal) -> El {
    let label = text(opencode_i18n::t!("ui.message.pending")).key("pending").font(PROMPT_META).color(p.faint);
    row().key("pending-footer").w_full().pt(6.0).h(24.0).justify_end().child(label)
}

/// Whether `s` contains any right-to-left script character or bidi override/isolate mark
/// (UAX #9 R / AL / RLE / RLO / RLI). Pure-LTR messages already resolve at bidi level 0 under
/// `dir_by_paragraph`, so isolating ASCII `ltr_units` only splits shaping runs unnecessarily.
fn has_rtl(s: &str) -> bool {
    !s.is_ascii()
        && s.chars().any(|c| {
            matches!(
                c as u32,
                0x0590..=0x08FF
                    | 0x200F
                    | 0x202B
                    | 0x202E
                    | 0x2067
                    | 0xFB1D..=0xFDFF
                    | 0xFE70..=0xFEFF
                    | 0x10800..=0x10FFF
                    | 0x1E800..=0x1EFFF
            )
        })
}

/// The hover group a reply's footer shares with the reply text above it (separate virtual
/// rows), as Desktop shows the footer while its text part is hovered.
pub const REPLY_HOVER: &str = "reply-hover";

/// The footer's "Model · 1s" (`text-part-meta`): 12/18 at weight 440 in `text-faint`.
pub(super) const META: TextStyle = TextStyle::new(12.0, 440.0).lh(18.0).tracking(0.05);

/// The last non-empty assistant `(message, part)` in `t`, computed once per timeline build so
/// `footer_text` checks on mounted rows stay `O(1)` instead of scanning `t.messages[message + 1..]`.
pub(super) fn last_text_part(t: &Transcript) -> Option<(usize, usize)> {
    let text = |p: &Part| matches!(p, Part::Text { text } if !text.is_blank());
    t.messages.iter().enumerate().rev().find_map(|(mi, m)| match m {
        Message::Assistant(a) => a.parts.iter().rposition(text).map(|pi| (mi, pi)),
        _ => None,
    })
}

/// Whether part `part` of message `message` is the reply text the turn's footer copies: the
/// last text of the last reply with any (`copyContentID`).
pub fn footer_text(t: &Transcript, message: usize, part: usize) -> bool {
    let text = |p: &Part| matches!(p, Part::Text { text } if !text.is_blank());
    let Some(Message::Assistant(a)) = t.messages.get(message) else { return false };
    if a.parts.iter().rposition(text) != Some(part) {
        return false;
    }
    !t.messages[message + 1..].iter().any(|m| matches!(m, Message::Assistant(a) if a.parts.iter().any(text)))
}

/// Whether part `part` of message `message` ends a turn a later prompt follows: the last text of
/// the turn's last reply with any (`session-timeline-row.tsx:310-323`'s `copyContentID`), whose
/// footer is its turn's tail, a row of its own under it ([`super::tail::settled_tail`]).
pub fn turn_footer_text(t: &Transcript, message: usize, part: usize) -> bool {
    let text = |p: &Part| matches!(p, Part::Text { text } if !text.is_blank());
    let Some(Message::Assistant(a)) = t.messages.get(message) else { return false };
    if a.parts.iter().rposition(text) != Some(part) {
        return false;
    }
    let Some(next) = t.messages[message + 1..].iter().position(|m| matches!(m, Message::User { .. } | Message::Note { .. })) else { return false };
    !t.messages[message + 1..message + 1 + next].iter().any(|m| matches!(m, Message::Assistant(a) if a.parts.iter().any(text)))
}

/// Allocation-free predicate matching [`reply_hover`] for `RowContent::TurnText` memo keys.
pub(super) fn has_reply_hover(t: &Transcript, mi: usize, part: usize, live: bool, footer: bool) -> bool {
    footer || (!live && turn_footer_text(t, mi, part))
}

/// The hover group part `part` of message `mi` shares with its turn's tail, a row of its own,
/// as Desktop shows a footer while its text part is hovered: a finished turn's own
/// ([`settled_hover`]), or the running turn's ([`REPLY_HOVER`], `footer`: [`footer_text`]).
pub fn reply_hover(t: &Transcript, mi: usize, part: usize, live: bool, footer: bool) -> Option<String> {
    has_reply_hover(t, mi, part, live, footer).then(|| settled_hover(t.messages[mi].id()))
}

/// The hover group of a finished turn whose reply is message `id`.
pub fn settled_hover(id: &str) -> String {
    format!("{REPLY_HOVER}-{id}")
}

/// The message index of the latest turn that has a finished reply to copy
/// (`session-timeline-row.tsx`'s `latestCopyTurn`, anomalyco/opencode#64640): computed once per
/// timeline build by walking backwards from the last non-live message, so each row check is `O(1)`
/// even in a 10,000-message session.
pub fn latest_copy_message<S: TimelineHost>(s: &S, t: &Transcript) -> Option<usize> {
    let visible = &t.messages[..t.visible_len(s.session_revert(&t.session))];
    let busy = s.run_state(&t.session).is_running();
    let live = if busy {
        visible.iter().rposition(|m| matches!(m, Message::User { .. } | Message::Note { .. })).unwrap_or(0)
    } else {
        visible.len()
    };
    let text = |p: &Part| matches!(p, Part::Text { text } if !text.is_blank());
    visible.get(..live)?.iter().rposition(|m| matches!(m, Message::Assistant(a) if a.parts.iter().any(text)))
}

/// The footer's items after Copy (`text-part-meta`): the model's name (and a variant other
/// than default, with no separator), then how long the turn took, from its prompt to its last
/// finished step (`SessionTurn.duration`), as "1s" or "1m 5s", then its tokens per second
/// once every step has streamed (`SessionTurn.tokensPerSecond`), as "42.0 tok/s".
/// Relative age without falling back to a date (`relativeAge`, `relative-time.ts:29-45`, `opencode#67995`).
fn relative_age(at_ms: i64, now_ms: i64) -> String {
    use opencode_i18n::date::{Unit, relative};
    const MINUTE: i64 = 60_000;
    const HOUR: i64 = 60 * MINUTE;
    const DAY: i64 = 24 * HOUR;
    const WEEK: i64 = 7 * DAY;
    const MONTH: i64 = 30 * DAY;
    const YEAR: i64 = 365 * DAY;
    let elapsed = (now_ms - at_ms).max(0);
    if elapsed < MINUTE {
        opencode_i18n::t!("ui.message.time.justNow").to_owned()
    } else if elapsed < HOUR {
        relative(-(elapsed / MINUTE), Unit::Minute)
    } else if elapsed < DAY {
        relative(-(elapsed / HOUR), Unit::Hour)
    } else if elapsed < WEEK {
        relative(-(elapsed / DAY), Unit::Day)
    } else if elapsed < MONTH {
        relative(-(elapsed / WEEK), Unit::Week)
    } else if elapsed < YEAR {
        relative(-(elapsed / MONTH).min(11), Unit::Month)
    } else {
        relative(-(elapsed / YEAR), Unit::Year)
    }
}

thread_local! {
    static ABS_CACHE: std::cell::RefCell<(i64, String, std::collections::HashMap<i64, String>)> =
        std::cell::RefCell::new((i64::MIN, String::new(), std::collections::HashMap::new()));
}

pub(super) fn rest_trim() {
    ABS_CACHE.with(|c| {
        if let Ok(mut g) = c.try_borrow_mut() {
            g.2.clear();
            g.2.shrink_to_fit();
        }
    });
}

pub(super) fn cache_bytes() -> usize {
    ABS_CACHE.with(|c| {
        c.try_borrow().map_or(0, |g| {
            let map = g.2.capacity().saturating_mul(std::mem::size_of::<i64>() + std::mem::size_of::<String>() + 1);
            let vals = g.2.values().fold(0usize, |a, s| a.saturating_add(s.capacity()));
            g.1.capacity().saturating_add(map).saturating_add(vals)
        })
    })
}

/// Sent-time tooltip on response duration (`SentTimeTooltip`, `message-content.tsx:130-163`, `opencode#67995`).
/// Caches formatted absolute timestamps per `(at_minute, now_minute, locale)` so repeated row/tail
/// builds within a minute skip `rune::LocalTime::at` (`localtime_r` / `tzsetwall_basic` on macOS)
/// while still picking up OS timezone changes at the next minute boundary.
fn sent_time_tooltip(at_ms: i64, now_ms: i64) -> String {
    let rel = relative_age(at_ms, now_ms);
    let at_min = at_ms.div_euclid(60_000);
    let now_min = now_ms.div_euclid(60_000);
    let locale_info = opencode_i18n::locale();
    let locale = locale_info.id();
    ABS_CACHE.with_borrow_mut(|(cached_min, cached_locale, map)| {
        if *cached_min != now_min || cached_locale != locale || (map.len() >= 1024 && !map.contains_key(&at_min)) {
            map.clear();
            *cached_min = now_min;
            if cached_locale != locale {
                cached_locale.clear();
                cached_locale.push_str(locale);
            }
        }
        let abs = map.entry(at_min).or_insert_with(|| {
            opencode_i18n::date::format(
                opencode_i18n::date::Style::MonthDayYearTime,
                crate::turn_errors::moment(rune::LocalTime::at(at_ms)),
            )
        });
        format!("{rel} \u{00b7} {abs}")
    })
}

/// Lightweight memo stamp for [`reply_meta`]: avoids formatting duration, tokens/sec, and
/// sent-time tooltip strings into a temporary `Vec` on every settled footer's memo hit.
pub(super) fn reply_meta_stamp<S: TimelineHost>(s: &S, t: &Transcript, message: usize) -> u64 {
    use std::hash::{DefaultHasher, Hash, Hasher};
    let mut h = DefaultHasher::new();
    let narrow = crate::style::narrow();
    narrow.hash(&mut h);
    let model = (!narrow).then(|| {
        t.messages[..=message].iter().rev().find_map(|m| match m {
            Message::Assistant(a) => a.model.as_ref(),
            _ => None,
        })
    }).flatten();
    if let Some(m) = model.filter(|m| !m.id.is_empty() || !m.provider.is_empty()) {
        (true, s.model_name(m), &m.variant).hash(&mut h);
    } else {
        false.hash(&mut h);
    }
    let prompt = t.messages[..message].iter().rposition(|m| matches!(m, Message::User { .. } | Message::Note { .. }));
    let started = prompt.and_then(|i| match &t.messages[i] {
        Message::User { id, .. } => model::user_created(id),
        _ => None,
    });
    let from = prompt.map_or(0, |i| i + 1);
    let first_step = t.messages[from..=message].iter().find_map(|m| match m {
        Message::Assistant(a) if a.created > 0 => Some(a.created),
        _ => None,
    });
    let end = t.messages[message..].iter().position(|m| matches!(m, Message::User { .. } | Message::Note { .. })).map_or(t.messages.len(), |n| message + n);
    let done = t.messages[from..end].iter().rev().find_map(|m| match m {
        Message::Assistant(a) => a.completed.get(),
        _ => None,
    });
    if let (Some(done), Some(since)) = (done, started.or(first_step)) {
        let total = ((done - since).max(0) as f64 / 1000.0).round() as i64;
        let tip_key = (done > 0).then(|| (done, s.now_minute_ms()));
        (true, total, tip_key).hash(&mut h);
    } else {
        false.hash(&mut h);
    }
    let last = t.messages[message..end].iter().rposition(|m| matches!(m, Message::Assistant(_))).map_or(message, |n| message + n);
    model::turn::tokens_per_second(&t.messages, last).map(f64::to_bits).hash(&mut h);
    h.finish()
}

pub(super) fn reply_meta<S: TimelineHost>(s: &S, t: &Transcript, message: usize) -> Vec<(String, bool, Option<String>)> {
    let mut items = Vec::new();
    // Marionette: React names no model under a reply.
    let prompt = t.messages[..message].iter().rposition(|m| matches!(m, Message::User { .. } | Message::Note { .. }));
    let started = prompt.and_then(|i| match &t.messages[i] {
        Message::User { id, .. } => model::user_created(id),
        _ => None,
    });
    let first_step = t.messages[prompt.map_or(0, |i| i + 1)..=message].iter().find_map(|m| match m {
        Message::Assistant(a) if a.created > 0 => Some(a.created),
        _ => None,
    });
    // The turn runs to the next prompt: its own last step's end, not the session's.
    let from = prompt.map_or(0, |i| i + 1);
    let end = t.messages[message..].iter().position(|m| matches!(m, Message::User { .. } | Message::Note { .. })).map_or(t.messages.len(), |n| message + n);
    let done = t.messages[from..end].iter().rev().find_map(|m| match m {
        Message::Assistant(a) => a.completed.get(),
        _ => None,
    });
    if let (Some(done), Some(from)) = (done, started.or(first_step)) {
        let total = ((done - from).max(0) as f64 / 1000.0).round() as i64;
        let tip = (done > 0).then(|| sent_time_tooltip(done, s.now_minute_ms()));
        items.push((
            if total < 60 {
                opencode_i18n::t!("ui.message.duration.seconds", count = opencode_i18n::integer(total))
            } else {
                opencode_i18n::t!("ui.message.duration.minutesSeconds", minutes = opencode_i18n::integer(total / 60), seconds = opencode_i18n::integer(total % 60))
            },
            false,
            tip,
        ));
    }
    // The turn's tokens per second through its last step (`session-timeline-row.tsx:550-564`), to
    // one decimal ("42.0 tok/s", `message-content.tsx:1204-1213`; the TUI's `toFixed(1)`,
    // `routes/session/index.tsx:2065-2067`).
    let last = t.messages[message..end].iter().rposition(|m| matches!(m, Message::Assistant(_))).map_or(message, |n| message + n);
    if let Some(tps) = model::turn::tokens_per_second(&t.messages, last) {
        items.push((opencode_i18n::t!("ui.message.tokensPerSecond", value = opencode_i18n::fraction_digits(tps, 1, 1)), false, None));
    }
    items
}

/// The Sources experiment's chip for the turn ending at `index`, when the experiment is on.
pub(crate) fn sources_of<S: TimelineHost>(s: &S, t: &Transcript, index: usize) -> Option<crate::sources_chip::Chip> {
    (s.knobs().get(&crate::knobs::SOURCES_ENABLED) > 0.5).then(|| crate::sources_chip::of(t, index)).flatten()
}

/// A reply's last words, which its footer sits under.
pub(crate) fn last_reply_text(message: &Message) -> Option<&model::ProseText> {
    let Message::Assistant(a) = message else { return None };
    a.parts.iter().rev().find_map(|part| match part {
        Part::Text { text } if !text.is_blank() => Some(text),
        _ => None,
    })
}

/// How far under a reply's `last_text` its footer row sits, Copy's or the Sources chip's
/// leading it (`sources`, 16 under): as much lower as the prose trimmed its bottom half-leading
/// (`RowSpec::text_row`), and past a closing code block's 24, which the gap collapses into.
pub(crate) fn footer_top(last_text: Option<&str>, sources: bool) -> f32 {
    use crate::working::COPY_AT;
    let gap = if sources { 16.0 } else { COPY_AT.1 };
    let Some(t) = last_text else { return gap };
    let code = ends_with_code(t);
    let trim = if code { 0.0 } else { super::rhythm::prose_bottom_trim(t).round() };
    gap.max(if code { COPY_AT.1 + 16.0 } else { 0.0 }) + trim
}

/// The open code block of [`step_fence`].
#[derive(Clone, Copy)]
pub(crate) struct Fence {
    mark: u8,
    len: usize,
    /// The `>` marks before it.
    pub(crate) quotes: usize,
    /// The column of its text when it opened after a list marker, else 0.
    item: usize,
}

/// Whether `line` opens or closes a code block. `fence`: the open one. The end of its quote or of
/// its list item ends it too.
pub(crate) fn step_fence(fence: &mut Option<Fence>, line: &str) -> bool {
    use crate::table_fmt::{ends_list_item, strip_container_prefix, strip_list_marker};
    let run_of = |bytes: &[u8], mark: u8| bytes.iter().take_while(|&&b| b == mark).count();
    if let Some(open) = *fence {
        let (quotes, _, rest) = strip_container_prefix(line, open.quotes);
        if quotes == open.quotes && !ends_list_item(rest, open.item) {
            let bytes = rest.trim_ascii().as_bytes();
            let run = run_of(bytes, open.mark);
            let closes = run >= open.len && run == bytes.len();
            if closes {
                *fence = None;
            }
            return closes;
        }
        *fence = None;
    }
    let (quotes, _, rest) = strip_container_prefix(line, usize::MAX);
    let text = rest.trim_ascii_start();
    let content = strip_list_marker(text);
    let bytes = content.trim_end().as_bytes();
    let Some(&mark) = bytes.first().filter(|b| matches!(b, b'`' | b'~')) else { return false };
    let len = run_of(bytes, mark);
    if len < 3 || mark == b'`' && bytes[len..].contains(&b'`') {
        return false;
    }
    let item = if content.len() < text.len() { rest.len() - content.len() } else { 0 };
    *fence = Some(Fence { mark, len, quotes, item });
    true
}

/// Whether a Markdown reply ends with a fenced code block (`pre` inside `[data-component="markdown-code"]`
/// keeps its `margin-bottom: 24px`, collapsing with `[data-slot="text-part-copy-wrapper"]`'s `margin-top: 8px`
/// to `24px`, i.e. 16 pt below `COPY_AT.1`, `markdown.css:486-488`).
pub(super) fn ends_with_code(src: &str) -> bool {
    if !src.contains("```") && !src.contains("~~~") {
        return false;
    }
    let mut fence = None;
    let mut last_code = false;
    for line in src.lines().filter(|l| !l.trim().is_empty()) {
        last_code = step_fence(&mut fence, line) || fence.is_some();
    }
    last_code && fence.is_none()
}

// ---------------------------------------------------------------------------------------------
// Markdown

/// The widest that a dense table gets in a wide pane (upstream `AUTO_RESCUE_MAX_W`).
const TABLE_MAX_W: f32 = 1440.0;

/// The room of the tables of `body`: the reading column, and the cell padding on each side, so the
/// words in a table start where the words of the reply start. A table whose columns need more takes
/// more, and does not scroll sideways while the pane has room.
fn table_room_for(body: &str, col_w: f32) -> f32 {
    let base = col_w + 2.0 * crate::style::table_pad_x();
    let need = crate::table_fmt::least_width(body, crate::style::table_pad_x(), crate::style::mn_rem(0.375));
    // The estimate is up to 6 percent low.
    (need * 1.07).clamp(base, TABLE_MAX_W.max(base))
}

/// The room between a small table and the text on its side, in rem.
const BESIDE_GAP: f32 = 1.5;

/// The parts of a reply with text beside a small table, with the sizes of the fonts that draw it.
fn beside_parts(body: &str, col_w: f32) -> Option<Vec<super::beside::Part>> {
    let plain = |t: &str| t.replace(['`', '*'], "");
    let (font, words) = (crate::style::table_font(), crate::style::mn_prose());
    let pad = 2.0 * crate::style::table_pad_x();
    let sizes = super::beside::Sizes {
        column: col_w,
        gap: crate::style::mn_rem(BESIDE_GAP),
        block_gap: crate::style::mn_block_gap(),
        line: words.line_px(),
        table: &|rows| {
            let of = |t: &str| rune::text::measure_with(&plain(t), &[], TextStyle { weight: 600.0, ..font }, None, rune::text::RichLayoutOptions::new()).0 + if t.contains('`') { pad } else { 0.0 };
            let columns = rows.iter().map(Vec::len).max().unwrap_or(0);
            let width = (0..columns).map(|c| rows.iter().filter_map(|r| r.get(c)).map(|t| of(t)).fold(0.0, f32::max) + pad + 4.0).sum::<f32>();
            (width.ceil(), rows.len() as f32 * (font.line_px() + 2.0 * crate::style::table_pad_y()))
        },
        text: &|t, w| rune::text::measure_with(plain(t).trim_end(), &[], words, Some(w.max(1.0)), rune::text::RichLayoutOptions::new().wrap_anywhere()).1,
    };
    super::beside::plan(body, &sizes)
}

pub fn markdown_view<S: TimelineHost>(p: &Pal, src: &str, fade: f32, streaming: bool) -> El {
    markdown_tinted::<S>(p, src, fade, streaming, p.text, crate::style::content_w())
}

/// The Markdown style of a reply segment, whether its code blocks read the live column width, the
/// width of its row, and whether the row holds a table that can break out of the column.
fn reply_style<S: TimelineHost>(s: &S, p: &Pal, body: &str, allow_bleed: bool, scan: Option<super::row_height::TextScan>) -> (rune_kit::MarkdownStyle, bool, f32, bool) {
    use opencode_ui::readability::{TableWidth, table_width};
    use super::row_height::{FLAG_FENCE, FLAG_INDENT_FENCE, FLAG_MATH, FLAG_MERMAID, FLAG_PIPE};
    let col_w = crate::style::content_w().max(0.0);
    let may_pipe = scan.is_none_or(|sc| sc.has(FLAG_PIPE));
    if allow_bleed && table_width() != TableWidth::Column && may_pipe && super::group_hash::may_have_table(body) {
        let room = s.table_room().unwrap_or(col_w).min(table_room_for(body, col_w)).max(col_w);
        return (crate::style::wide_style(p, p.text, room), false, room, true);
    }
    let (width, bool_code_ov) = match scan {
        Some(sc) if !sc.has(FLAG_PIPE) && !sc.has(FLAG_MATH) => {
            if !sc.has(FLAG_FENCE) { (crate::style::content_w(), false) }
            else if sc.has(FLAG_INDENT_FENCE) { (crate::genui::width(s), false) }
            else if sc.has(FLAG_MERMAID) { (crate::genui::diagram_width(s), false) }
            else { (crate::style::content_w(), true) }
        }
        _ => super::group_hash::markdown_width(s, body),
    };
    (markdown_style(p, p.text, width), bool_code_ov, col_w, false)
}

/// A reply's markdown, `message` being the reply it is: a right-click on it (or on one of its
/// images) opens the reply's menu.
/// `prompt` is the direction of the prompt the reply answers, which it reads in until its own
/// words arrive.
// Public markdown row helper kept stable for callers across apps and features.
#[allow(clippy::too_many_arguments)]
pub fn markdown_view_find<S: TimelineHost>(s: &S, p: &Pal, row_key: &str, src: &str, fade: f32, streaming: bool, message: Option<&str>, prompt: Option<rune::Direction>) -> El {
    markdown_view_inner(s, p, "", row_key, src, fade, streaming, message, prompt, false, None, &[], None).0
}

#[allow(clippy::too_many_arguments)]
pub(super) fn markdown_view_top<S: TimelineHost>(s: &S, p: &Pal, session: &str, row_key: &str, src: &str, fade: f32, streaming: bool, message: Option<&str>, prompt: Option<rune::Direction>, scan: Option<super::row_height::TextScan>, media_skip: &[String], stream_key: Option<rune_kit::markdown::StreamSourceKey>) -> (El, f32, bool) {
    markdown_view_inner(s, p, session, row_key, src, fade, streaming, message, prompt, true, scan, media_skip, stream_key)
}

#[allow(clippy::too_many_arguments)]
fn markdown_view_inner<S: TimelineHost>(s: &S, p: &Pal, session: &str, row_key: &str, src: &str, fade: f32, streaming: bool, message: Option<&str>, prompt: Option<rune::Direction>, allow_bleed: bool, scan: Option<super::row_height::TextScan>, media_skip: &[String], stream_key: Option<rune_kit::markdown::StreamSourceKey>) -> (El, f32, bool) {
    use super::row_height::{FLAG_FENCE, FLAG_IMG, FLAG_LINK, FLAG_PIPE, FLAG_SES, FLAG_SES_RAW, FLAG_TICK, FLAG_UI, FLAG_VIDEO};
    // Session ids read as chips, except while Find marks the text as written.
    let hits = s.find_row_hits(row_key);
    let chips = if hits.is_none() && scan.is_none_or(|sc| sc.has(FLAG_SES)) { crate::session_chips::chips(s, src) } else { None };
    let tips = if chips.is_some() { crate::session_chips::tips(s, src) } else { Vec::new() };
    let src = chips.as_deref().unwrap_or(src);
    let scan = if chips.is_some() { None } else { scan };
    let stream_key = if chips.is_some() { None } else { stream_key };
    let links = if !streaming && scan.is_none_or(|sc| sc.has(FLAG_TICK)) { s.code_links(session, src, false) } else { None };
    let col_w = crate::style::content_w().max(0.0);
    let msg_rc: Option<std::rc::Rc<str>> = message.map(std::rc::Rc::from);
    let make_media = || Some(crate::images::markdown::MdMedia { message: msg_rc.clone(), scope: Some(std::rc::Rc::from(row_key)), ..crate::images::md_media(s, session) });
    let hints = scan.map(|sc| crate::style::MarkdownHints {
        has_pipe: sc.has(FLAG_PIPE),
        has_img: sc.has(FLAG_IMG),
        has_link: sc.has(FLAG_LINK),
        has_ses_raw: sc.has(FLAG_SES_RAW),
    });
    // A reply with a ```ui outline in it draws it as parts (`genui`); any other takes this path.
    let render = |body: &str, section_hits, highlights| -> (El, f32, bool) {
        let may_ui = scan.is_none_or(|sc| {
            sc.has(FLAG_UI)
                || (streaming && sc.has(FLAG_FENCE) && !body.ends_with('\n') && {
                    let tail = body.rfind('\n').map_or(0, |i| i + 1);
                    crate::genui::may_have_ui(&body[tail..], true)
                })
        });
        if may_ui && let Some(view) = crate::genui::reply(s, p, session, row_key, body, fade, streaming, section_hits, &tips, links.clone()) {
            return (view, col_w, false);
        }
        let (style, bool_code_ov, row_max_w, wide) = reply_style(s, p, body, allow_bleed, scan);
        if let Some(parts) = (allow_bleed && scan.is_none_or(|sc| sc.has(FLAG_PIPE))).then(|| beside_parts(body, col_w)).flatten() {
            let last = parts.len() - 1;
            // Only the text that still grows streams. The parts before it stay as they are.
            let part = |range: std::ops::Range<usize>, style: rune_kit::MarkdownStyle, live: bool| {
                let marks = crate::genui::hits_in(section_hits, &range);
                let highlights = marks.iter().map(|(i, m, on)| (m.as_slice(), crate::style::markdown_mark(p, *i, *on))).collect();
                let wrap = crate::style::CodeWrap::of(s, &format!("{row_key}-b-{}", range.start));
                crate::style::markdown_styled_wrap::<S, _>(
                    p, &body[range], if live { fade } else { 0.0 }, live && streaming, style, highlights,
                    crate::copied::current(s), make_media(), &tips, prompt, links.clone(), wrap,
                )
            };
            let mut all = col().key("beside").w_full().min_w(0.0).gap(crate::style::mn_rem(1.0));
            for (i, piece) in parts.into_iter().enumerate() {
                let live = i == last;
                all = all.child(match piece {
                    super::beside::Part::Text(range) => part(range, style.clone(), live),
                    super::beside::Part::Side { table, width, text } => {
                        let gap = crate::style::mn_rem(BESIDE_GAP);
                        let side = (col_w - width - gap + crate::style::table_pad_x()).max(0.0);
                        row().key(format!("beside-{}", table.start)).w_full().justify_center().child(
                            row().key("beside-row").w(col_w).items_start().gap(gap)
                                
                                // As each other table, its words start where the words of the reply start.
                                .child(col().key("beside-table").w(width).min_w(width).ml(-crate::style::table_pad_x()).child(part(table, markdown_style(p, p.text, width), false)))
                                .child(col().key("beside-text").w(side).min_w(0.0).child(part(text, markdown_style(p, p.text, side), live))),
                        )
                    }
                });
            }
            return (all, row_max_w, wide);
        }
        let wrap = crate::style::CodeWrap::of(s, row_key)
            .with_overflow_frame(bool_code_ov.then(|| crate::genui::column_frame_key(s)).flatten());
        let el = crate::style::markdown_styled_wrap_scanned::<S, _>(
            p, body, fade, streaming, style, highlights, crate::copied::current(s),
            msg_rc.clone(), make_media, &tips, prompt, links.clone(), wrap, hints, stream_key,
        );
        (el, row_max_w, wide)
    };
    let video_el = if !streaming && scan.is_none_or(|sc| sc.has(FLAG_VIDEO)) {
        let media = std::cell::OnceCell::new();
        crate::video::reply(s, p, session, row_key, src, streaming, |range, suffix| {
            let marks = crate::genui::hits_in(hits, &range);
            let active = marks.iter().position(|(_, _, on)| *on);
            let ranges: Vec<_> = marks.iter().map(|(_, m, _)| m.clone()).collect();
            let highlights = marks.iter().map(|(i, m, on)| (m.as_slice(), crate::style::markdown_mark(p, *i, *on))).collect();
            let owned;
            let segment = if suffix.is_empty() { &src[range.clone()] } else { owned = format!("{}{suffix}", &src[range.clone()]); owned.as_str() };
            let seg_scope = format!("{row_key}-v-{}", range.start);
            if let Some(view) = crate::genui::reply(s, p, session, &seg_scope, segment, fade, streaming, hits.map(|_| (ranges.as_slice(), active)), &tips, links.clone()) {
                return view;
            }
            let (width, bool_code_ov) = super::group_hash::markdown_width(s, segment);
            let wrap = crate::style::CodeWrap::of(s, &seg_scope)
                .with_overflow_frame(bool_code_ov.then(|| crate::genui::column_frame_key(s)).flatten());
            crate::style::markdown_styled_wrap::<S, _>(
                p, segment, fade, streaming, markdown_style(p, p.text, width), highlights,
                crate::copied::current(s), media.get_or_init(&make_media).clone(), &tips, prompt, links.clone(), wrap,
            )
        })
    } else {
        None
    };
    let media_el = if video_el.is_none()
        && !streaming
        && s.transcript_media()
        && scan.is_none_or(|sc| sc.has(FLAG_TICK))
    {
        let cfg = crate::media::Config::read(true, s.knobs());
        let media = std::cell::OnceCell::new();
        crate::media::gallery::reply_markdown(s, p, session, row_key, src, &cfg, media_skip, message, col_w, |range, suffix| {
            let marks = crate::genui::hits_in(hits, &range);
            let active = marks.iter().position(|(_, _, on)| *on);
            let ranges: Vec<_> = marks.iter().map(|(_, m, _)| m.clone()).collect();
            let highlights = marks.iter().map(|(i, m, on)| (m.as_slice(), crate::style::markdown_mark(p, *i, *on))).collect();
            let owned;
            let segment = if suffix.is_empty() { &src[range.clone()] } else { owned = format!("{}{suffix}", &src[range.clone()]); owned.as_str() };
            let seg_scope = format!("{row_key}-m-{}", range.start);
            if let Some(view) = crate::genui::reply(s, p, session, &seg_scope, segment, fade, streaming, hits.map(|_| (ranges.as_slice(), active)), &tips, links.clone()) {
                return view;
            }
            let (width, bool_code_ov) = super::group_hash::markdown_width(s, segment);
            let wrap = crate::style::CodeWrap::of(s, &seg_scope)
                .with_overflow_frame(bool_code_ov.then(|| crate::genui::column_frame_key(s)).flatten());
            crate::style::markdown_styled_wrap::<S, _>(
                p, segment, fade, streaming, markdown_style(p, p.text, width), highlights,
                crate::copied::current(s), media.get_or_init(&make_media).clone(), &tips, prompt, links.clone(), wrap,
            )
        })
    } else {
        None
    };
    let (el, row_max_w, wide) = video_el
        .or(media_el)
        .map_or_else(|| render(src, hits, s.find_markdown_highlights(p, row_key)), |v| (v, col_w, false));
    let el = match message {
        Some(id) => crate::images::menu::on_message::<S>(el, "", id),
        None => el,
    };
    (el, row_max_w, wide)
}

/// Convenience wrapper with explicit body colour and diagram max width.
pub fn markdown_colored<S: TimelineHost>(p: &Pal, src: &str, fade: f32, streaming: bool, color: Color, width: f32) -> El {
    markdown_tinted::<S>(p, src, fade, streaming, color, width)
}