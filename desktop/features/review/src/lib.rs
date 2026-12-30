//! The Review panel of the right board (React `components/DiffReviewPane.tsx`).
//!
//! The app draws this view in the board card of tab [`TAB`]. While the card is open, the app
//! fetches each [`WANTS`] path when the card opens and again every [`POLL_MS`].
//!
//! Each pending review is a card: the id badge and the time, the objective, the job id, a
//! sticky apply error, then each file with its hunks and the Accept / Reject buttons, then
//! Apply Selected and Dismiss. Each hunk is accepted until the user rejects it. The decisions
//! live in `shell.local` under [`DECISIONS`], keyed `"<review id>::<decision id>"` as
//! `lib/reviewDecisions.ts` keys them.

use marionette_ui::tokens::{self, colors};
use marionette_ui::{Action, ShellHost};
use rune::{Anim, Color, Curve, Easing, El, Icon, ScrollSpec, TextStyle, Tx, col, el, icon, row, text};
use serde_json::{Map, Value, json};
use std::collections::HashMap;

use rune::time::LocalTime;

mod pre;

/// The board tab id of this panel (`marionette_ui::board::TABS`).
pub const TAB: &str = "review";

/// React `api.getReviews()`: `GET /api/reviews` (`harness/http_routes.py`), a list of
/// `PendingReview`.
const REVIEWS: &str = "/api/reviews";
const APPLY: &str = "/api/reviews/apply";
const DISMISS: &str = "/api/reviews/dismiss";

/// The `GET` paths that this panel reads.
pub const WANTS: &[&str] = &[REVIEWS];

/// React `RightPane` polls the reviews every 4 s while a session runs a turn, every 15 s
/// (`IDLE_POLL_MS` in `lib/appActivity.ts`) when none does, and at once when a turn starts.
pub const POLL_MS: u64 = 4000;
/// The poll while no session runs a turn.
pub const IDLE_POLL_MS: u64 = 15_000;

/// The hunk decisions: an object `"<review id>::<decision id>"` to `"accept"` or `"reject"`.
const DECISIONS: &str = "review.decisions";
/// The last Apply or Dismiss click: `{"kind": "apply" | "dismiss", "id": <review id>}`.
const SENT: &str = "review.sent";
/// The `seq` of the last Apply whose success effects ran.
const EFFECTS: &str = "review.effects";
/// `RightPane` `setReviewsLoadError` text of a failed `GET /api/reviews`.
const LOAD_ERROR: &str = "Couldn't load pending reviews.";

// Sizes. Tailwind spacing is rem (it follows the window through `tokens::rem`). The
// `text-ui-*` sizes, `max-w-[180px]` and `max-h-[200px]` are px.

/// `text-xs`: 0.75 rem on a 1 rem line.
fn text_xs(weight: f32) -> TextStyle {
    tokens::ui(tokens::rem(0.75), weight).lh(tokens::rem(1.0)).tracking(tracking())
}
/// The body letter spacing, 0.0040625 rem, that every text inherits.
fn tracking() -> f32 {
    tokens::rem(0.0040625)
}
/// `text-ui-<n>` in the sans family: `n` px on a 1.5 line.
fn ui(size: f32, weight: f32) -> TextStyle {
    tokens::ui(size, weight).lh(size * 1.5).tracking(tracking())
}
/// `text-ui-<n> font-mono`, with the body letter spacing.
fn mono(size: f32, weight: f32) -> TextStyle {
    mono_spaced(size, weight, tracking()).lh(size * 1.5)
}
/// Rune draws `tokens::MONO` about 0.15 px wider for each character than Chrome draws
/// `ui-monospace` at 9 to 11 px (measured on the base comparison: a 58-character hunk header is
/// 314.5 px in React and 319.5 px here without letter spacing). This fix takes the width off.
/// Remove it when the shared mono family in `marionette-ui` matches Chrome.
const MONO_WIDTH_FIX: f32 = -0.15;
/// A mono style with the letter spacing `css` that React gives it.
fn mono_spaced(size: f32, weight: f32, css: f32) -> TextStyle {
    tokens::mono(size, weight).tracking(css + MONO_WIDTH_FIX)
}
/// `rounded`: 0.25 rem.
fn radius() -> f32 {
    tokens::rem(0.25)
}
/// `<pre className="max-h-[200px]">`.
const PRE_MAX_H: f32 = 200.0;
/// `max-w-[180px]` of the file path.
const PATH_MAX_W: f32 = 180.0;
/// `border-l-2` of an added or a removed line.
const LINE_BAR: f32 = 2.0;
/// Icon sizes: `<AlertCircle size={12}>`, `<Check size={10}>`, `<Eye size={24}>`.
const NOTE_ICON: f32 = 12.0;
const HUNK_ICON: f32 = 10.0;
const EMPTY_ICON: f32 = 24.0;
/// `<RefreshCw size={11} className="animate-spin" />`.
const SPIN_ICON: f32 = 11.0;

// Lucide icons, the SVG body copied from `lucide-react`. Stroke width 2 on a 24 view box.

