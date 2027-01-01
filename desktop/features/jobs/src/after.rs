//! Swarms that ended: a calm list, and what the workers found when a line opens.

use crate::data::{self, Artifact, Detail, Ended, Job, View};
use crate::detail::{self, HELP_DELAY_S, Worker};
use crate::icons::*;
use crate::{code, fade, local, open_dashboard, sans, set};
use marionette_ui::ShellHost;
use marionette_ui::tokens::{colors, rem};
use rune::{Color, El, Tx, col, el, icon, row, text};
use serde_json::{Value, json};

/// The open worker of each job.
const WORKER: &str = "jobs.after_worker";
/// The fold of the swarms that gave no result.
const REST: &str = "jobs.after_rest";
/// The job whose id was copied last.
const COPIED: &str = "jobs.after_copied";
/// The text column starts after the mark.
const INSET: f32 = 14.0;

fn tone(end: Ended) -> Color {
    let c = colors();
    match end {
        Ended::Done => c.good,
        Ended::Partial => c.warn,
        Ended::Stopped => c.faint,
        Ended::Failed => c.risk,
    }
}

fn mark(end: Ended) -> El {
    let dot = el().key("jobs-after-mark").size(6.0, 6.0).radius(3.0);
    if end == Ended::Stopped { dot.border(1.0, tone(end)) } else { dot.fill(tone(end).alpha(0.9)) }
}

/// What one line says about its swarm.
struct Line {
    end: Ended,
    title: String,
    /// The state, when it is not a plain success.
    word: String,
    facts: Vec<String>,
    age: String,
}

fn button(key: String, label: String, open: bool) -> El {
    let c = colors();
    row()
        .key(key)
        .role("button")
        .label(label)
        .expanded(open)
        .focusable(true)
        .focus_ring(2.0, -2.0, c.accent)
        .cursor(rune::Cursor::Pointer)
        .w_full()
        .radius(rem(0.5))
        .hover_fill(c.panel2.alpha(0.35))
        .hover_motion(fade(), fade())
}

fn line(l: &Line, open: bool) -> El {
    let c = colors();
    let style = sans(10.5, 400.0, 15.0);
    let mut facts = row().key("jobs-after-facts").w_full().min_w(0.0);
    let rest = l.facts.join(" · ");
    if !l.word.is_empty() {
        let color = if l.end == Ended::Stopped { c.muted } else { tone(l.end) };
        facts = facts.child(text(l.word.clone()).key("jobs-after-word").font(style).color(color).single_line());
    }
    let rest = match (l.word.is_empty(), rest.is_empty()) {
        (true, true) => "Done".into(),
        (false, false) => format!("\u{a0}· {rest}"),
        _ => rest,
    };
    facts = facts.child(text(rest).key("jobs-after-rest").font(style).color(c.faint).single_line().truncate().min_w(0.0).shrink());
    button("jobs-row-btn".into(), format!("{} · {}", l.title, if l.word.is_empty() { "Done" } else { &l.word }), open)
        .items_start()
        .gap(INSET - 6.0)
        .px(rem(0.5))
        .py(rem(0.4375))
        .child(row().key("jobs-after-mark-box").h(17.0).center_y().child(mark(l.end)))
        .child(
            col()
                .key("jobs-after-words")
                .grow(1.0)
                .min_w(0.0)
                .gap(1.0)
                .child(
                    row()
                        .key("jobs-after-top")
                        .w_full()
                        .gap(rem(0.5))
                        .center_y()
                        .child(text(l.title.clone()).key("jobs-row-title").font(sans(12.0, 550.0, 17.0)).color(c.txt).single_line().truncate().min_w(0.0).grow(1.0))
                        .child(text(l.age.clone()).key("jobs-after-age").font(sans(10.0, 400.0, 15.0)).color(c.faint).single_line()),
                )
                .child(facts),
        )
        .child(row().key("jobs-after-chevron-box").h(17.0).center_y().child(icon(if open { &CHEVRON_DOWN } else { &CHEVRON_RIGHT }, 11.0).key("jobs-after-chevron").color(c.faint.alpha(0.7))))
}

/// The line of one worker: its number or mark, its task, and how it went.
fn small(key: String, label: String, left: El, title: &str, note: String, color: Color, open: bool) -> El {
    let c = colors();
    button(key, label, open)
        .center_y()
        .gap(rem(0.5))
        .px(rem(0.375))
        .py(rem(0.3125))
        .child(row().key("jobs-after-left").w(13.0).center_y().child(left))
        .child(text(title.to_owned()).key("jobs-after-worker-title").font(sans(11.5, if open { 550.0 } else { 400.0 }, 16.0)).color(c.txt).single_line().truncate().min_w(0.0).grow(1.0))
        .child(text(note).key("jobs-after-worker-note").font(sans(10.0, 400.0, 15.0)).color(color).single_line())
}

