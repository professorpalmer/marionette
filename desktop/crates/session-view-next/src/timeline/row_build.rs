//! Per-row memoized element builders for [`RowSpec::build`].
//!
//! Every `RowContent::Turn` variant (`Group`, `Events`, `Subagent`, `Question`, `Thought`, `Calls`)
//! reconstructs its own `Step`s directly from `loc` / `group: Rc<Vec<Loc>>` over its narrow message
//! span, eliminating whole-turn `turns::fold_with_flags` on row build, and keys its `rune::memo` on
//! its own slice rather than the growing turn's `*end`.

mod pending;
mod stream_key;

use std::collections::HashMap;
use std::hash::{Hash, Hasher};

use opencode_kit::model::{self, Message, Part, Transcript};
use rune::{El, col, text};

use super::group_hash::{
    self, RowMemoContext, calls_busy, extra_after_for, has_mermaid_fence, steps_from_locs,
    steps_have_mermaid_fence, steps_may_have_math,
};
use super::stamp_cache::{self, CacheWrite, TimelineRowCtx};
use super::row_height::{
    FLAG_FENCE, FLAG_IMG, FLAG_LINK, FLAG_MATH, FLAG_MERMAID, FLAG_SES, FLAG_TICK, FLAG_UI,
    FLAG_VIDEO, TextScan, text_scan, text_scan_prefix,
};
use super::{
    EAGER_ROWS, Projection, ROW_BUILDS, RowContent, RowSpec, TurnRowKind, attachments,
    entries_in, footer_text, parts, prompt_dir, reply_hover, rhythm, settled_tail, turn_tail,
};
use crate::TimelineHost;
use crate::detail::Category;
use crate::palette::Pal;
use crate::run_state::{LiveActivity, TurnTailState};
use crate::style::UI;
use crate::turns::{self, Block, Step};

/// Virtual-row root modifiers applied inside `rune::memo` so placeholders stay unmodified.
#[derive(Clone, Copy)]
pub(super) struct RowShell<'a> {
    pub(super) highlighted: bool,
    pub(super) marks: &'a crate::recall::Marks,
    pub(super) shaped: bool,
    pub(super) mark_id: u64,
    pub(super) focus_key: &'a str,
}

/// The reply label of the React transcript (`ref-spec.json` `span` "pilot"): 10 px at 600,
/// line height 15, tracking 0.5, upper case, `text-faint`, 0.125 rem in from each side, and
/// 0.125 rem over the reply's words.
const PILOT_LABEL: rune::TextStyle = rune::TextStyle::new(10.0, 600.0).lh(15.0).tracking(0.5).family(crate::style::MN_SANS);

fn pilot_label(p: &Pal) -> El {
    let pad = crate::style::mn_rem(0.125);
    rune::row()
        .key("pilot-label")
        .px(pad)
        .mb(pad)
        .child(text("PILOT").font(PILOT_LABEL).color(p.faint))
}

/// The words of the turn that message `mi` starts, its text parts joined by blank lines, for
/// the reply's "Copy message".
fn reply_words(t: &Transcript, mi: usize) -> String {
    let mut out: Vec<String> = Vec::new();
    for m in t.messages.get(mi..).into_iter().flatten() {
        match m {
            Message::User { .. } | Message::Note { .. } => break,
            Message::Assistant(a) => out.extend(a.parts.iter().filter_map(|x| match x {
                Part::Text { text } if !text.is_blank() => Some(text.with_str(|s| s.trim().to_owned())),
                _ => None,
            })),
            _ => {}
        }
    }
    out.join("\n\n")
}

/// The id and words of the prompt over reply message `mi` when that reply is the last turn of
/// the transcript (React `isLastAssistant` with `lastUserText`); `None` otherwise, and for a typed
/// slash command: only a stored prompt (`marionette_wire::user_id`) can go to the backend again.
fn last_prompt_of(t: &Transcript, mi: usize) -> Option<(String, String)> {
    if t.messages.get(mi + 1..)?.iter().any(|m| matches!(m, Message::User { .. })) {
        return None;
    }
    // A prompt of images alone has no words to send again, and a typed slash command is not stored (`_u`).
    t.messages[..mi.min(t.messages.len())]
        .iter()
        .rev()
        .find_map(|m| match m {
            Message::User { id, text } => Some((id, text)),
            _ => None,
        })
        .filter(|(id, text)| id.ends_with("_u") && !text.is_blank())
        .map(|(id, text)| (id.clone(), text.to_string()))
}

/// "Execute this plan" under the reply of a Plan turn (`AssistantMessage`).
fn execute_plan_button<S: TimelineHost>(p: &Pal, session: &str, body: &str) -> El {
    use crate::style::mn_rem;
    let (session, plan) = (session.to_owned(), body.trim().to_owned());
    // `text-black/90`.
    let ink = crate::style::mn_color("#000000e6");
    rune::row().key("execute-plan-row").mt(mn_rem(0.5)).child(
        rune::row()
            .key("execute-plan")
            .role("button")
            .label("Execute this plan")
            .h(26.0)
            .px(mn_rem(0.75))
            .gap(mn_rem(0.375))
            .center_y()
            .radius(mn_rem(0.375))
            .fill(p.accent)
            .cursor(rune::Cursor::Pointer)
            .focusable(true)
            .child(rune::icon(&crate::style::MN_PLAY, 11.0).color(ink))
            .child(text("Execute this plan").font(crate::receipts::UI_12_BOLD).color(ink).single_line())
            .on_press(move |s: &mut S, tx: &mut rune::Tx| s.execute_plan(&session, &plan, tx)),
    )
}

/// Whether text part `part` of message `mi` is the first words of its turn: no text before it
/// since the prompt. The React transcript puts the reply label over these words only.
fn first_reply_text(t: &Transcript, mi: usize, part: usize) -> bool {
    let has_words = |parts: &[Part]| parts.iter().any(|x| matches!(x, Part::Text { text } if !text.is_blank()));
    if let Some(Message::Assistant(a)) = t.messages.get(mi)
        && has_words(&a.parts[..part.min(a.parts.len())])
    {
        return false;
    }
    for m in t.messages[..mi.min(t.messages.len())].iter().rev() {
        match m {
            Message::User { .. } | Message::Note { .. } => return true,
            Message::Assistant(a) if has_words(&a.parts) => return false,
            _ => {}
        }
    }
    true
}

impl RowSpec {
    /// An inter-turn gap's drawn height: its own space plus the seam divider beside it.
    pub(super) fn gap_height<S: TimelineHost>(s: &S, height: f32, divider: Option<crate::compaction::Beside>) -> f32 {
        (height + divider.map_or(0.0, |beside| crate::compaction::side(s, beside))).max(0.0).round()
    }

    fn gap_el<S: TimelineHost>(s: &S, height: f32, divider: Option<crate::compaction::Beside>) -> El {
        rune::el().w_full().h(Self::gap_height(s, height, divider)).inert().a11y_hidden().no_scroll_anchor().fold_glide(opencode_ui::roll::SLIDE).fold_feather(0.0)
    }