static CHECK: Icon = Icon {
    name: "lucide-check",
    view: 24.0,
    body: r#"<path d="M20 6 9 17l-5-5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
static X: Icon = Icon {
    name: "lucide-x",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></g>"#,
};
static ALERT: Icon = Icon {
    name: "lucide-circle-alert",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="12" x2="12" y1="8" y2="12"/><line x1="12" x2="12.01" y1="16" y2="16"/></g>"#,
};
static REFRESH: Icon = Icon {
    name: "lucide-refresh-cw",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/></g>"#,
};
static EYE: Icon = Icon {
    name: "lucide-eye",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0"/><circle cx="12" cy="12" r="3"/></g>"#,
};

/// `transition` on the buttons: `duration-fast` with the one easing curve.
fn fade() -> Anim {
    let [a, b, c, d] = tokens::EASE;
    Anim::new(Curve::tween(tokens::DURATION_FAST, Easing::cubic(a, b, c, d)))
}

/// The panel body. It fills the card below the card header.
pub fn view<S: ShellHost>(s: &S) -> El {
    panel(s)
}

/// Runs in each poll of the app, also while the card is closed: the success effects of an
/// Apply, once. React runs them in the promise of the post, so a closed card does not stop
/// them. True when the view must draw again.
pub fn sync<S: ShellHost>(s: &mut S, _now: f64, _tx: &mut Tx) -> bool {
    match applied(s.shell()) {
        Some(seq) => apply_effects(s, seq),
        None => false,
    }
}

/// The `seq` of the last Apply when its reply came back with `ok` (React: the apply promise
/// resolved).
fn applied(shell: &marionette_ui::Shell) -> Option<u64> {
    let sent = shell.local(SENT)?;
    if sent.get("kind").and_then(Value::as_str) != Some("apply") || shell.is_posting(APPLY) {
        return None;
    }
    let ok = matches!(shell.posted(APPLY), Some(Ok(v)) if v.get("ok").and_then(Value::as_bool) == Some(true));
    ok.then(|| sent.get("seq").and_then(Value::as_u64).unwrap_or(0))
}

/// React `handleApply` after a success: `harness-repo-mutated` and `harness-config-changed`,
/// one time for each Apply. True when it ran.
fn apply_effects<S: ShellHost>(s: &mut S, seq: u64) -> bool {
    if s.shell().local(EFFECTS).and_then(Value::as_u64).is_some_and(|done| done >= seq) {
        return false;
    }
    s.act(Action::Local(EFFECTS.into(), json!(seq)));
    s.act(Action::Mutated(None));
    s.act(Action::Command("config-changed".into()));
    true
}

fn panel<S: ShellHost>(s: &S) -> El {
    let reviews: Vec<Review> = s
        .shell()
        .get(REVIEWS)
        .and_then(Value::as_array)
        .map(|rows| rows.iter().filter_map(Review::from_api).collect())
        .unwrap_or_default();
    // A failed GET keeps the last list in `shell.get`, as React keeps `reviews`.
    let load_failed = s.shell().get_error(REVIEWS).is_some();
    if reviews.is_empty() {
        return if load_failed { load_error::<S>() } else { empty() };
    }
    let decisions = s.shell().local(DECISIONS).and_then(Value::as_object).cloned().unwrap_or_default();
    let busy = Busy::of(s.shell());
    let p = tokens::rem(0.75);
    col()
        .key("review-panel")
        .w_full()
        .h_full()
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .child(
            col()
                .key("review-list")
                .w_full()
                .padding(p)
                .gap(tokens::rem(1.0))
                .children(load_failed.then(load_notice::<S>))
                .children(message(s).map(|(text, ok)| note("review-msg", &text, if ok { colors().accent } else { colors().risk }, 0.2, 1.5)))
                .children(reviews.iter().map(|r| card::<S>(r, &decisions, &busy))),
        )
}

/// `No pending edits to review`: the empty queue.
fn empty() -> El {
    col()
        .key("review-panel")
        .w_full()
        .h_full()
        .center()
        .padding(tokens::rem(1.5))
        .child(icon(&EYE, EMPTY_ICON).key("empty-icon").color(colors().faint).mb(tokens::rem(0.5)))
        .child(text("No pending edits to review").key("empty-title").font(text_xs(500.0)).color(colors().muted))
        .child(
            text("Enable \"Review edits before applying\" in Settings.")
                .key("empty-hint")
                .font(ui(10.0, 400.0))
                .color(colors().faint)
                .mt(tokens::rem(0.25)),
        )
}

/// The empty pane of a failed load: `AlertCircle`, the error and a Retry button.
fn load_error<S: ShellHost>() -> El {
    let retry = el()
        .key("retry")
        .role("button")
        .cursor(rune::Cursor::Pointer)
        .mt(tokens::rem(0.75))
        .px(tokens::rem(0.5) + 1.0)
        .py(tokens::rem(0.25) + 1.0)
        .radius(radius())
        .border(1.0, colors().edge)
        .hover_fill(colors().panel2.alpha(0.4))
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .child(text("Retry").key("label").font(ui(10.0, 400.0)).color(colors().muted).group_color(colors().txt))
        .on_press(|s: &mut S| s.act(Action::Refresh(REVIEWS.into())));
    col()
        .key("review-panel")
        .w_full()
        .h_full()
        .center()
        .padding(tokens::rem(1.5))
        .child(icon(&ALERT, EMPTY_ICON).key("error-icon").color(colors().risk).mb(tokens::rem(0.5)))
        .child(text(LOAD_ERROR).key("error-title").font(text_xs(500.0)).color(colors().risk))
        .child(retry)
}

/// The load error above a list that loaded before: the notice with an underlined Retry
/// (`underline underline-offset-2 hover:text-txt`).
fn load_notice<S: ShellHost>() -> El {
    let c = colors().risk;
    let retry = el()
        .key("retry")
        .role("button")
        .cursor(rune::Cursor::Pointer)
        .shrink_by(0.0)
        .hover_group_pointer()
        .child(text("Retry").key("label").font(ui(10.0, 400.0)).color(c).group_color(colors().txt))
        .child(el().key("underline").pin(Some(0.0), None, Some(0.0), Some(1.0)).h(1.0).fill(c))
        .on_press(|s: &mut S| s.act(Action::Refresh(REVIEWS.into())));
    note("reviews-load-error", LOAD_ERROR, c, 0.2, 1.5).child(retry)
}

/// The result line of the last Apply or Dismiss (React `msg`), with true for a success. It
/// comes from the reply of the POST, which the host keeps until the next post to that path.
fn message<S: ShellHost>(s: &S) -> Option<(String, bool)> {
    let apply = match s.shell().local(SENT)?.get("kind")?.as_str()? {
        "apply" => true,
        "dismiss" => false,
        _ => return None,
    };
    let res = s.shell().posted(if apply { APPLY } else { DISMISS })?;
    let ok = |v: &Value| v.get("ok").and_then(Value::as_bool) == Some(true);
    Some(match (apply, res) {
        (true, Ok(v)) => {
            let text = v.get("message").and_then(Value::as_str).filter(|m| !m.is_empty());
            if ok(v) {
                (text.unwrap_or("Applied successfully").to_owned(), true)
            } else {
                (format!("Apply failed: {}", text.unwrap_or("Failed to apply")), false)
            }
        }
        (true, Err(e)) => (format!("Apply failed: {}", error_message(e).unwrap_or("Error applying review")), false),
        (false, Ok(v)) if ok(v) => ("Review dismissed".to_owned(), true),
        (false, Ok(_)) => ("Failed to dismiss review".to_owned(), false),
        (false, Err(e)) => (error_message(e).unwrap_or("Error dismissing review").to_owned(), false),
    })
}

/// The `err.message` that React shows for a failed request: the backend `error` field, which
/// the client puts after `HTTP <status>: `. A transport error has no such part: its whole text.
fn error_message(e: &str) -> Option<&str> {
    let msg = match e.find("HTTP ") {
        Some(i) => e[i..].split_once(": ").map_or(e, |(_, m)| m),
        None => e,
    };
    Some(msg.trim()).filter(|m| !m.is_empty())
}

/// A notice box: `p-2 rounded text-ui-11 flex items-start gap-1.5`, a tint at 10 percent and a
/// border at `border` alpha of `c`. The text line is `leading` times 11 px: 1.5 is the line it
/// inherits, 1.375 is `leading-snug`.
fn note(key: &str, body: &str, c: Color, border: f32, leading: f32) -> El {
    row()
        .key(key)
        .w_full()
        .items_start()
        .gap(tokens::rem(0.375))
        .padding(tokens::rem(0.5) + 1.0)
        .radius(radius())
        .fill(c.alpha(0.1))
        .border(1.0, c.alpha(border))
        .child(icon(&ALERT, NOTE_ICON).key("icon").color(c).mt(tokens::rem(0.125)))
        .child(text(body).key("text").font(ui(11.0, 400.0).lh(11.0 * leading)).color(c).wrap().grow(1.0).shrink().min_w(0.0))
}

/// One pending review card.
fn card<S: ShellHost>(r: &Review, decisions: &Map<String, Value>, busy: &Busy) -> El {
    let accepted = |id: &str| decisions.get(&decision_key(&r.id, id)).and_then(Value::as_str) != Some("reject");
    let total = r.files.iter().map(|f| f.hunks.len()).sum::<usize>();
    let taken = r.files.iter().flat_map(|f| &f.hunks).filter(|h| accepted(&h.decision)).count();
    let gap = tokens::rem(0.75);
    col()
        .key(format!("rev-{}", r.id))
        .w_full()
        .padding(tokens::rem(0.75) + 1.0)
        .gap(gap)
        .radius(radius())
        .fill(colors().panel2.alpha(0.4))
        .border(1.0, colors().edge)
        .child(card_head(r))
        .children(r.error.as_deref().map(|e| {
            note("pending-review-error", &format!("Last apply failed \u{2014} review kept for retry: {e}"), colors().risk, 0.25, 1.375)
        }))
        .child(
            col()
                .key("files")
                .w_full()
                .gap(tokens::rem(1.0))
                .children(r.files.iter().enumerate().map(|(i, f)| file::<S>(r, i, f, &accepted, busy))),
        )
        .child(footer::<S>(r, taken, total, busy))
}

/// The head of a card: the id badge and the time, the objective and the job id.
fn card_head(r: &Review) -> El {
    let badge = text(r.id.to_uppercase())
        .key("id")
        .font(mono_spaced(10.0, 700.0, 0.5).lh(15.0))
        .color(colors().accent)
        .fill(colors().accent.alpha(0.1))
        .radius(radius())
        .px(tokens::rem(0.375))
        .py(tokens::rem(0.125));
    let job: String = r.job_id.chars().take(12).collect();
    col()
        .key("head")
        .w_full()
        .gap(tokens::rem(0.25))
        .pb(tokens::rem(0.5))
        .border_sides([0.0, 0.0, 1.0, 0.0], colors().edge.alpha(0.6))
        .border_layout()
        .child(
            row()
                .key("top")
                .w_full()
                .center_y()
                .justify_between()
                .child(badge)
                .child(text(clock(r.created_at)).key("time").font(mono(9.0, 400.0)).color(colors().faint)),
        )
        .child(text(r.objective.clone()).key("objective").font(text_xs(600.0)).color(colors().txt).wrap().w_full())
        .child(text(format!("Job ID: {job}...")).key("job").font(mono(10.0, 400.0).lh(12.5)).color(colors().muted))
}

/// One file: its path with Accept All / Reject All, then its hunks.
fn file<S: ShellHost>(r: &Review, index: usize, f: &File, accepted: &dyn Fn(&str) -> bool, busy: &Busy) -> El {
    // React collapses every hunk of a review while it applies (`hunkStates`): a rejected hunk
    // fades out at once, an accepted one after its sweep. They come back when the request ends.
    let hidden = busy.applying.as_deref() == Some(r.id.as_str());
    let ids: Vec<String> = f.hunks.iter().map(|h| h.decision.clone()).collect();
    let head = row()
        .key("file-head")
        .w_full()
        .center_y()
        .justify_between()
        .pb(tokens::rem(0.25))
        .border_sides([0.0, 0.0, 1.0, 0.0], colors().edge.alpha(0.3))
        .border_layout()
        .child(
            text(f.path.clone())
                .key("path")
                .font(mono(11.0, 400.0))
                .color(colors().muted)
                .nowrap()
                .truncate()
                .max_w(PATH_MAX_W)
                .shrink()
                .help(f.path.clone()),
        )
        .child(if ids.is_empty() {
            // A rename or a binary change: the server has no decision for it.
            text("Applies with the other changes").key("file-note").font(ui(9.0, 500.0)).color(colors().faint)
        } else {
            row()
                .key("file-actions")
                .gap(tokens::rem(0.375))
                .child(file_button::<S>("accept-all", "Accept All", &r.id, &ids, true))
                .child(file_button::<S>("reject-all", "Reject All", &r.id, &ids, false))
        });
    col()
        .key(format!("file-{index}"))
        .w_full()
        .gap(tokens::rem(0.5))
        .child(head)
        .child(
            col()
                .key("hunks")
                .w_full()
                .gap(tokens::rem(0.5))
                .children(f.hunks.iter().filter(|_| !hidden).map(|h| hunk::<S>(&r.id, h, accepted(&h.decision), busy.loading.is_some()))),
        )
}

/// Accept All (accent) or Reject All (faint, risk on hover) for every hunk of one file.
fn file_button<S: ShellHost>(key: &'static str, label: &'static str, review: &str, ids: &[String], accept: bool) -> El {
    let tint = if accept { colors().accent } else { colors().risk };
    let review = review.to_owned();
    let ids = ids.to_vec();
    let mut label = text(label).key("label").font(ui(9.0, 500.0)).color(if accept { colors().accent } else { colors().faint });
    if !accept {
        label = label.group_color(colors().risk);
    }
    el().key(key)
        .role("button")
        .cursor(rune::Cursor::Pointer)
        .px(tokens::rem(0.375) + 1.0)
        .py(tokens::rem(0.125) + 1.0)
        .radius(radius())
        .fill(colors().panel)
        .border(1.0, colors().edge)
        .hover_fill(tint.alpha(0.1))
        .hover_border(tint.alpha(0.3))
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .child(label)
        .on_press(move |s: &mut S| {
            let value = if accept { "accept" } else { "reject" };
            let mut map = s.shell().local(DECISIONS).and_then(Value::as_object).cloned().unwrap_or_default();
            for id in &ids {
                map.insert(decision_key(&review, id), json!(value));
            }
            s.act(Action::Local(DECISIONS.into(), Value::Object(map)));
        })
}

/// One hunk: the header with its accept and reject buttons, and the diff lines.
fn hunk<S: ShellHost>(review: &str, h: &Hunk, accepted: bool, locked: bool) -> El {
    let pad = tokens::rem(0.5);
    let head = row()
        .key("hunk-head")
        .w_full()
        .center_y()
        .justify_between()
        .px(pad)
        .py(tokens::rem(0.25))
        .fill(colors().panel)
        .border_sides([0.0, 0.0, 1.0, 0.0], colors().edge.alpha(0.5))
        .border_layout()
        .child(text(h.header.trim().to_owned()).key("header").font(mono(9.0, 400.0)).color(colors().faint).wrap().shrink().min_w(0.0))
        .child(
            row()
                .key("hunk-actions")
                .gap(tokens::rem(0.25))
                .child(hunk_button::<S>("accept", "Accept Hunk", &CHECK, review, &h.decision, true, accepted, locked))
                .child(hunk_button::<S>("reject", "Reject Hunk", &X, review, &h.decision, false, !accepted, locked)),
        );
    let spacers = widest(&h.lines).enumerate().map(|(i, l)| spacer(i, l)).collect();
    let lines: Vec<Box<dyn Fn(&rune::Live<f32>) -> El>> =
        h.lines.iter().enumerate().map(|(i, l)| -> Box<dyn Fn(&rune::Live<f32>) -> El> { let l = l.clone(); Box::new(move |w| line(i, &l, w)) }).collect();
    let body = pre::diff_box::<S>(&format!("pre-{review}-{}", h.decision), pad, PRE_MAX_H, Color::BLACK.alpha(0.3), spacers, lines);
    col()
        .key(format!("hunk-{}", h.decision))
        .w_full()
        .radius(radius())
        .clip_rounded(radius())
        .border(1.0, if accepted { colors().edge } else { colors().edge.alpha(0.4) })
        .opacity(if accepted { 1.0 } else { 0.7 })
        .padding(1.0)
        .child(head)
        .child(body)
}

fn line_style() -> TextStyle {
    mono_spaced(10.0, 400.0, tracking()).lh(16.25)
}

/// One diff line at width `w`: green with a bar for `+`, red with a bar for `-`, muted for
/// context (`px-1`, `border-l-2`).
fn line(i: usize, l: &str, w: &rune::Live<f32>) -> El {
    let pad = tokens::rem(0.25);
    let (c, bar) = if l.starts_with('+') {
        (colors().good, true)
    } else if l.starts_with('-') {
        (colors().risk, true)
    } else {
        (colors().muted, false)
    };
    let mut e = pre::line_block(w).key(format!("line-{i}")).pr(pad).child(pre::line_text(l).font(line_style()).color(c));
    e = if bar {
        e.pl(pad + LINE_BAR).fill(c.alpha(0.1)).border_sides([0.0, 0.0, 0.0, LINE_BAR], c.alpha(0.4))
    } else {
        e.pl(pad)
    };
    e
}

/// The lines that can be the widest. Plain characters all have one width. A tab or a wide
/// character does not, so layout measures each line that has one.
fn widest(lines: &[String]) -> impl Iterator<Item = &str> {
    let (plain, other): (Vec<&str>, Vec<&str>) = lines.iter().map(|l| pre::without_end(l)).partition(|l| l.bytes().all(|b| matches!(b, b' '..=b'~')));
    plain.into_iter().max_by_key(|l| l.len()).into_iter().chain(other)
}

/// A hidden copy of a line that can be the widest: it gives the box its scroll width (the line
/// text, its left padding and its bar).
fn spacer(i: usize, l: &str) -> El {
    let pad = tokens::rem(0.25);
    el().key(format!("spacer-{i}")).pl(pad + LINE_BAR).child(pre::line_text(l).font(line_style()))
}

/// The accept (check) or reject (x) button of a hunk. The chosen one is lit: accent at 20
/// percent for accept, risk at 20 percent for reject. The other is faint with a `panel2` hover.
/// While a request runs (`locked`) the buttons are disabled, as React does.
#[allow(clippy::too_many_arguments)]
fn hunk_button<S: ShellHost>(key: &'static str, label: &'static str, glyph: &'static Icon, review: &str, decision: &str, accept: bool, lit: bool, locked: bool) -> El {
    let tint = if accept { colors().accent } else { colors().risk };
    let side = HUNK_ICON + 2.0 * tokens::rem(0.25);
    let k = decision_key(review, decision);
    let mut b = el()
        .key(key)
        .role("button")
        .label(label)
        .cursor(rune::Cursor::Pointer)
        .size(side, side)
        .center()
        .radius(radius())
        .hover_motion(fade(), fade())
        .child(icon(glyph, HUNK_ICON).key("icon").color(if lit { tint } else { colors().faint }));
    b = if lit { b.fill(tint.alpha(0.2)) } else if locked { b } else { b.hover_fill(colors().panel2) };
    if locked {
        return b.disabled(true);
    }
    b.on_press(move |s: &mut S| {
        let mut map = s.shell().local(DECISIONS).and_then(Value::as_object).cloned().unwrap_or_default();
        map.insert(k.clone(), json!(if accept { "accept" } else { "reject" }));
        s.act(Action::Local(DECISIONS.into(), Value::Object(map)));
    })
}

/// Apply Selected (n/m) and Dismiss. While a request runs both are disabled at half opacity,
/// and the card of that request says `Applying n hunks...` beside a turning `RefreshCw`.
fn footer<S: ShellHost>(r: &Review, taken: usize, total: usize, busy: &Busy) -> El {
    let h = tokens::rem(1.0) + 2.0 * tokens::rem(0.375) + 2.0;
    let locked = busy.loading.is_some();
    let mine = busy.loading.as_deref() == Some(r.id.as_str());
    let apply_id = r.id.clone();
    let payload = r.apply_payload();
    let dismiss_id = r.id.clone();
    let label = if mine {
        row()
            .key("label")
            .center_y()
            .gap(tokens::rem(0.375))
            .child(icon(&REFRESH, SPIN_ICON).key("spin").color(colors().panel).looping(rune::LoopSpec::rotation(1.0)))
            .child(text(format!("Applying {taken} hunk{}...", if taken == 1 { "" } else { "s" })).font(text_xs(600.0)).color(colors().panel))
    } else {
        text(format!("Apply Selected ({taken}/{total})")).key("label").font(text_xs(600.0)).color(colors().panel)
    };
    let mut apply = el()
        .key("apply")
        .role("button")
        .grow(1.0)
        .h(h)
        .center()
        .px(tokens::rem(0.75))
        .radius(radius())
        .fill(colors().accent)
        .child(label);
    let mut dismiss = el()
        .key("dismiss")
        .role("button")
        .h(h)
        .center()
        .px(tokens::rem(0.75) + 1.0)
        .radius(radius())
        .fill(colors().panel)
        .border(1.0, colors().edge)
        .child(text("Dismiss").key("label").font(text_xs(400.0)).color(colors().muted).group_color(colors().risk));
    if locked {
        apply = apply.opacity(0.5).disabled(true);
        dismiss = dismiss.opacity(0.5).disabled(true);
    } else {
        apply = apply
            .cursor(rune::Cursor::Pointer)
            .hover_fill(colors().accent.alpha(0.9))
            .hover_motion(fade(), fade())
            .on_press(move |s: &mut S| {
                let decisions = s.shell().local(DECISIONS).and_then(Value::as_object).cloned().unwrap_or_default();
                let body = json!({"id": apply_id, "decisions": payload(&decisions), "scope": "review"});
                send(s, "apply", &apply_id, APPLY, body);
            });
        dismiss = dismiss
            .cursor(rune::Cursor::Pointer)
            .hover_fill(colors().risk.alpha(0.1))
            .hover_border(colors().risk.alpha(0.3))
            .hover_group_pointer()
            .hover_motion(fade(), fade())
            .on_press(move |s: &mut S| send(s, "dismiss", &dismiss_id, DISMISS, json!({"id": dismiss_id})));
    }
    row()
        .key("footer")
        .w_full()
        .gap(tokens::rem(0.5))
        .pt(tokens::rem(0.5))
        .border_sides([1.0, 0.0, 0.0, 0.0], colors().edge.alpha(0.6))
        .border_layout()
        .child(apply)
        .child(dismiss)
}

/// Posts an Apply or a Dismiss for review `id`, unless a request still runs. React clears the
/// last message when a request starts: this drops the reply of the other path, and the post
/// drops the reply of its own path.
///
/// After a post that works the host fetches the `WANTS` again, as React does.
///
/// The busy look ("Applying n hunks..." with the turning `RefreshCw`, folded hunks, buttons
/// at half opacity) has no parity state: neither fixture path can hold a reply back.
/// `tests::busy_follows_the_post` checks it. Tool seam: a fixture reply delay.
fn send<S: ShellHost>(s: &mut S, kind: &str, id: &str, path: &str, body: Value) {
    if Busy::of(s.shell()).loading.is_some() {
        return;
    }
    s.act(Action::ForgetPost(if path == APPLY { DISMISS } else { APPLY }.into()));
    // Each post gets the next `seq`, so the success effects of an Apply run once.
    let seq = s.shell().local(SENT).and_then(|v| v.get("seq")).and_then(Value::as_u64).unwrap_or(0) + 1;
    s.act(Action::Local(SENT.into(), json!({"kind": kind, "id": id, "seq": seq})));
    s.act(Action::Post { path: path.into(), body });
}

/// The request that still runs, if any (React `loading`).
struct Busy {
    /// The review of the request (Apply or Dismiss).
    loading: Option<String>,
    /// The review whose hunks are collapsed: an Apply that runs, or an Apply that succeeded.
    /// React collapses each hunk at the start of an Apply. After a success the next fetch
    /// drops the review, so the hunks stay collapsed while the old list is still shown.
    applying: Option<String>,
}

impl Busy {
    /// A request runs while the host posts it, as React `loading` lasts until `finally`.
    fn of(shell: &marionette_ui::Shell) -> Self {
        let sent = shell.local(SENT);
        let kind = sent.and_then(|v| v.get("kind")).and_then(Value::as_str);
        let path = match kind {
            Some("apply") => APPLY,
            Some("dismiss") => DISMISS,
            _ => return Self { loading: None, applying: None },
        };
        let id = sent.and_then(|v| v.get("id")).and_then(Value::as_str).map(str::to_owned);
        let posting = shell.is_posting(path);
        let applied = matches!(shell.posted(path), Some(Ok(v)) if v.get("ok").and_then(Value::as_bool) == Some(true));
        let apply = kind == Some("apply");
        Self { applying: id.clone().filter(|_| apply && (posting || applied)), loading: id.filter(|_| posting) }
    }
}

/// `"<review id>::<decision id>"` (`reviewHunkDecisionKey`).
fn decision_key(review: &str, decision: &str) -> String {
    format!("{review}::{decision}")
}

/// `created_at` as `toLocaleTimeString()` gives it in the en-US locale: `8:20:05 AM` in the time
/// zone of the system.
fn clock(secs: i64) -> String {
    twelve_hour(LocalTime::at(secs.saturating_mul(1000)))
}

fn twelve_hour(t: LocalTime) -> String {
    let h12 = if t.hour % 12 == 0 { 12 } else { t.hour % 12 };
    format!("{h12}:{:02}:{:02} {}", t.minute, t.second, if t.hour < 12 { "AM" } else { "PM" })
}

/// One `PendingReview`.
struct Review {
    id: String,
    job_id: String,
    objective: String,
    created_at: i64,
    error: Option<String>,
    files: Vec<File>,
}

struct File {
    path: String,
    hunks: Vec<Hunk>,
}

struct Hunk {
    /// The stable decision identity (`resolveHunkDecisionId`).
    decision: String,
    header: String,
    lines: Vec<String>,
}

impl Review {
    fn from_api(v: &Value) -> Option<Self> {
        let s = |v: &Value, k: &str| v.get(k).and_then(Value::as_str).unwrap_or_default().to_owned();
        // `resolveHunkDecisionId`: the server `decision_id`, else the content fingerprint and
        // its ordinal among hunks with the same fingerprint in this review.
        let mut seen: HashMap<String, usize> = HashMap::new();
        let files = v
            .get("files")
            .and_then(Value::as_array)
            .map(|fs| {
                fs.iter()
                    .map(|f| {
                        let path = s(f, "path");
                        let hunks = f
                            .get("hunks")
                            .and_then(Value::as_array)
                            .map(|hs| {
                                hs.iter()
                                    .map(|h| {
                                        let header = s(h, "header");
                                        let lines: Vec<String> = h
                                            .get("lines")
                                            .and_then(Value::as_array)
                                            .map(|ls| ls.iter().map(|l| l.as_str().unwrap_or_default().to_owned()).collect())
                                            .unwrap_or_default();
                                        let given = s(h, "decision_id").trim().to_owned();
                                        let decision = if given.is_empty() {
                                            let fp = fingerprint(&path, &header, &lines);
                                            let n = seen.entry(fp.clone()).or_insert(0);
                                            *n += 1;
                                            format!("{fp}#{}", *n - 1)
                                        } else {
                                            given
                                        };
                                        Hunk { decision, header, lines }
                                    })
                                    .collect()
                            })
                            .unwrap_or_default();
                        File { path, hunks }
                    })
                    .collect()
            })
            .unwrap_or_default();
        Some(Self {
            id: v.get("id")?.as_str()?.to_owned(),
            job_id: s(v, "job_id"),
            objective: s(v, "objective"),
            created_at: v.get("created_at").and_then(Value::as_f64).unwrap_or_default() as i64,
            error: v.get("error").and_then(Value::as_str).filter(|e| !e.is_empty()).map(str::to_owned),
            files,
        })
    }

    /// `seedApplyDecisions`: every hunk of the review, keyed by its decision id, accepted
    /// unless the user rejected it. The harness rejects a missing key, so none is left out.
    fn apply_payload(&self) -> impl Fn(&Map<String, Value>) -> Value + 'static {
        let id = self.id.clone();
        let hunks: Vec<String> = self.files.iter().flat_map(|f| f.hunks.iter().map(|h| h.decision.clone())).collect();
        move |decisions| {
            let mut out = Map::new();
            for d in &hunks {
                let v = decisions.get(&decision_key(&id, d)).and_then(Value::as_str).unwrap_or("accept");
                out.insert(d.clone(), json!(v));
            }
            Value::Object(out)
        }
    }
}