/// The times of a job in milliseconds: its start and its end.
fn times(job: &Job, header: Option<&data::Header>) -> (Option<f64>, Option<f64>) {
    let at = |t: Option<&String>| t.and_then(|t| data::parse_time(t));
    (
        at(header.and_then(|h| h.created_at.as_ref())).or(job.created_at.map(|t| t * 1000.0)),
        at(header.and_then(|h| h.completed_at.as_ref())).or(job.ended_at.map(|t| t * 1000.0)),
    )
}

fn job_line<S: ShellHost>(s: &S, view: Option<&View>, job: &Job) -> Line {
    let header = view.and_then(|v| crate::header_of(s, v, job));
    let degraded = view.is_some_and(|v| crate::quality(s, v, job) == "degraded");
    let workers = header.as_ref().and_then(|h| h.selected_workers).or(job.workers);
    let (end, word) = data::job_end(&job.status, header.as_ref().and_then(|h| h.completed_workers), workers, degraded);
    let model = view.and_then(|v| data::job_detail(s.shell(), v, job)).and_then(|d| d.current_expert().and_then(data::job_model)).or_else(|| data::header_model(header.as_ref()));
    let (from, to) = times(job, header.as_ref());
    let mut facts = Vec::new();
    facts.extend(workers.filter(|n| *n > 1).map(|n| format!("{n} workers")));
    facts.extend(model);
    facts.extend(data::span(from, to));
    facts.extend(header.as_ref().and_then(|h| h.cost_usd.filter(|usd| *usd > 0.0 && !h.cost_plan)).map(data::dollars));
    Line { end, title: data::first_sentence(&job.goal), word, facts, age: data::age(to.or(from), s.shell().now) }
}

/// One swarm that ended and, when open, what its workers found.
pub fn job<S: ShellHost>(s: &S, view: Option<&View>, job: &Job, open: bool) -> El {
    let l = job_line(s, view, job);
    let key = job.key.clone();
    let mut card = col()
        .key(format!("jobs-row:{}", job.key))
        .w_full()
        .child(line(&l, open).on_press(move |s: &mut S, _tx: &mut Tx| crate::toggle_job(s, &key, false)));
    if open {
        let detail = view.and_then(|v| data::job_detail(s.shell(), v, job));
        card = card.child(body::<S>(s, view, job, detail.as_ref()));
    }
    card
}

/// The workers of one `run_parallel` call that ended.
pub fn wave<S: ShellHost>(s: &S, view: Option<&View>, workers: &[&Job], open: bool, expanded: &[String]) -> El {
    let c = colors();
    let first = workers[0];
    let (end, word) = data::wave_end(workers);
    let times: Vec<_> = workers.iter().map(|w| times(w, None)).collect();
    let from = times.iter().filter_map(|t| t.0).reduce(f64::min);
    let to = times.iter().filter_map(|t| t.1).reduce(f64::max);
    let title = if first.wave_title.is_empty() { data::first_sentence(&first.goal) } else { first.wave_title.clone() };
    let mut facts = vec![format!("{} workers", workers.len())];
    facts.extend(data::span(from, to));
    let l = Line { end, title, word, facts, age: data::age(to.or(from), s.shell().now) };
    let (wave, keys) = (first.wave.clone(), workers.iter().map(|w| w.key.clone()).collect::<Vec<_>>());
    let mut card = col()
        .key(format!("jobs-wave:{}", first.wave))
        .w_full()
        .child(line(&l, open).on_press(move |s: &mut S, _tx: &mut Tx| crate::toggle_wave(s, &wave, &keys, open)));
    if open {
        let mut inside = col().key("jobs-wave-workers").w_full().pl(INSET);
        let names = data::own_words(workers.iter().map(|w| data::first_sentence(&w.goal)).collect());
        for (w, name) in workers.iter().zip(names) {
            let (open, key) = (expanded.contains(&w.key), w.key.clone());
            let l = job_line(s, view, w);
            let note = [l.word.clone(), l.facts.last().cloned().unwrap_or_default()].into_iter().filter(|t| !t.is_empty()).collect::<Vec<_>>().join(" · ");
            let mut row = col().key(format!("jobs-row:{}", w.key)).w_full().child(
                small("jobs-row-btn".into(), format!("{name} · {note}"), mark(l.end), &name, note, if l.end == Ended::Failed { tone(l.end) } else { c.faint }, open)
                    .on_press(move |s: &mut S, _tx: &mut Tx| crate::toggle_job(s, &key, false)),
            );
            if open {
                let detail = view.and_then(|v| data::job_detail(s.shell(), v, w));
                row = row.child(body::<S>(s, view, w, detail.as_ref()));
            }
            inside = inside.child(row);
        }
        card = card.child(inside);
    }
    card
}