    pub(super) fn apply_shell(&self, p: &Pal, shell: Option<RowShell<'_>>, el: El) -> El {
        let Some(sh) = shell else { return el };
        let el = if sh.highlighted { el.fill(p.accent.alpha(0.12)).radius(8.0) } else { el };
        sh.marks.attach_row(&self.key, el, sh.shaped).focus_return(sh.focus_key.to_owned())
    }

    /// Memoizes a row at its own root key (`self.key`) with highlight, `marks.attach_row`, and
    /// `focus_return` applied *inside* the closure so the returned placeholder stays unmodified for
    /// Rune's `same_root_el` flattened-node reuse while preserving exact `{row_key}/{child}` paths.
    fn memo_row(&self, p: &Pal, shell: Option<RowShell<'_>>, tag: u8, ver: impl Hash, build: impl FnOnce() -> El) -> El {
        let ver_hash = stamp_cache::hash_content_ver(tag, ver);
        self.memo_row_hashed(p, shell, ver_hash, build)
    }

    fn memo_row_hashed(&self, p: &Pal, shell: Option<RowShell<'_>>, ver_hash: u64, build: impl FnOnce() -> El) -> El {
        let combined = stamp_cache::combine_shell_ver(ver_hash, shell);
        rune::memo(self.key.as_str(), combined, || {
            ROW_BUILDS.set(ROW_BUILDS.get() + 1);
            self.apply_shell(p, shell, build())
        })
    }

    /// A reply's text part (part `part` of message `mi`), its words held back for Grow, then
    /// show (`line_reveal`). The text a turn's footer copies shares its tail's hover
    /// (`reply_hover`), the tail being a row of its own under it.
    #[allow(clippy::too_many_arguments)]
    fn text_row<S: TimelineHost>(&self, s: &S, p: &Pal, t: &Transcript, mi: usize, part: usize, body: &str, fade: f32, live: bool, pt: f32, footer: bool, scan: Option<TextScan>) -> El {
        let (message, prompt, full_len) = (t.messages[mi].id(), prompt_dir(t, mi), body.len());
        let paced = s.line_hold().paced(&t.session, message, part);
        let body = paced.filter(|&n| body.is_char_boundary(n)).map_or(body, |n| &body[..n]);
        let streaming = live || paced.is_some();
        let proof = streaming.then(|| t.text_append_proof(mi, part)).flatten();
        let body_scan = text_scan_prefix(scan, (body.len() < full_len).then_some(proof).flatten(), body, full_len);
        let stream_key = stream_key::for_text_part(s, &t.session, message, part, &self.key, body.len(), full_len, streaming, proof);
        let reveal = if streaming { fade } else { 0.0 };
        let trim_bottom = rhythm::prose_bottom_trim(body);
        let media_skip = if !streaming && s.transcript_media() && body_scan.map_or_else(|| body.contains('`'), |sc| sc.has(FLAG_TICK))
            && crate::media::Config::read(true, s.knobs()).dedupe == crate::media::Dedupe::Tools {
            crate::media::turn::turn_tool_media(&t.messages[crate::media::turn::turn_range(t, mi)], s.timeline_detail())
        } else { Vec::new() };
        let (md_el, max_w, wide) = super::markdown_view_top(s, p, &t.session, &self.key, body, reveal, streaming, Some(message), prompt, body_scan, &media_skip, stream_key);
        let md_el = if trim_bottom > 0.0 { md_el.mb(-trim_bottom) } else { md_el };
        let first = first_reply_text(t, mi, part);
        let label = first.then(|| pilot_label(p));
        // React `AssistantMessage`: the words are at most 590.2 wide (`pr` 52.6 in a 642.8
        // body), and "Copy message" (22.5 pt, 13 pt icon) sits 30.1 right of them, level with
        // the first line, shown while the reply is hovered.
        let gutter = crate::style::mn_rem(0.125);
        // React `onRegenerate`: only on the last reply, while no turn runs, under a prompt.
        let regen = (first && !streaming && !s.is_session_live(&t.session))
            .then(|| last_prompt_of(t, mi))
            .flatten()
            .map(|(pid, prompt)| {
                let session = t.session.clone();
                crate::style::mn_action(p, "regen", "Regenerate response", &crate::style::MN_REFRESH, 22.5, 13.0)
                    .on_press(move |s: &mut S, tx: &mut rune::Tx| s.regenerate_reply(&session, &pid, &prompt, tx))
            });
        let actions_w = 22.5 + regen.as_ref().map_or(0.0, |_| 22.5 + crate::style::mn_rem(0.25));
        let copy = (first && !streaming).then(|| {
            let words = reply_words(t, mi);
            let el = crate::style::mn_copy_action(p, format!("copy-r-{message}"), move |_: &S| words.clone(), 22.5, 13.0, &crate::copied::current(s));
            let idle = if crate::style::hover_none() { 1.0 } else { 0.0 };
            // React: `flex items-center gap-1`, Regenerate before Copy.
            rune::row().key("reply-actions").gap(crate::style::mn_rem(0.25)).children(regen).child(el).mt(gutter).group_opacity(idle, 1.0)
        });
        let plan = (!streaming && s.is_plan_reply(&t.session, body)).then(|| execute_plan_button::<S>(p, &t.session, body));
        // A row with a wide table is wider than the reading column and has the same centre. What
        // is not a table stays in a box of the column's width in its middle. Each reply has the
        // same boxes, so a table that arrives in a live reply keeps the words over it as they are.
        let up_to = |key: &'static str, width: f32, el: El| col().key(key).w_full().max_w(width).self_center().child(el);
        let in_column = |key: &'static str, el: El| up_to(key, crate::style::mn_column_w(), el);
        let words_w = if wide { max_w } else { crate::style::mn_prose_w() };
        let words_box = col().w_full().max_w(words_w).min_w(0.0).pt(gutter).pb(gutter).child(md_el);
        let words_box = up_to("words", max_w, words_box);
        let actions = copy.map(|copy| {
            // A reply that starts with a table: the buttons sit level with the label over it.
            let top = if wide && body.trim_start().starts_with('|') { -PILOT_LABEL.line_height } else { 0.0 };
            rune::row().key("reply-actions-line").pin(Some(0.0), Some(top), Some(0.0), None).child(
                in_column("reply-actions-column", rune::row().w_full().pl(crate::style::mn_column_w() - actions_w - crate::style::mn_rem(2.25)).child(copy)),
            )
        });
        let body_row = col()
            .key("reply-body")
            .w_full()
            .hover_group_focus()
            .hover_motion(crate::style::HOVER_FADE, crate::style::HOVER_FADE)
            .child(words_box)
            .children(plan.map(|plan| in_column("plan", plan)))
            .children(actions);
        let row = self.wrap_at(s, max_w, 0.0, col().w_full().pt(if body.trim().is_empty() { 0.0 } else { pt }).children(label.map(|l| in_column("label", l))).child(body_row));
        // Marionette: the last words still run out after the model ends (`paced`). A new line in
        // that time grows softly too, as in a live reply.
        let row = if streaming && !self.streaming { row.streaming(true) } else { row };
        match reply_hover(t, mi, part, live, footer) {
            Some(group) => row.hover_group_shared(group).hover_motion(crate::style::INSTANT, crate::style::INSTANT),
            None => row,
        }
    }