/// `hunkContentFingerprint`: FNV-1a 64 over path, header and lines joined by newlines.
fn fingerprint(path: &str, header: &str, lines: &[String]) -> String {
    let mut parts = vec![path.to_owned(), header.to_owned()];
    parts.extend(lines.iter().map(|l| l.strip_suffix('\n').unwrap_or(l).to_owned()));
    let mut h: u64 = 0xcbf2_9ce4_8422_2325;
    for b in parts.join("\n").bytes() {
        h ^= u64::from(b);
        h = h.wrapping_mul(0x0100_0000_01b3);
    }
    format!("{h:016x}")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_line_end_does_not_count_for_the_widest_line() {
        let lines = ["+abcdefghijk\n", "+abcdefghij\r\n", "+\t\n"].map(str::to_owned);
        assert_eq!(widest(&lines).collect::<Vec<_>>(), ["+abcdefghijk", "+\t"]);
    }

    #[test]
    fn legacy_hunks_get_fingerprint_ordinals() {
        let v = json!({"id": "r", "files": [{"path": "a", "hunks": [
            {"header": "@@", "lines": ["+x"]},
            {"header": "@@", "lines": ["+x"]},
            {"decision_id": "given#0", "header": "@@", "lines": []}
        ]}]});
        let r = Review::from_api(&v).unwrap();
        let ids: Vec<&str> = r.files[0].hunks.iter().map(|h| h.decision.as_str()).collect();
        let fp = fingerprint("a", "@@", &["+x".to_owned()]);
        assert_eq!(ids, [format!("{fp}#0"), format!("{fp}#1"), "given#0".to_owned()]);
    }

    #[test]
    fn apply_payload_seeds_every_hunk() {
        let v = json!({"id": "r", "files": [{"path": "a", "hunks": [
            {"decision_id": "d1", "header": "@@", "lines": []},
            {"decision_id": "d2", "header": "@@", "lines": []}
        ]}]});
        let r = Review::from_api(&v).unwrap();
        let mut m = Map::new();
        m.insert("r::d2".into(), json!("reject"));
        assert_eq!((r.apply_payload())(&m), json!({"d1": "accept", "d2": "reject"}));
    }

    /// React `loading`: set while the post runs, cleared by any reply. The hunks of an Apply
    /// fold while it runs and stay folded after a success.
    #[test]
    fn busy_follows_the_post() {
        let mut shell = marionette_ui::Shell::default();
        shell.local.insert(SENT.into(), json!({"kind": "apply", "id": "rev-1"}));
        shell.posting.insert(APPLY.into());
        let b = Busy::of(&shell);
        assert_eq!((b.loading.as_deref(), b.applying.as_deref()), (Some("rev-1"), Some("rev-1")));
        shell.posting.clear();
        shell.posts.insert(APPLY.into(), Err("/api/reviews/apply: HTTP 400: Invalid review scope".into()));
        let b = Busy::of(&shell);
        assert_eq!((b.loading, b.applying), (None, None));
        shell.posts.insert(APPLY.into(), Ok(json!({"ok": true})));
        let b = Busy::of(&shell);
        assert_eq!((b.loading, b.applying.as_deref()), (None, Some("rev-1")));
        shell.local.insert(SENT.into(), json!({"kind": "dismiss", "id": "rev-1"}));
        shell.posting.insert(DISMISS.into());
        let b = Busy::of(&shell);
        assert_eq!((b.loading.as_deref(), b.applying), (Some("rev-1"), None));
    }

    /// A host that keeps local state and records the other actions.
    #[derive(Default)]
    struct Host {
        shell: marionette_ui::Shell,
        acts: Vec<Action>,
        fields: HashMap<String, rune::TextEdit>,
    }

    impl ShellHost for Host {
        fn shell(&self) -> &marionette_ui::Shell {
            &self.shell
        }
        fn act(&mut self, action: Action) {
            if let Action::Local(k, v) = &action {
                self.shell.local.insert(k.clone(), v.clone());
            }
            self.acts.push(action);
        }
        fn field(&self, key: &str) -> Option<&rune::TextEdit> {
            self.fields.get(key)
        }
        fn field_mut(&mut self, key: &str) -> &mut rune::TextEdit {
            self.fields.entry(key.to_owned()).or_default()
        }
    }

    /// React sends `harness-repo-mutated` and `harness-config-changed` after an Apply that
    /// worked, one time for each Apply, and never after a failed Apply or a Dismiss.
    #[test]
    fn apply_success_signals_once_per_apply() {
        let mut h = Host::default();
        let count = |h: &Host| h.acts.iter().filter(|a| matches!(a, Action::Mutated(None))).count();
        send(&mut h, "apply", "rev-1", APPLY, json!({}));
        assert_eq!(applied(&h.shell), None);
        h.shell.posts.insert(APPLY.into(), Ok(json!({"ok": false, "message": "no"})));
        assert_eq!(applied(&h.shell), None);
        h.shell.posts.insert(APPLY.into(), Ok(json!({"ok": true})));
        let seq = applied(&h.shell).unwrap();
        assert!(sync(&mut h, 0.0, &mut Tx::default()));
        assert!(!sync(&mut h, 0.0, &mut Tx::default()));
        assert_eq!(count(&h), 1);
        assert!(h.acts.iter().any(|a| matches!(a, Action::Command(c) if c == "config-changed")));
        // The next Apply gets a new seq and signals again.
        send(&mut h, "apply", "rev-2", APPLY, json!({}));
        let next = applied(&h.shell).unwrap();
        assert!(next > seq);
        // An Apply in flight runs nothing yet.
        h.shell.posting.insert(APPLY.into());
        assert!(!sync(&mut h, 0.0, &mut Tx::default()));
        h.shell.posting.remove(APPLY);
        assert!(sync(&mut h, 0.0, &mut Tx::default()));
        assert_eq!(count(&h), 2);
        // A Dismiss never signals.
        send(&mut h, "dismiss", "rev-3", DISMISS, json!({}));
        assert_eq!(applied(&h.shell), None);
    }

    #[test]
    fn error_message_takes_the_backend_error() {
        assert_eq!(error_message("/api/reviews/apply: HTTP 400: Invalid review scope"), Some("Invalid review scope"));
        assert_eq!(error_message("POST /api/x: connection refused"), Some("POST /api/x: connection refused"));
        assert_eq!(error_message("/api/x: HTTP 500: "), None);
    }

    #[test]
    fn the_clock_is_twelve_hour_in_the_local_zone() {
        assert_eq!(twelve_hour(LocalTime::at_offset(0, 0)), "12:00:00 AM");
        let at = 13 * 3600 + 20 * 60 + 5;
        assert_eq!(twelve_hour(LocalTime::at_offset(at * 1000, 0)), "1:20:05 PM");
        assert_eq!(twelve_hour(LocalTime::at_offset(at * 1000, -5 * 3600)), "8:20:05 AM");
        // The row uses the zone of the system at that time, with no other program.
        assert_eq!(clock(at), twelve_hour(LocalTime::at(at * 1000)));
    }
}