/// The one quiet line for the swarms with no result, and these swarms when it is open.
pub fn rest<S: ShellHost>(s: &S, lines: Vec<El>) -> El {
    let c = colors();
    let open = crate::flag(s, REST);
    let label = format!("{} with no result", lines.len());
    let head = button("jobs-after-rest-btn".into(), label.clone(), open)
        .gap(rem(0.375))
        .center_y()
        .px(rem(0.5))
        .py(rem(0.4375))
        .hover_group_pointer()
        .on_press(move |s: &mut S, _tx: &mut Tx| set(s, REST, json!(!open)))
        .child(text(label).key("jobs-after-rest-text").font(sans(10.5, 400.0, 15.0)).color(c.faint).group_color(c.muted).single_line())
        .child(icon(if open { &CHEVRON_DOWN } else { &CHEVRON_RIGHT }, 11.0).key("jobs-after-rest-chevron").color(c.faint.alpha(0.7)));
    let out = col().key("jobs-after-fold").w_full().mt(rem(0.25)).child(head);
    if open { out.children(lines) } else { out }
}

fn key_of(job: &Job, base: &str) -> String {
    format!("{base}:{}", job.key)
}

fn prose(key: impl Into<String>, t: impl Into<String>, color: Color) -> El {
    text(t.into()).key(key.into()).font(sans(11.0, 400.0, 17.0)).color(color).wrap().w_full()
}

fn link<S: ShellHost>(key: &'static str, label: &str, press: impl Fn(&mut S, &mut Tx) + 'static) -> El {
    let c = colors();
    row()
        .key(key)
        .role("button")
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .hover_group_pointer()
        .on_press(press)
        .child(text(label.to_owned()).key("jobs-after-link").font(sans(10.5, 400.0, 15.0)).color(c.faint).group_color(c.txt).single_line())
}

/// The open part: the task, each worker with its findings, then the totals.
fn body<S: ShellHost>(s: &S, view: Option<&View>, job: &Job, detail: Option<&Detail>) -> El {
    let c = colors();
    let mut out = col().key("jobs-after-body").w_full().pl(rem(0.5) + INSET).pr(rem(0.5)).pt(rem(0.125)).pb(rem(0.625)).gap(rem(0.5));
    let more = data::more_of(&job.goal, 220);
    if !more.is_empty() {
        out = out.child(prose("jobs-after-goal", more, c.muted));
    }
    let workers = detail::ended_workers(s, view, job, detail);
    let artifacts: &[Artifact] = detail.and_then(|d| d.current_expert()).map_or(&[], |e| &e.artifacts);
    let of = |w: &Worker| -> Vec<&Artifact> { artifacts.iter().filter(|a| a.task_id.as_deref() == Some(w.id.as_str())).collect() };
    if let [only] = workers.as_slice() {
        if let Some(found) = findings(&of(only)) {
            out = out.child(found);
        }
        let failure = view.filter(|_| job.local).and_then(|v| crate::native::read(s.shell(), v, job).tasks).map(|l| l.failure).unwrap_or_default();
        if !failure.is_empty() {
            out = out.child(prose("jobs-after-reason", data::plain_reason(&failure), c.warn));
        }
        out = out.child(detail::instruction_fold::<S>(s, job, only));
    } else if !workers.is_empty() {
        let at = key_of(job, WORKER);
        let chosen = local(s, &at).and_then(Value::as_str).unwrap_or_default().to_owned();
        let mut list = col().key("jobs-after-workers").w_full();
        for w in &workers {
            let open = chosen == w.id;
            let (end, word) = data::job_end(&w.status, None, None, w.quality == "degraded" || w.quality == "partial");
            let (key, id) = (at.clone(), w.id.clone());
            let (note, color) = if end == Ended::Done { (w.span.clone(), c.faint) } else { (word, if end == Ended::Stopped { c.muted } else { tone(end) }) };
            let left = text(w.number.clone()).key("jobs-after-number").font(code(9.5, 400.0, 15.0)).color(c.faint).single_line();
            let head = small(format!("jobs-after-worker:{}", w.id), format!("Worker {} {}", w.number, w.title), left, &w.title, note, color, open)
                .on_press(move |s: &mut S, _tx: &mut Tx| set(s, &key, if open { Value::Null } else { json!(id) }));
            list = list.child(head);
            if open {
                let found = findings(&of(w)).unwrap_or_else(|| prose("jobs-after-nothing", "This worker left no findings.", c.faint));
                list = list.child(
                    col().key(format!("jobs-after-open:{}", w.id)).w_full().pl(rem(0.375) + 13.0 + rem(0.5)).pr(rem(0.375)).pt(rem(0.125)).pb(rem(0.5)).gap(rem(0.5)).child(found).child(detail::instruction_fold::<S>(s, job, w)),
                );
            }
        }
        out = out.child(list);
    } else if detail.is_none() && !job.local {
        out = out.child(prose("jobs-after-loading", "Loading the workers...", c.faint));
    }
    out.child(foot::<S>(s, view, job, detail))
}