    pub fn build<S: TimelineHost>(&self, s: &S, p: &Pal, t: &Transcript, proj: &Projection, fade: f32, latest_copy: Option<usize>) -> El {
        let ctx = TimelineRowCtx::new(s, p, &t.session, Some(t), crate::style::sticky_top(), 0, fade, latest_copy);
        self.build_with(s, p, t, proj, &ctx, None, None)
    }

    #[allow(clippy::too_many_lines, clippy::too_many_arguments)]
    pub(super) fn build_with<S: TimelineHost>(
        &self,
        s: &S,
        p: &Pal,
        t: &Transcript,
        proj: &Projection,
        ctx: &TimelineRowCtx,
        shell: Option<RowShell<'_>>,
        cache: Option<CacheWrite>,
    ) -> El {
        let eager = EAGER_ROWS.get();
        if let RowContent::Gap { height, divider } = &self.content {
            let h_bits = Self::gap_height(s, *height, *divider).to_bits();
            if !eager {
                return rune::memo(self.key.as_str(), (h_bits, ctx.reduced_motion), || {
                    ROW_BUILDS.set(ROW_BUILDS.get() + 1);
                    Self::gap_el(s, *height, *divider)
                });
            }
            ROW_BUILDS.set(ROW_BUILDS.get() + 1);
            return Self::gap_el(s, *height, *divider);
        }
        let k = s.knobs();
        let fade = ctx.fade;
        let find_ver = cache.map_or_else(|| crate::mn::row_stamp(s, &self.key), |c| c.find_ver);
        let cx = RowMemoContext { base: ctx.base(&t.session, find_ver, self.streaming) };
        if !eager {
            match &self.content {
                RowContent::TurnText { message, part, live, pt } => {
                    if let Message::Assistant(a) = &t.messages[*message]
                        && let Some(Part::Text { text: body }) = a.parts.get(*part)
                    {
                        // Live text borrows here. Only a settled, compressed part decompresses.
                        let body_cow = body.as_cow();
                        let body: &str = &body_cow;
                        let scan = text_scan(a.part_gen(*part), t.text_append_proof(*message, *part), body, *live);
                        let may_ui = scan.has(FLAG_UI)
                            || (*live && scan.has(FLAG_FENCE) && !body.ends_with('\n') && {
                                let tail = body.rfind('\n').map_or(0, |i| i + 1);
                                crate::genui::may_have_ui(&body[tail..], true)
                            });
                        let ui_on = may_ui && s.code_block_lang("ui");
                        let dw = if ui_on { crate::genui::width(s).to_bits() } else if scan.has(FLAG_MERMAID) { crate::genui::diagram_width(s).to_bits() } else { 0 };
                        let hold = s.line_hold();
                        let paced = (!hold.is_empty()).then(|| hold.paced(&t.session, &a.id, *part)).flatten();
                        let line = (ctx.experiments_ver, paced);
                        let has_fence = scan.has(FLAG_FENCE);
                        let copied = has_fence.then(|| crate::copied::stamp(s));
                        let wrap = has_fence.then(|| (ctx.wrap_code, group_hash::code_wrap_stamp(s.code_wrap_overrides(), &self.key)));
                        let has_math = scan.has(FLAG_MATH);
                        if has_math && let Some(m) = s.math_client() {
                            m.hold();
                        }
                        let math_gen = has_math.then(|| rune_kit::math::version(&self.key));
                        let footer = ctx.last_text_part == Some((*message, *part));
                        let pictures = (scan.has(FLAG_IMG) || scan.has(FLAG_LINK)).then(|| {
                            let m = s.media_store();
                            let directory = s.session_directory(&t.session);
                            (m.markdown.version(), m.viewing.as_ref().map(|v| v.id.as_str()), directory)
                        });
                        let own = parts::has_reply_hover(t, *message, *part, *live, footer).then(|| t.messages[*message].id());
                        let chips = scan.has(FLAG_SES).then(|| crate::session_chips::version(s, body));
                        let code = (!*live && scan.has(FLAG_TICK)).then(|| s.code_links_version(&t.session));
                        let videos = (!*live && scan.has(FLAG_VIDEO)).then(|| {
                            (
                                s.media_store().videos.version(),
                                s.session_directory(&t.session),
                            )
                        });
                        let inline_media = (!*live && s.transcript_media() && scan.has(FLAG_TICK))
                            .then(|| crate::media::turn::text_media_stamp(s, t, *message, ctx.media_cfg, ctx.detail));
                        // Copy takes the words of the whole turn, and Regenerate goes away while a turn runs.
                        let actions = (!*live && first_reply_text(t, *message, *part)).then(|| {
                            (
                                reply_words(t, *message),
                                crate::copied::is_copied_prefixed(s, "copy-r-", t.messages[*message].id()),
                                !s.is_session_live(&t.session) && last_prompt_of(t, *message).is_some(),
                            )
                        });
                        let reveal = if *live || line.1.is_some() { fade } else { 0.0 };
                        let ver = (
                            cx.base,
                            (scan.hash, body.len()),
                            [*live, ui_on],
                            [pt.to_bits(), reveal.to_bits()],
                            dw,
                            scan.has(FLAG_FENCE).then(|| s.diagrams().hidden_in(body)).flatten(),
                            line,
                            (copied, wrap, math_gen, pictures, chips, own, (code, videos, inline_media, actions)),
                        );
                        let ver_hash = stamp_cache::hash_content_ver(stamp_cache::TAG_TURN_TEXT, ver);
                        if let Some(w) = cache && !*live && !scan.has(FLAG_UI) && !scan.has(FLAG_MERMAID) && !scan.has(FLAG_SES) {
                            stamp_cache::store(s, t, self, proj, ctx, w, ver_hash, stamp_cache::turn_dep_end(t, *message), has_math, has_math, None, Box::new([]));
                        }
                        return self.memo_row_hashed(p, shell, ver_hash, || {
                            if has_math {
                                rune_kit::math::collect(&self.key, || self.text_row(s, p, t, *message, *part, body, reveal, *live, *pt, footer, Some(scan)))
                            } else {
                                self.text_row(s, p, t, *message, *part, body, reveal, *live, *pt, footer, Some(scan))
                            }
                        });
                    }
                }
                RowContent::Turn { start, end, pt, detail: row } => {
                    let block = row.block as usize;
                    let (end, live) = proj.turn_bounds(*start, *end, row.live);
                    let shimmers = row.shimmers && live;
                    let (detail, script_diffs, flatten_cm) = (ctx.detail, ctx.script_diffs, ctx.flatten_cm);
                    let flat_exec = script_diffs && !flatten_cm;
                    let turn_cx = ctx.turn(cx.base);
                    match &row.kind {
                        TurnRowKind::Group { after_changes, group, .. } if !shimmers => {
                            let disclosure = self.disclosure();
                            let open = crate::disclosure::is_open(s, &disclosure, disclosure.starts_with("r-") && detail.expanded(Category::Thinking));
                            let shutting = !open && crate::disclosure::is_shutting(s, &disclosure);
                            let after = flat_exec && *after_changes;
                            let range = group
                                .first()
                                .zip(group.last())
                                .map_or(*start..end, |(first, last)| {
                                    *start + first.entry as usize..*start + last.entry as usize + 1
                                });
                            let mut can_memo = true;
                            let mut cached_steps = None;
                            let mut group_has_math = false;
                            let open_aux = if open || shutting {
                                match (!group.is_empty()).then(|| steps_from_locs(group, &t.messages[*start..range.end], script_diffs)).flatten() {
                                    Some(steps) => {
                                        let has_math = steps_may_have_math(&steps);
                                        group_has_math = has_math;
                                        if has_math && let Some(m) = s.math_client() {
                                            m.hold();
                                        }
                                        if calls_busy(&steps, live) {
                                            can_memo = false;
                                            None
                                        } else {
                                            let async_ver = (
                                                has_math.then(super::row_height::math_version_tracked),
                                                steps_have_mermaid_fence(&steps).then(|| s.diagrams().open_id()),
                                            );
                                            let aux = (cx.tools_aux(s, Some(&self.key), &steps), async_ver);
                                            cached_steps = Some(steps);
                                            Some(aux)
                                        }
                                    }
                                    None => {
                                        can_memo = false;
                                        None
                                    }
                                }
                            } else {
                                None
                            };
                            if can_memo {
                                let slice_hash = if open || shutting {
                                    group_hash::detail_of(s, t, range.clone(), &detail, script_diffs, flatten_cm)
                                } else {
                                    group_hash::of(s, t, range.clone(), !group.is_empty(), &detail, script_diffs, flatten_cm)
                                };
                                let tile_ver = (!group.is_empty() && disclosure.contains(":events:"))
                                    .then(|| group_hash::events_tile_stamp(s, group, &t.messages[*start..range.end], script_diffs))
                                    .flatten();
                                let ver = (
                                    turn_cx,
                                    slice_hash,
                                    (open || shutting).then_some((*start, range.end)),
                                    (group.is_empty().then_some(block), group.as_ref()),
                                    ([live, open, shutting, after], s.expanded().opening_tail_skip(&disclosure)),
                                    [pt.to_bits(), fade.to_bits()],
                                    (open_aux, tile_ver, s.mn().tools_version()),
                                // A group with no fold header shows its cards and thoughts while it is not open.
                                (s.expanded().stamp("tool:"), s.expanded().stamp("r-"), crate::copied::stamp_containing(s, "trace:")),
                                );
                                let ver_hash = stamp_cache::hash_content_ver(stamp_cache::TAG_GROUP, ver);
                                if let Some(w) = cache && !live && !group.is_empty() && !(ctx.tiles() && disclosure.contains(":events:")) {
                                    let ids = cached_steps.as_deref().map_or_else(|| Box::new([]) as Box<[Box<str>]>, stamp_cache::collect_action_ids);
                                    let shell_ver = (open || shutting).then(|| s.shell_output_version());
                                    stamp_cache::store(s, t, self, proj, ctx, w, ver_hash, range.end, group_has_math, false, shell_ver, ids);
                                }
                                return self.memo_row_hashed(p, shell, ver_hash, || {
                                    if !group.is_empty()
                                        && let Some(steps) = cached_steps.or_else(|| steps_from_locs(group, &t.messages[*start..range.end], script_diffs))
                                    {
                                        let _extra_after = extra_after_for(&steps, after);
                                        return self.wrap(s, turns::group(s, p, &t.session, &self.key, &steps, live, fade).pt(*pt));
                                    }
                                    let visible = &t.messages[..t.visible_len(s.session_revert(&t.session))];
                                    let blocks = turns::fold_with_flags((&t.session, *start), &entries_in(visible, &t.messages[*start..end], &detail), live, &detail, script_diffs, flatten_cm);
                                    self.wrap_block(s, &t.session, &blocks, block, live, flat_exec, turns::block_row(s, p, &t.session, &blocks, block, *start..end, live, fade, *pt, flat_exec))
                                });
                            }
                        }
                        TurnRowKind::Events { group } => {
                            if let Some((first, last)) = group.first().zip(group.last()) {
                                let range = *start + first.entry as usize..*start + last.entry as usize + 1;
                                let open = s.expanded().contains(&self.key);
                                let shutting = !open && crate::disclosure::is_shutting(s, &self.key);
                                let tile_ver = group_hash::events_tile_stamp(s, group, &t.messages[*start..range.end], script_diffs);
                                let ver = (
                                    turn_cx,
                                    group_hash::of(s, t, range.clone(), true, &detail, script_diffs, flatten_cm),
                                    group.as_ref(),
                                    pt.to_bits(),
                                    ([open, shutting], tile_ver),
                                );
                                let ver_hash = stamp_cache::hash_content_ver(stamp_cache::TAG_EVENTS, ver);
                                if let Some(w) = cache && !live && !ctx.tiles() {
                                    stamp_cache::store(s, t, self, proj, ctx, w, ver_hash, range.end, false, false, None, Box::new([]));
                                }
                                return self.memo_row_hashed(p, shell, ver_hash, || {
                                    let Some(steps) = steps_from_locs(group, &t.messages[*start..range.end], script_diffs) else { return self.wrap(s, col()) };
                                    self.wrap(s, turns::events_row(s, p, &t.session, &self.key, &steps).pt(*pt))
                                });
                            }
                        }
                        TurnRowKind::Subagent { loc: at } => {
                            let mi = *start + at.entry as usize;
                            if let Some(step) = at.step(&t.messages[*start..(mi + 1).min(t.messages.len())], script_diffs) {
                                let sub_ver = group_hash::subagent_row_stamp(s, &t.session, &step);
                                let ver = (
                                    turn_cx,
                                    group_hash::detail_of(s, t, mi..mi + 1, &detail, script_diffs, flatten_cm),
                                    *at,
                                    sub_ver,
                                    pt.to_bits(),
                                );
                                return self.memo_row(p, shell, stamp_cache::TAG_SUBAGENT, ver, || {
                                    self.wrap(s, turns::subagent_row(s, p, &t.session, &step, block).pt(*pt))
                                });
                            }
                        }
                        TurnRowKind::Question { loc: at } => {
                            let mi = *start + at.entry as usize;
                            if let Some(Step::Tool { id, status, payload, .. }) = at.step(&t.messages[*start..(mi + 1).min(t.messages.len())], script_diffs) {
                                let expanded = s.expanded();
                                let qstate = expanded.get_prefixed("question-", id);
                                let open = qstate.is_none_or(|d| d == crate::disclosure::Disclosure::Open);
                                let shutting = matches!(qstate, Some(crate::disclosure::Disclosure::Shutting { .. }));
                                let err_stamp = expanded.stamp_parts("tool:", id, "");
                                let ver = (
                                    turn_cx,
                                    group_hash::detail_of(s, t, mi..mi + 1, &detail, script_diffs, flatten_cm),
                                    *at,
                                    ([open, shutting], err_stamp),
                                    pt.to_bits(),
                                    (s.tool_row_action_version(id), s.session_directory(&t.session), crate::copied::stamp(s)),
                                );
                                let ver_hash = stamp_cache::hash_content_ver(stamp_cache::TAG_QUESTION, ver);
                                if let Some(w) = cache && !live {
                                    stamp_cache::store(s, t, self, proj, ctx, w, ver_hash, mi + 1, false, false, None, Box::from([Box::<str>::from(id)]));
                                }
                                return self.memo_row_hashed(p, shell, ver_hash, || {
                                    self.wrap_question(s, id, status, payload, crate::question_row::view(s, p, &t.session, id, status, payload).pt(*pt))
                                });
                            }
                        }
                        TurnRowKind::Thought { thinking, group } if !shimmers => {
                            if let Some((first, last)) = group.first().zip(group.last()) {
                                let range = *start + first.entry as usize..*start + last.entry as usize + 1;
                                let slice = &t.messages[*start..range.end];
                                let default_open = detail.expanded(Category::Thinking);
                                let first_step = first.step(slice, script_diffs);
                                let (open, shutting) = match first_step {
                                    Some(Step::Thought { msg, index, .. }) => {
                                        if s.expanded().none_touched() {
                                            (default_open, false)
                                        } else {
                                            let rkey = format!("r-{msg}-{index}");
                                            let o = crate::disclosure::is_open(s, &rkey, default_open);
                                            (o, !o && crate::disclosure::is_shutting(s, &rkey))
                                        }
                                    }
                                    _ => (false, false),
                                };
                                let mut cached_steps = None;
                                let mut has_math = false;
                                let mut has_mermaid = false;
                                let mut can_memo = first_step.is_some();
                                if can_memo && (open || shutting) {
                                    match steps_from_locs(group, slice, script_diffs) {
                                        Some(steps) => {
                                            has_math = steps_may_have_math(&steps);
                                            if has_math && let Some(m) = s.math_client() { m.hold(); }
                                            has_mermaid = steps_have_mermaid_fence(&steps);
                                            cached_steps = Some(steps);
                                        }
                                        None => can_memo = false,
                                    }
                                }
                                if can_memo {
                                    let copied = (open || shutting).then(|| crate::copied::stamp(s));
                                    let async_ver = (has_math.then(|| super::row_height::math_row_version_tracked(&self.key)), has_mermaid.then(|| s.diagrams().open_id()));
                                    let ver = (turn_cx, group_hash::of(s, t, range.clone(), true, &detail, script_diffs, flatten_cm), group.as_ref(), [live, *thinking, open, shutting], [pt.to_bits(), fade.to_bits()], copied, async_ver);
                                    let ver_hash = stamp_cache::hash_content_ver(stamp_cache::TAG_THOUGHT, ver);
                                    if let Some(w) = cache && !live {
                                        stamp_cache::store(s, t, self, proj, ctx, w, ver_hash, range.end, has_math, has_math, None, Box::new([]));
                                    }
                                    return self.memo_row_hashed(p, shell, ver_hash, || {
                                        let Some(steps) = cached_steps.or_else(|| steps_from_locs(group, slice, script_diffs)) else { return self.wrap(s, col()) };
                                        let build = || self.wrap(s, turns::thought_row(s, p, &steps, live, *thinking, fade, *pt));
                                        if has_math { rune_kit::math::collect(&self.key, build) } else { build() }
                                    });
                                }
                            }
                        }
                        TurnRowKind::Calls { kind: ckind, after_changes, script_loc, group } => {
                            if let Some((first, last)) = group.first().zip(group.last()) {
                                let lo_entry = script_loc.map_or(first.entry, |sl| sl.entry.min(first.entry));
                                let hi_entry = script_loc.map_or(last.entry, |sl| sl.entry.max(last.entry));
                                let range = *start + lo_entry as usize..*start + hi_entry as usize + 1;
                                let slice = &t.messages[*start..range.end];
                                if let Some(steps) = steps_from_locs(group, slice, script_diffs)
                                    && !calls_busy(&steps, live)
                                {
                                    let after = flat_exec && *after_changes;
                                    let eff_script = script_loc.filter(|_| flat_exec);
                                    let aux = cx.tools_aux(s, None, &steps);
                                    let tool_media_ver = s.transcript_media().then(|| crate::media::turn::tool_media_stamp(t, *start, ctx.media_cfg));
                                    let ver = (
                                        turn_cx,
                                        group_hash::detail_of(s, t, range.clone(), &detail, script_diffs, flatten_cm),
                                        (group.as_ref(), *ckind, after, eff_script),
                                        live,
                                        pt.to_bits(),
                                        aux,
                                        tool_media_ver,
                                    );
                                    let ver_hash = stamp_cache::hash_content_ver(stamp_cache::TAG_CALLS, ver);
                                    if let Some(w) = cache && !live {
                                        stamp_cache::store(s, t, self, proj, ctx, w, ver_hash, range.end, false, false, Some(s.shell_output_version()), stamp_cache::collect_action_ids(&steps));
                                    }
                                    return self.memo_row_hashed(p, shell, ver_hash, || {
                                        let script_step = eff_script.and_then(|sl| sl.step(slice, script_diffs));
                                        let out_after = match &script_step {
                                            Some(st) => turns::output_after_from_script(st, &steps),
                                            None => HashMap::new(),
                                        };
                                        self.wrap_calls(s, &t.session, *ckind, &steps, live, after, turns::calls_row(s, p, &t.session, *ckind, &steps, live, after, &out_after, *pt))
                                    });
                                }
                            }
                        }
                        _ => {}
                    }
                }
                RowContent::User { message, above, below, top } => {
                    let layout = pending::PromptLayout { above: *above, below: *below, top: *top };
                    if let Some(el) = self.memo_user_row(s, p, t, proj, ctx, &cx, shell, cache, (*message, layout)) {
                        return el;
                    }
                }
                RowContent::Pending { id, above, below, top } => {
                    let layout = pending::PromptLayout { above: *above, below: *below, top: *top };
                    if let Some(el) = self.memo_pending_row(s, p, t, ctx, &cx, shell, (id, layout)) {
                        return el;
                    }
                }
                RowContent::PendingFooter => {
                    return self.memo_pending_footer_row(s, p, ctx, &cx, shell);
                }
                RowContent::TurnFooter { reply, anchor, interrupted, sources } => {
                    let (reply, anchor) = (reply.map(|i| i as usize), *anchor as usize);
                    let keep_copy = reply.is_some() && ctx.latest_copy == reply;
                    let meta = reply.map(|i| parts::reply_meta_stamp(s, t, i));
                    let chip = reply.filter(|_| *sources && !*interrupted).and_then(|i| parts::sources_of(s, t, i));
                    let favicons = (chip.is_some() && ctx.sources_icons)
                        .then(|| s.media_store().markdown.version());
                    let footer_ver = s.message_footer_version();
                    let footer_info = (footer_ver != 0)
                        .then(|| super::tail::turn_footer_info(t, reply.unwrap_or(anchor), true))
                        .flatten();
                    let ids = (t.messages[anchor].id(), reply.map(|i| t.messages[i].id()));
                    let turn_media_ver = (!*interrupted && reply.is_some() && s.transcript_media())
                        .then(|| crate::media::turn::turn_media_stamp(s, t, reply.unwrap_or(anchor), ctx.media_cfg, ctx.detail));
                    let ver = (
                        cx.base,
                        ids,
                        [*interrupted, *sources, keep_copy],
                        crate::copied::stamp(s),
                        (meta, chip),
                        (favicons, footer_ver, footer_info, turn_media_ver),
                        super::tail::turn_worked(t, reply.unwrap_or(anchor)),
                        (crate::mn::changes::footer_stamp(s, t, reply.unwrap_or(anchor)), s.mn().version(), s.mn_version()),
                    );
                    let ver_hash = stamp_cache::hash_content_ver(stamp_cache::TAG_TURN_FOOTER, ver);
                    if let Some(w) = cache {
                        stamp_cache::store(s, t, self, proj, ctx, w, ver_hash, stamp_cache::turn_dep_end(t, reply.unwrap_or(anchor)), false, false, None, Box::new([]));
                    }
                    return self.memo_row_hashed(p, shell, ver_hash, || {
                        self.wrap(s, settled_tail(s, p, t, reply, anchor, *interrupted, *sources, keep_copy))
                    });
                }
                RowContent::TurnTail { reply, anchor, detail: tail_detail } => {
                    let (reply, anchor) = (reply.map(|i| i as usize), *anchor as usize);
                    let (run, busy, tail) = (&tail_detail.run, &tail_detail.busy, &tail_detail.tail);
                    let session = t.session.as_str();
                    let anchor_msg = &t.messages[anchor];
                    let has_text = reply.is_some();
                    let copy_id = t.messages[reply.unwrap_or(anchor)].id();
                    let is_active = s.active_session_id() == Some(session);
                    let mut tk_buf = [0u8; 160];
                    let tk_owned;
                    let tk: &str = if session.len() < tk_buf.len() && run.len() <= tk_buf.len() - 1 - session.len() {
                        let n = session.len();
                        tk_buf[..n].copy_from_slice(session.as_bytes());
                        tk_buf[n] = 0;
                        tk_buf[n + 1..n + 1 + run.len()].copy_from_slice(run.as_bytes());
                        std::str::from_utf8(&tk_buf[..n + 1 + run.len()]).unwrap_or("")
                    } else {
                        tk_owned = format!("{session}\u{0}{run}");
                        tk_owned.as_str()
                    };
                    let draining = reply.is_some_and(|i| s.line_hold().is_draining(session, t.messages[i].id()));
                    let settling = s.working_state().is_settling(session, run);
                    let raw_busy = *busy || draining;
                    let run_st = s.run_state(session);
                    let tail_state = super::tail::tail_state(s, session, run_st, raw_busy, settling, anchor_msg);
                    let shown = tail_state.status().is_none() && has_text;
                    let interrupted = matches!(tail_state, TurnTailState::Interrupted);
                    let detail = ctx.detail;
                    let compacting = super::tail::live_compaction(t, s.session_revert(session));
                    let fades_mask = super::tail::sync_fades(s, session, tk, tail_state, &detail, compacting, shown, interrupted, has_text);
                    let footer_vis = fades_mask.is_some_and(|m| m[2]);
                    let words = crate::working::status(s, run_st);
                    let is_thinking = matches!(tail_state, TurnTailState::Live(LiveActivity::Thinking));
                    let live_thought_ver = (is_thinking
                        && detail.placement(Category::Thinking) == crate::detail::Placement::Grouped)
                        .then(|| {
                            let lt = super::tail::grouped_live_thoughts(s, t, *busy, is_thinking, &detail);
                            let default_open = detail.expanded(Category::Thinking);
                            let open = lt.as_ref().is_some_and(|lt| lt.has_details && crate::disclosure::is_open(s, &lt.key, default_open));
                            let heading = super::tail::thought_heading(s, session, lt.as_ref(), open);
                            let details = lt.map(|lt| {
                                let closing = lt.has_details && !open && crate::disclosure::is_shutting(s, &lt.key);
                                let async_ver = (open || closing).then(|| {
                                    let has_math = lt.parts.iter().any(|pt| rune_kit::math::may_have_math(&pt.body.as_cow()));
                                    if has_math && let Some(m) = s.math_client() { m.hold(); }
                                    (has_math.then(super::row_height::math_version_tracked), lt.parts.iter().any(|pt| pt.body.may_have_mermaid() && has_mermaid_fence(&pt.body.as_cow())).then(|| s.diagrams().open_id()))
                                });
                                let body_hash = (open || closing).then(|| {
                                    let mut h = std::hash::DefaultHasher::new();
                                    fade.to_bits().hash(&mut h);
                                    for part in &lt.parts { (part.body, part.streaming).hash(&mut h); }
                                    h.finish()
                                });
                                (lt.key, lt.has_details, open, closing, body_hash, async_ver)
                            });
                            (heading, details)
                        });
                    {
                        let launch_ver = is_active.then(|| {
                            let f = &s.working_state().fades;
                            (self.key.strip_prefix("tail-").is_some_and(|turn| f.launched(turn)), f.launches())
                        });
                        let retry_stamp = matches!(tail_state, TurnTailState::Live(LiveActivity::Retrying))
                            .then(|| {
                                crate::run_state::open_retry(t, s.session_revert(session))
                                    .map(|r| crate::turn_errors::retry_copy_for(s, r))
                            })
                            .flatten();
                        let sources = (ctx.sources_enabled && !interrupted)
                            .then(|| reply.and_then(|i| parts::sources_of(s, t, i)))
                            .flatten();
                        let favicons = (sources.is_some() && ctx.sources_icons)
                            .then(|| s.media_store().markdown.version());
                        let last_text = reply.and_then(|i| parts::last_reply_text(&t.messages[i])).map(opencode_kit::model::ProseText::as_cow);
                        let last_text = last_text.as_deref();
                        let copy_y = parts::footer_top(last_text, sources.is_some());
                        let footer = super::tail::lane_footer(last_text, has_text, interrupted, sources.is_some());
                        let ended = tail_state.status().is_none();
                        let worked = (ended && !interrupted).then(|| super::tail::turn_worked(t, reply.unwrap_or(anchor))).flatten();
                        let meta = reply.filter(|_| shown || interrupted || footer_vis).map(|i| parts::reply_meta_stamp(s, t, i));
                        let copied = crate::copied::is_copied_prefixed(s, "copy-", copy_id);
                        let footer_ver = s.message_footer_version();
                        let footer_info = (footer_ver != 0)
                            .then(|| super::tail::turn_footer_info(t, reply.unwrap_or(anchor), tail_state.status().is_none()))
                            .flatten();
                        let tail_geom = (
                            [
                                tail.to_bits(),
                                worked.map_or(u32::MAX, |ms| ms as u32),
                                copy_y.to_bits(),
                                footer.to_bits(),
                                crate::knobs::actions_tail(k).duration.to_bits(),
                            ],
                            crate::knobs::working_knobs_stamp(k),
                        );
                        let working_ver = (
                            s.working_state().since(session).map(f64::to_bits),
                            s.working_state().label(),
                            is_active.then(|| s.working_state().transition_gen()),
                        );
                        let turn_media_ver = (shown && !interrupted && s.transcript_media())
                            .then(|| crate::media::turn::turn_media_stamp(s, t, reply.unwrap_or(anchor), ctx.media_cfg, ctx.detail));
                        let ver = (
                            ctx.turn(cx.base),
                            &**run,
                            copy_id,
                            [*busy, draining, settling, has_text, is_active, copied, compacting],
                            (run_st, tail_state, words, fades_mask, working_ver),
                            tail_geom,
                            (live_thought_ver, launch_ver, (retry_stamp, matches!(tail_state, TurnTailState::Live(_)).then(|| s.wait_hint(session)).flatten()), sources, favicons, meta),
                            (s.turn_tail_extra_version(session), footer_ver, footer_info, turn_media_ver,
                                ended.then(|| (crate::mn::changes::footer_stamp(s, t, reply.unwrap_or(anchor)), s.mn().version(), s.mn_version()))),
                        );
                        return self.memo_row(p, shell, stamp_cache::TAG_TURN_TAIL, ver, || {
                            let (el, fold) = turn_tail(s, p, t, &self.key, run, reply, anchor, *busy, *tail, fade);
                            self.wrap_tail(s, el, fold)
                        });
                    }
                }
                RowContent::TurnDiff { from, detail: diff } => {
                    let id = t.messages[diff.idle as usize].id();
                    let state = s.turn_diff(&t.session, from);
                    let expanded = s.expanded();
                    let show_state = expanded.get_prefixed("turn-diff:", id);
                    let open = show_state == Some(crate::disclosure::Disclosure::Open);
                    let shutting = matches!(show_state, Some(crate::disclosure::Disclosure::Shutting { .. }));
                    let ver = (
                        cx.base,
                        (id, &**from, &*diff.files, diff.pt.to_bits()),
                        (ctx.fold, [open, shutting], expanded.stamp_parts("tool:turn-diff-", id, "/"), s.session_directory(&t.session)),
                        crate::turn_diff::state_stamp(&state, open || shutting),
                    );
                    return self.memo_row(p, shell, stamp_cache::TAG_TURN_DIFF, ver, || {
                        self.wrap(s, crate::turn_diff::view_state(s, p, &t.session, id, from, &diff.files, diff.pt, state))
                    });
                }
                RowContent::TurnDivider(run) => {
                    let ver = (cx.base, *run, ctx.divider_gap_bits);
                    return self.memo_row(p, shell, stamp_cache::TAG_TURN_DIVIDER, ver, || {
                        self.wrap(s, crate::compaction::divider_of(s, p, text(opencode_i18n::t!("ui.message.interrupted")).key("label").font(UI).color(p.faint), *run))
                    });
                }
                RowContent::Compaction { message, piece, run } => {
                    if let Message::Compaction(c) = &t.messages[*message as usize]
                        && c.status != model::CompactionStatus::Running
                    {
                        let stamp = crate::compaction::memo_stamp(s, c, *piece, *run);
                        return self.memo_row(p, shell, stamp_cache::TAG_COMPACTION, (cx.base, stamp), || self.wrap(s, crate::compaction::view(s, p, c, *piece, *run)));
                    }
                }
                _ => {}
            }
        }
        let el = self.build_unmemoized(s, p, t, proj, fade, ctx.latest_copy);
        self.apply_shell(p, shell, el)
    }