/// What a worker wrote: its own summary, the reason of a failure, then each claim.
fn findings(records: &[&Artifact]) -> Option<El> {
    let c = colors();
    let mut out = col().key("jobs-after-findings").w_full().gap(rem(0.4375));
    let mut any = false;
    let verdict = records.iter().rev().find(|a| a.kind.eq_ignore_ascii_case("verification") && !a.detail.trim().is_empty());
    if let Some(a) = verdict {
        any = true;
        out = out.child(prose("jobs-after-verdict", a.detail.trim(), c.muted));
    }
    if let Some(a) = records.iter().rev().find(|a| !a.failure.trim().is_empty()) {
        any = true;
        out = out.child(prose("jobs-after-failure", data::plain_reason(&a.failure), c.warn));
    }
    for (i, a) in records.iter().enumerate() {
        let (label, color) = match a.kind.to_lowercase().as_str() {
            "finding" => ("Finding", c.good),
            "risk" => ("Risk", c.warn),
            "decision" => ("Decision", c.accent),
            _ => continue,
        };
        if a.headline.trim().is_empty() {
            continue;
        }
        any = true;
        let mut claim = col().key("jobs-after-claim-words").grow(1.0).min_w(0.0).gap(1.0).child(text(label).key("jobs-after-claim-kind").font(sans(9.5, 500.0, 14.0)).color(color.alpha(0.85)).single_line()).child(prose("jobs-after-claim-text", a.headline.trim(), c.txt));
        if !a.detail.trim().is_empty() {
            claim = claim.child(prose("jobs-after-claim-detail", a.detail.trim(), c.faint));
        }
        out = out.child(
            row().key(format!("jobs-after-claim-{i}")).w_full().gap(rem(0.5)).child(el().key("jobs-after-claim-bar").w(2.0).radius(1.0).self_stretch().fill(color.alpha(0.35))).child(claim),
        );
    }
    any.then_some(out)
}

/// The totals, and the two things that one can do with the job.
fn foot<S: ShellHost>(s: &S, view: Option<&View>, job: &Job, detail: Option<&Detail>) -> El {
    let c = colors();
    let header = detail.and_then(|d| d.header().cloned()).or_else(|| view.and_then(|v| crate::header_of(s, v, job)));
    let mut out = row().key("jobs-after-foot").w_full().flex_wrap().gap(rem(0.75)).center_y();
    if let Some(h) = header {
        let mut facts = Vec::new();
        facts.extend(h.tokens.map(|t| format!("{} tokens", data::short(t))));
        facts.extend(h.cost_usd.filter(|usd| h.cost_plan || *usd > 0.0).map(|usd| if h.cost_plan { "on your plan".to_owned() } else { data::dollars(usd) }));
        if !facts.is_empty() {
            out = out.child(text(facts.join(" · ")).key("jobs-after-totals").font(sans(10.5, 400.0, 15.0)).color(c.faint).single_line());
        }
    }
    let id = job.pm_selection().and_then(|sel| sel.pointer("/job_ref/job_id")).and_then(Value::as_str).unwrap_or(&job.id).to_owned();
    let copied = local(s, COPIED).and_then(Value::as_str) == Some(id.as_str());
    let (label, help) = (if copied { "Copied" } else { "Copy job ID" }, id.clone());
    let job = job.clone();
    out.child(
        link::<S>("jobs-after-copy", label, move |_s: &mut S, tx: &mut Tx| {
            let done = id.clone();
            tx.copy_then(id.clone(), move |s: &mut S, res, _tx: &mut Tx| {
                if res.is_ok() {
                    set(s, COPIED, json!(done));
                }
            });
        })
        .help_delay(HELP_DELAY_S)
        .help(help),
    )
    .child(link::<S>("jobs-after-board", "Open dashboard", move |s: &mut S, _tx: &mut Tx| open_dashboard(s, &job)))
}