    #[allow(clippy::too_many_lines)]
    pub(super) fn build_unmemoized<S: TimelineHost>(&self, s: &S, p: &Pal, t: &Transcript, proj: &Projection, fade: f32, latest_copy: Option<usize>) -> El {
        ROW_BUILDS.set(ROW_BUILDS.get() + 1);
        let el = match &self.content {
            RowContent::Gap { height, divider } => return Self::gap_el(s, *height, *divider),
            RowContent::User { message, above, below, top } => {
                return self.build_user_unmemoized(s, p, t, *message, pending::PromptLayout { above: *above, below: *below, top: *top });
            }
            RowContent::Pending { id, above, below, top } => {
                return self.build_pending_unmemoized(s, p, t, id, pending::PromptLayout { above: *above, below: *below, top: *top });
            }
            RowContent::Notice { message, alongside, from, run, pt } => match &t.messages[*message as usize] {
                Message::Notice(n) => {
                    let notice_at = |j: u32| match &t.messages[j as usize] {
                        Message::Notice(x) => Some(x),
                        _ => None,
                    };
                    let top = if crate::turn_errors::is_divider(n) { 0.0 } else { *pt };
                    col().w_full().pt(top).child(crate::turn_errors::notice_in_row(s, p, &self.key, n, alongside.and_then(notice_at), from.and_then(notice_at), *run))
                }
                _ => unreachable!(),
            },
            RowContent::PendingNotice(id, _, pt) => {
                match s.inbox_for(&t.session).and_then(|i| i.waiting_notices().find(|n| n.id == **id)) {
                    Some(n) => col().w_full().pt(*pt).child(crate::turn_errors::notice_in_row(s, p, &self.key, n, None, None, crate::compaction::Run::default())),
                    None => col(),
                }
            }
            RowContent::Error { message, pt } => match &t.messages[*message] {
                Message::Assistant(a) => crate::turn_errors::error(s, p, &t.session, a).pt(*pt),
                _ => unreachable!(),
            },
            RowContent::Compaction { message, piece, run } => match &t.messages[*message as usize] {
                Message::Compaction(c) => crate::compaction::view(s, p, c, *piece, *run),
                _ => unreachable!(),
            },
            RowContent::PendingFooter => parts::pending_footer_row(s, p),
            RowContent::CompactionQueued(run) => crate::compaction::queued(s, p, *run),
            RowContent::TurnDivider(run) => crate::compaction::divider_of(
                s,
                p,
                text(opencode_i18n::t!("ui.message.interrupted")).key("label").font(UI).color(p.faint),
                *run,
            ),
            RowContent::TurnDiff { from, detail: diff } => {
                crate::turn_diff::view(s, p, &t.session, t.messages[diff.idle as usize].id(), from, &diff.files, diff.pt)
            }
            RowContent::TurnTail { reply, anchor, detail: tail } => {
                let (el, fold) = turn_tail(s, p, t, &self.key, &tail.run, reply.map(|i| i as usize), *anchor as usize, tail.busy, tail.tail, fade);
                return self.wrap_tail(s, el, fold);
            }
            RowContent::TurnFooter { reply, anchor, interrupted, sources } => {
                let reply = reply.map(|i| i as usize);
                settled_tail(s, p, t, reply, *anchor as usize, *interrupted, *sources, reply.is_some() && latest_copy == reply)
            }
            RowContent::UserImages { id, pt } => attachments::view(s, p, id).map_or_else(col, |a| col().w_full().child(a)).pt(*pt),
            RowContent::ToolImages { start, end, tools } => {
                let (start, end) = (*start as usize, proj.turn_bounds(*start as usize, *end as usize, false).0);
                attachments::tool_images(s, p, &t.messages[start..end], tools)
            }
            RowContent::TurnText { message, part, live, pt } => match &t.messages[*message] {
                Message::Assistant(a) => match &a.parts[*part] {
                    Part::Text { text: body } => {
                        let body_cow = body.as_cow();
                        let body: &str = &body_cow;
                        let scan = text_scan(a.part_gen(*part), t.text_append_proof(*message, *part), body, *live);
                        return self.text_row(s, p, t, *message, *part, body, fade, *live, *pt, footer_text(t, *message, *part), Some(scan));
                    }
                    _ => unreachable!(),
                },
                _ => unreachable!(),
            },
            RowContent::Turn { start, end, pt, detail: row } => {
                let block = row.block as usize;
                let (end, live) = proj.turn_bounds(*start, *end, row.live);
                let detail = s.timeline_detail();
                let script_diffs = s.full_codemode(&t.session);
                let flatten_cm = s.flatten_code_mode();
                let flat_exec = script_diffs && !flatten_cm;
                match &row.kind {
                    TurnRowKind::Group { after_changes, group, .. } => {
                        if let Some(last) = group.last()
                            && let Some(steps) = steps_from_locs(group, &t.messages[*start..*start + last.entry as usize + 1], script_diffs)
                        {
                            let _grp_end = *start + last.entry as usize + 1;
                            let _extra_after = extra_after_for(&steps, flat_exec && *after_changes);
                            return self.wrap(
                                s,
                                turns::group(s, p, &t.session, &self.key, &steps, live, fade).pt(*pt),
                            );
                        }
                    }
                    TurnRowKind::Events { group } => {
                        if let Some(last) = group.last()
                            && let Some(steps) = steps_from_locs(group, &t.messages[*start..*start + last.entry as usize + 1], script_diffs)
                        {
                            return self.wrap(s, turns::events_row(s, p, &t.session, &self.key, &steps).pt(*pt));
                        }
                    }
                    TurnRowKind::Subagent { loc: at } => {
                        if let Some(step) = at.step(&t.messages[*start..end], script_diffs) {
                            return self.wrap(s, turns::subagent_row(s, p, &t.session, &step, block).pt(*pt));
                        }
                    }
                    TurnRowKind::Question { loc: at } => {
                        if let Some(Step::Tool { id, status, payload, .. }) = at.step(&t.messages[*start..end], script_diffs) {
                            return self.wrap_question(s, id, status, payload, crate::question_row::view(s, p, &t.session, id, status, payload).pt(*pt));
                        }
                    }
                    TurnRowKind::Steer { loc: at } => {
                        if let Some(Step::Tool { id, name, payload, .. }) = at.step(&t.messages[*start..end], script_diffs) {
                            // A command approval card stands where a steer stands (React `groupAgentActivity`).
                            if name == turns::NOTE_TOOL {
                                return self.wrap(s, crate::notes::view::<S>(payload).pt(*pt));
                            }
                            if name == turns::RECEIPT_TOOL {
                                return self.wrap(s, crate::receipts::row_view::<S>(s, id, payload).pt(*pt));
                            }
                            if name == turns::APPROVAL_TOOL {
                                return self.wrap(s, crate::approval::view(s, &t.session, payload).pt(*pt));
                            }
                            if name == turns::SECRET_TOOL {
                                let input = payload.input();
                                if crate::mn::secret_card::shadowed(s, t, id, &input) {
                                    return self.wrap(s, rune::col());
                                }
                                if let Some(card) = crate::mn::secret_card::view(s, p, &format!("{}{id}", turns::SECRET_KEY), id, &t.session, &input) {
                                    return self.wrap(s, card.pt(*pt));
                                }
                            }
                            if name == turns::WORKER_TOOL {
                                let input = payload.input();
                                if let Some(bubble) = crate::mn::worker::view(s, &format!("{}{id}", turns::WORKER_KEY), &input) {
                                    return self.wrap(s, bubble.pt(*pt));
                                }
                            }
                            return self.wrap(s, turns::steer_row(s, p, &t.session, &format!("st-{id}"), payload).pt(*pt));
                        }
                    }
                    TurnRowKind::Thought { thinking, group } => {
                        if let Some(last) = group.last()
                            && let Some(steps) = steps_from_locs(group, &t.messages[*start..*start + last.entry as usize + 1], script_diffs)
                        {
                            return self.wrap(s, turns::thought_row(s, p, &steps, live, *thinking, fade, *pt));
                        }
                    }
                    TurnRowKind::Calls { kind: ckind, after_changes, script_loc, group } => {
                        if let Some(last) = group.last() {
                            let hi_entry = script_loc.map_or(last.entry, |sl| sl.entry.max(last.entry));
                            let slice = &t.messages[*start..*start + hi_entry as usize + 1];
                            if let Some(steps) = steps_from_locs(group, slice, script_diffs) {
                                let after = flat_exec && *after_changes;
                                let script_step = script_loc.filter(|_| flat_exec).and_then(|sl| sl.step(slice, script_diffs));
                                let out_after = match &script_step {
                                    Some(st) => turns::output_after_from_script(st, &steps),
                                    None => HashMap::new(),
                                };
                                return self.wrap_calls(s, &t.session, *ckind, &steps, live, after, turns::calls_row(s, p, &t.session, *ckind, &steps, live, after, &out_after, *pt));
                            }
                        }
                    }
                    TurnRowKind::Fallback { .. } => {}
                }
                let visible = &t.messages[..t.visible_len(s.session_revert(&t.session))];
                let blocks = turns::fold_with_flags((&t.session, *start), &entries_in(visible, &t.messages[*start..end], &detail), live, &detail, script_diffs, flatten_cm);
                return match blocks.get(block) {
                    Some(Block::Text { body, live, msg, part, .. }) => {
                        let mi = start + msg;
                        self.text_row(s, p, t, mi, *part, &body.as_cow(), fade, *live, *pt, footer_text(t, mi, *part), None)
                    }
                    _ => self.wrap_block(s, &t.session, &blocks, block, live, flat_exec, turns::block_row(s, p, &t.session, &blocks, block, *start..end, live, fade, *pt, flat_exec)),
                };
            }
        };
        self.wrap(s, el)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The app sends only the last prompt again, so an older one is no answer.
    #[test]
    fn only_a_stored_prompt_with_words_can_go_again() {
        let prompt = |id: &str, last: &str| {
            let messages = model::parse_messages(&serde_json::json!({"data": [
                {"id": "m0", "type": "user", "time": {"created": 1}, "text": "go"},
                {"id": "m1", "type": "assistant", "time": {"created": 2, "completed": 3}, "content": [{"type": "text", "text": "ok"}]},
                {"id": id, "type": "user", "time": {"created": 4}, "text": last},
                {"id": "m3", "type": "assistant", "time": {"created": 5, "completed": 6}, "content": [{"type": "text", "text": "ok"}]},
            ]}));
            last_prompt_of(&Transcript::new("s".into(), messages), 3).map(|(id, _)| id)
        };
        assert_eq!(prompt("m2_u", ""), None);
        assert_eq!(prompt("m2", "/todo"), None);
        assert_eq!(prompt("m2_u", "again").as_deref(), Some("m2_u"));
    }
}
