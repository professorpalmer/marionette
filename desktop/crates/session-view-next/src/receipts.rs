//! The Marionette receipt rows (React `TranscriptList` items that are not messages, tools or
//! thoughts): a review hold, an auth failure, a turn end note, a restore point, a swarm pill and
//! result, a CodeGraph or vault line, a blocked command, and the verify, gate and full-auto lines.
//!
//! The wire gives each one as a part of tool `RECEIPT_TOOL` whose input is the row or the frame,
//! with `receipt` naming the React item kind. React `groupAgentActivity` puts a review hold, an
//! auth failure, a turn end note and a waiting swarm on a row of their own ([`top_level`],
//! [`row`]). The other kinds go in the tool fold ([`mark`]).

use rune::{Color, Cursor, El, Icon, LoopSpec, TextStyle, Tx, col, el, icon, row, text};
use serde_json::Value;

use crate::TimelineHost;
use crate::style::{MN_CHEVRON_DOWN, MN_CHEVRON_RIGHT, MN_SANS, MN_TRACKING, mn_color, mn_rem};

const TXT: &str = "#ececef";
const MUTED: &str = "#9aa1ab";
const FAINT: &str = "#8b919a";
const ACCENT: &str = "#e0a45a";
const GOOD: &str = "#4ec08a";
const WARN: &str = "#e0a94e";
const RISK: &str = "#e0796b";

/// `text-ui-9`, `text-ui-10`, `text-ui-10.5`, `text-ui-11`, `text-ui-12` (line height 1.5).
const fn sans(px: f32, weight: f32) -> TextStyle {
    TextStyle::new(px, weight).lh(px * 1.5).tracking(MN_TRACKING).family(MN_SANS)
}
const fn mono(px: f32) -> TextStyle {
    TextStyle::new(px, 400.0).lh(px * 1.5).tracking(crate::style::MN_TRACKING - 0.0155 * px).family(rune::tok::Family::SystemMono)
}
const UI_10: TextStyle = sans(10.0, 400.0);
const UI_10_5: TextStyle = sans(10.5, 400.0);
const UI_9: TextStyle = sans(9.0, 400.0);
const UI_10_MEDIUM: TextStyle = sans(10.0, 500.0);
const UI_11: TextStyle = sans(11.0, 400.0);
const UI_11_MEDIUM: TextStyle = sans(11.0, 500.0);
const UI_12: TextStyle = sans(12.0, 400.0);
pub(crate) const UI_12_BOLD: TextStyle = sans(12.0, 600.0);
const MONO_9: TextStyle = mono(9.0);
const MONO_10: TextStyle = mono(10.0);
const MONO_10_5: TextStyle = mono(10.5);

/// Lucide `history`.
static HISTORY: Icon = Icon {
    name: "lucide-history",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l4 2"/></g>"#,
};
/// Lucide `share-2`.
static SHARE: Icon = Icon {
    name: "lucide-share-2",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><line x1="8.59" x2="15.42" y1="13.51" y2="17.49"/><line x1="15.41" x2="8.59" y1="6.51" y2="10.49"/></g>"#,
};
/// Lucide `eye`.
static EYE: Icon = Icon {
    name: "lucide-eye",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0"/><circle cx="12" cy="12" r="3"/></g>"#,
};
/// Lucide `circle-check` (`CheckCircle2`).
static CHECK_CIRCLE: Icon = Icon {
    name: "lucide-circle-check",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/></g>"#,
};
/// Lucide `check`.
static CHECK: Icon = Icon {
    name: "lucide-check",
    view: 24.0,
    body: r#"<path d="M20 6 9 17l-5-5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
/// Lucide `circle-x` (`XCircle`).
static X_CIRCLE: Icon = Icon {
    name: "lucide-circle-x",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="m15 9-6 6"/><path d="m9 9 6 6"/></g>"#,
};
/// Lucide `loader-circle` (`Loader2`).
static LOADER: Icon = Icon {
    name: "lucide-loader-circle",
    view: 24.0,
    body: r#"<path d="M21 12a9 9 0 1 1-6.219-8.56" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// A theme color with alpha `a` (0-100, as Tailwind `/a`).
fn tint(hex: &str, a: u32) -> Color {
    mn_color(&format!("{hex}{:02x}", (a * 255 + 50) / 100))
}

fn str_of<'v>(v: &'v Value, k: &str) -> &'v str {
    v[k].as_str().map_or("", str::trim)
}

/// The first `n` characters of `s`, then `tail` when `s` is longer.
fn clip(s: &str, n: usize, tail: &str) -> String {
    if s.chars().count() > n { format!("{}{tail}", s.chars().take(n).collect::<String>()) } else { s.to_owned() }
}

/// The receipt kind of a part input (`receipt`).
fn kind(input: &Value) -> &str {
    str_of(input, "receipt")
}

/// The status of a swarm pill (`SwarmPendingStatus`).
fn pill_status(input: &Value) -> &str {
    match str_of(input, "status") {
        "" => "running",
        s => s,
    }
}

/// Whether a receipt stays on a row of its own (`groupAgentActivity` flushes the fold at it).
pub fn top_level(input: &Value) -> bool {
    match kind(input) {
        "pending_review" | "auth_failure" | "turn_terminal" => true,
        "swarm_pending" => pill_status(input) == "waiting",
        _ => false,
    }
}

/// `formatTokens` (`autoReceipts.ts`).
fn tokens(n: f64) -> String {
    if !n.is_finite() || n < 0.0 {
        return "0".into();
    }
    let short = |v: f64, unit: &str| format!("{}{unit}", format!("{v:.1}").trim_end_matches(".0"));
    if n >= 999_950.0 {
        short(n / 1_000_000.0, "M")
    } else if n >= 1000.0 {
        short(n / 1000.0, "k")
    } else {
        format!("{}", n.round())
    }
}

/// `formatAutoBudgetMeters`: "2/20 swarms · 4.1k/50k tok · 45s".
fn meters(snap: &Value) -> String {
    let mut parts = Vec::new();
    if let (Some(u), Some(m)) = (snap["swarms_used"].as_f64(), snap["max_swarms"].as_f64()) {
        parts.push(format!("{u}/{m} swarms"));
    }
    if let Some(u) = snap["tokens_used"].as_f64() {
        let max = snap["max_tokens"].as_f64().filter(|m| *m > 0.0).map_or(String::new(), |m| format!("/{}", tokens(m)));
        parts.push(format!("{}{max} tok", tokens(u)));
    }
    if let Some(e) = snap["elapsed_s"].as_f64() {
        parts.push(format!("{}s", e.max(0.0).round()));
    }
    parts.join(" \u{b7} ")
}

/// The tone of a gate or verify line.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Tone {
    Good,
    Risk,
    Warn,
    Muted,
    Busy,
}

/// The label, detail and tone of a telemetry line (`autoReceipts.ts`): `None` for the kinds
/// that are not one.
pub fn presentation(input: &Value) -> Option<(String, String, Tone)> {
    let cmd = || [str_of(input, "cmd"), str_of(input, "command")].into_iter().find(|c| !c.is_empty()).unwrap_or("").to_owned();
    let attempts = input["attempts"].as_f64().filter(|a| *a > 0.0).map_or(0, |a| a.round() as u64);
    let join = |a: String, b: String| [a, b].into_iter().filter(|x| !x.is_empty()).collect::<Vec<_>>().join(" \u{b7} ");
    Some(match kind(input) {
        "auto_status" => {
            let n = input["cycle"].as_f64().map_or(0.0, |c| c.max(0.0).round());
            (format!("Full-auto \u{b7} cycle {n}"), meters(&input["snapshot"]), Tone::Muted)
        }
        "auto_halt" => {
            let raw = str_of(input, "reason");
            let label = marionette_wire::halt_label(raw);
            let detail = if raw.is_empty() { "Budget or policy ended the run" } else { raw };
            let m = meters(&input["snapshot"]);
            let detail = if m.is_empty() { detail.to_owned() } else { format!("{detail} \u{b7} {m}") };
            (label.to_owned(), detail, if label == marionette_wire::HALT_MET { Tone::Good } else { Tone::Muted })
        }
        "command_blocked" => {
            let detail = [str_of(input, "reason"), str_of(input, "category")].into_iter().find(|t| !t.is_empty()).unwrap_or("Full-auto safety policy blocked this command");
            ("Command not run".to_owned(), detail.to_owned(), Tone::Risk)
        }
        "quality_gate" => {
            let outcome = match str_of(input, "outcome") {
                "" if input["passed"] == true => "passed",
                "" => "failed",
                o => o,
            };
            let c = cmd();
            match outcome {
                "passed" => ("Quality gate passed".into(), c, Tone::Good),
                "failed" => (
                    if input["block_finish"] == true { "Quality gate failed \u{b7} finish blocked" } else { "Quality gate failed" }.into(),
                    join(c, if attempts > 0 { format!("attempt {attempts}") } else { String::new() }),
                    Tone::Risk,
                ),
                "skipped_unchanged" => ("Quality gate skipped".into(), if c.is_empty() { "unchanged workspace".into() } else { format!("{c} \u{b7} unchanged") }, Tone::Muted),
                "budget_halt" => ("Quality gate budget halted".into(), join(c, if attempts > 0 { format!("{attempts} attempts") } else { String::new() }), Tone::Warn),
                o => (format!("Quality gate \u{b7} {o}"), c, Tone::Muted),
            }
        }
        "verifying" => (if input["auto"] == true { "Auto-verifying\u{2026}" } else { "Verifying\u{2026}" }.into(), cmd(), Tone::Busy),
        k @ ("auto_verify" | "verification") => {
            let passed = input["passed"] == true;
            let auto = k == "auto_verify";
            let label = match (passed, auto) {
                (true, true) => "Auto-verify passed",
                (true, false) => "Verification passed",
                (false, true) => "Auto-verify failed",
                (false, false) => "Verification failed",
            };
            (label.into(), cmd(), if passed { Tone::Good } else { Tone::Risk })
        }
        _ => return None,
    })
}

/// The fold headline of a group of receipts alone (`ActivityGroup` `quietSummary`): a fold with
/// a swarm is work, else the label of its first status line names it.
pub fn fold_label(inputs: &[Value]) -> String {
    let swarm = inputs.iter().any(|i| matches!(kind(i), "swarm_pending" | "swarm_result"));
    if !swarm && let Some((label, ..)) = inputs.first().and_then(presentation) {
        return label;
    }
    worked(inputs)
}

/// `workFoldLabel`: "Worked for Ns" over the times of the receipts. React has the time only while
/// the page that saw the turn stays open, and hides the fold (swarm cards too) when it has none.
/// Rune reads the saved times, with the 1 s floor of React `turnSpanMs`, and says "Worked" when
/// no receipt has a time.
fn worked(inputs: &[Value]) -> String {
    let ts: Vec<i64> = inputs.iter().filter_map(|i| i["ts"].as_i64()).collect();
    match ts.iter().max().zip(ts.iter().min()) {
        Some((a, b)) => format!("Worked for {}", crate::turns::elapsed((a - b).max(1000))),
        None => "Worked".into(),
    }
}

pub(crate) fn spinner(size: f32, color: Color, calm: bool) -> El {
    let i = icon(&LOADER, size).key("spin").color(color);
    let i = if calm { i } else { i.looping(LoopSpec::rotation(1.0).fps(rune::AnimRate::DEFAULT_ICON_FPS)) };
    el().size(size, size).child(i)
}

/// `rounded-full border py-1 px-3 w-fit my-1 gap-1.5`.
fn pill(key: String, border: Color, fill: Color) -> El {
    row().key(key).max_w_full().my(mn_rem(0.25)).py(mn_rem(0.25)).px(mn_rem(0.75)).gap(mn_rem(0.375)).center_y().radius(999.0).border(1.0, border).fill(fill)
}

/// A job id that opens the job in the Jobs card (`SwarmJobIdButton`). The id of a flow run opens
/// nothing, so it is plain text.
fn job_link<S: TimelineHost>(key: String, id: &str, font: TextStyle) -> El {
    let to = id.to_owned();
    let label = text(id.to_owned()).key(key).font(font);
    if !S::goal_opens("", id) {
        return label.color(mn_color(FAINT)).single_line().into();
    }
    label
        .color(tint(ACCENT, 85))
        .role("link")
        .help("Open in Jobs")
        .cursor(Cursor::Pointer)
        .single_line()
        .on_press(move |s: &mut S, tx: &mut Tx| s.open_link(&to, tx))
}

/// A file chip that opens the file (`openAgentFile`).
fn file_chip<S: TimelineHost>(key: String, path: &str) -> El {
    let to = path.to_owned();
    let shown = path.replace('\\', "/");
    row()
        .key(key)
        .role("link")
        .help(format!("Open {path}"))
        .px(4.0)
        .py(2.0)
        .radius(4.0)
        .border(1.0, tint("#2c3036", 50))
        .fill(tint("#22262b", 60))
        .cursor(Cursor::Pointer)
        .child(text(shown).font(MONO_9).color(tint(ACCENT, 85)).single_line())
        .on_press(move |s: &mut S, tx: &mut Tx| s.open_goal("", "read_file", &to, tx))
}

/// One worker of a swarm job (`SwarmWorkerRow`, `lib/swarmWorkers.ts`).
#[derive(Clone, Debug, Default, PartialEq, Eq, Hash)]
pub struct WorkerRow {
    pub task_id: String,
    pub role: String,
    pub model: String,
    pub status: String,
    pub tokens: Option<i64>,
    pub last_action: String,
}

/// The workers of the job behind a transcript swarm id (`SwarmWorkers`).
#[derive(Clone, Debug, Default, PartialEq, Eq, Hash)]
pub struct SwarmWorkers {
    pub job_id: String,
    pub rows: Vec<WorkerRow>,
}

/// `statusTone` (`SwarmWorkerRows.tsx`).
fn worker_tone(status: &str) -> Color {
    match status.to_lowercase().as_str() {
        "running" | "in_progress" | "claimed" => mn_color(ACCENT),
        "failed" | "error" | "cancelled" => tint(RISK, 85),
        "complete" | "completed" | "done" => tint(GOOD, 85),
        _ => mn_color(FAINT),
    }
}

/// `formatTokenCount` (`ledgerDisplay.ts`).
pub fn token_count(n: i64) -> String {
    let short = |v: f64, unit: &str| format!("{}{unit}", format!("{v:.1}").trim_end_matches(".0"));
    if n >= 1_000_000 {
        short(n as f64 / 1_000_000.0, "M")
    } else if n >= 1000 {
        short(n as f64 / 1000.0, "k")
    } else {
        n.to_string()
    }
}

/// `SwarmWorkerRows`: one row for each worker of a swarm (role, model, state, tokens, the last
/// thing it did). A row opens the job in the Jobs card. `None` when the host has no rows.
fn worker_rows<S: TimelineHost>(s: &S, key: &str, running: bool) -> Option<El> {
    let workers = s.swarm_workers(key, running)?;
    if workers.rows.is_empty() {
        return None;
    }
    let mut list = col()
        .key("workers")
        .w_full()
        .ml(4.0)
        .mt(2.0)
        .mb(4.0)
        .pl(12.0)
        .gap(1.0)
        .border_sides([0.0, 0.0, 0.0, 1.0], tint("#2c3036", 50))
        .border_layout()
        // A large swarm scrolls in its own box, so it does not push the chat away.
        .max_h(240.0)
        .scroll(rune::ScrollSpec::default());
    for (i, r) in workers.rows.iter().enumerate() {
        let job = workers.job_id.clone();
        list = list.child(
            row()
                .key(format!("worker-{i}-{}", r.task_id))
                .role("button")
                .help("Open in Jobs")
                .w_full()
                .min_w(0.0)
                .py(2.0)
                .gap(8.0)
                .center_y()
                .cursor(Cursor::Pointer)
                .hover_group_pointer()
                .child(text(r.role.clone()).key("role").font(UI_11).color(tint(TXT, 85)).group_color(mn_color(TXT)).single_line())
                .children((!r.model.is_empty()).then(|| text(r.model.clone()).key("model").font(UI_11).color(mn_color(FAINT)).single_line()))
                .child(text(r.status.clone()).key("status").font(UI_11).color(worker_tone(&r.status)).single_line())
                .children(r.tokens.map(|t| text(format!("{} tok", token_count(t))).key("tokens").font(UI_11).color(mn_color(FAINT)).single_line()))
                .children((!r.last_action.is_empty()).then(|| {
                    text(r.last_action.clone()).key("action").font(UI_11).color(tint(FAINT, 80)).group_color(mn_color(MUTED)).truncate().shrink().min_w(0.0)
                }))
                .on_press(move |s: &mut S, tx: &mut Tx| s.open_link(&job, tx)),
        );
    }
    Some(list)
}

/// The results of one swarm share one row (owner, 2026-12-28: 14 red boxes for one swarm). `waves`
/// gives the step that draws each such row, with the steps of its results.
pub(crate) fn waves(steps: &[crate::turns::Step]) -> Vec<(usize, Vec<usize>)> {
    let input = |i: usize| steps[i].tool_ref().filter(|_| crate::turns::is_receipt(&steps[i])).map(|t| t.payload.input());
    let mut results: Vec<(usize, String)> = (0..steps.len()).filter_map(|i| input(i).filter(|v| kind(v) == "swarm_result").map(|v| (i, str_of(&v, "job_id").to_owned()))).collect();
    let mut out = Vec::new();
    for i in 0..steps.len() {
        let Some(v) = input(i).filter(|v| kind(v) == "swarm_pending") else { continue };
        let ids = pill_jobs(&v);
        if ids.len() > 1 {
            let (own, rest) = results.into_iter().partition(|(_, job)| ids.contains(job));
            results = rest;
            out.push((i, Vec::from_iter(own.into_iter().map(|(at, _): (usize, String)| at))));
        }
    }
    // The pill of these results is in another fold, or the chat has none.
    if results.len() > 1 {
        out.push((results[0].0, results.iter().map(|(at, _)| *at).collect()));
    }
    out
}

fn pill_jobs(input: &Value) -> Vec<String> {
    input["job_ids"].as_array().into_iter().flatten().filter_map(Value::as_str).filter(|i| !i.is_empty()).map(str::to_owned).collect()
}

/// The state and the counts of a swarm: "14 failed, 1 running".
fn wave_words(workers: usize, runs: bool, results: &[Value]) -> (&'static str, String) {
    let done = results.iter().filter(|r| str_of(r, "error").is_empty() && ["applied", "held_for_review", "analysis_ok"].iter().any(|k| r[*k] == true)).count();
    let failed = results.len() - done;
    let open = workers.saturating_sub(results.len());
    let state = match (runs && open > 0, failed, done) {
        (true, ..) => "running",
        (_, 0, 0) => "ended",
        (_, 0, _) => "done",
        (_, _, 0) => "failed",
        _ => "partial",
    };
    let counts = [(failed, "failed"), (done, "done"), (open, if state == "running" { "running" } else { "with no result" })];
    (state, counts.iter().filter(|(n, _)| *n > 0).map(|(n, w)| format!("{n} {w}")).collect::<Vec<_>>().join(", "))
}

/// One swarm: a status line with the counts, which opens to the results of the workers. `head`: the
/// receipt that the row stands on. `results`: the receipt id and the input of each result.
pub(crate) fn wave_card<S: TimelineHost>(s: &S, id: &str, head: &Value, results: &[(String, Value)]) -> El {
    let jobs = pill_jobs(head);
    let runs = kind(head) == "swarm_pending" && pill_status(head) == "running";
    let inputs: Vec<Value> = results.iter().map(|(_, v)| v.clone()).collect();
    let (state, counts) = wave_words(jobs.len().max(results.len()), runs, &inputs);
    let ink = match state {
        "running" => mn_color(MUTED),
        "failed" => mn_color(RISK),
        "partial" => mn_color(WARN),
        "done" => mn_color(GOOD),
        _ => mn_color(FAINT),
    };
    let border = match state {
        "failed" => tint(RISK, 30),
        "partial" => tint(WARN, 30),
        _ => tint("#2c3036", 60),
    };
    let glyph = match state {
        "running" => spinner(13.0, mn_color(ACCENT), s.reduced_motion()),
        "done" => icon(&CHECK_CIRCLE, 13.0).color(ink),
        "failed" => icon(&X_CIRCLE, 13.0).color(ink),
        _ => el().key("dot").size(6.0, 6.0).radius(3.0).mx(3.5).fill(ink),
    };
    let title = str_of(head, "objective");
    let title = title.strip_prefix("Parallel wave of goals: ").unwrap_or(title);
    // A finished swarm has no pill receipt, only its results: the row and its fold keep their key.
    let same = jobs.iter().map(String::as_str).chain(inputs.iter().map(|v| str_of(v, "job_id"))).filter(|j| !j.is_empty()).min().unwrap_or(id);
    let key = format!("wave-{same}");
    let fold = format!("tool:{same}:wave");
    let has_body = !results.is_empty();
    let open = has_body && crate::disclosure::is_open(s, &fold, false);
    let (held, job) = (key.clone(), jobs.first().cloned().unwrap_or_default());
    let line = row()
        .key("wave-head")
        .role("button")
        .label(format!("swarm {state}: {counts}"))
        .expanded(open)
        .w_full()
        .px(mn_rem(0.625))
        .py(mn_rem(0.375))
        .gap(mn_rem(0.5))
        .center_y()
        .cursor(Cursor::Pointer)
        .hover_fill(tint("#22262b", 40))
        .child(glyph)
        .child(text(format!("swarm {state}")).key("state").font(UI_11_MEDIUM).color(ink).single_line())
        .child(text(clip(title, 70, "...")).key("title").font(UI_11).color(mn_color(MUTED)).truncate().shrink().min_w(0.0))
        .child(el().key("gap").grow(1.0).min_w(8.0))
        .child(text(counts).key("counts").font(UI_11).color(mn_color(FAINT)).single_line())
        .children(has_body.then(|| icon(if open { &MN_CHEVRON_DOWN } else { &MN_CHEVRON_RIGHT }, 12.0).color(mn_color(FAINT))))
        .on_press(move |s: &mut S, tx: &mut Tx| {
            if has_body {
                crate::disclosure::flip_in_place(s, tx, &fold, &held);
            } else if !job.is_empty() {
                s.open_link(&job, tx);
            }
        });
    let mut card = col().key(key).w_full().my(mn_rem(0.25)).radius(mn_rem(0.375)).border(1.0, border).fill(tint("#181a1d", 40)).clip_rounded(mn_rem(0.375)).child(line);
    if open {
        let rows = results.iter().fold(col().key("wave-rows").w_full().px(mn_rem(0.5)).pb(mn_rem(0.25)), |c, (rid, v)| c.child(swarm_card::<S>(s, rid, v, 1, true)));
        card = card.child(rows);
    }
    card
}

/// The cause of a failed worker in the words of the provider. The backend gives a code
/// (`agentic_orchestrator_failed`) and has the cause in the summary.
fn cause(error: &str, summary: &str) -> String {
    // "Agentic engine error: ... task_1 failed (http_status:400)", then a line of the provider.
    let mut lines = summary.lines().skip_while(|l| !l.starts_with("Agentic engine error: "));
    let own = lines.next().and_then(|l| l.rsplit_once(") ")).map_or("", |(_, t)| t.trim());
    let next = lines.next().filter(|l| ["events: ", "job_status: ", "tasks: ", "worker: "].iter().all(|p| !l.starts_with(p))).unwrap_or("").trim();
    let said = if own.is_empty() { next } else { own };
    if error.contains(' ') || said.is_empty() { error.to_owned() } else { said.to_owned() }
}

/// `SwarmPendingPill`.
fn swarm_pill<S: TimelineHost>(s: &S, id: &str, input: &Value) -> El {
    // A done pill whose jobs all have a result card (`marionette_wire` marks it).
    if input["covered"] == true {
        return el().key(format!("swp-{id}")).size(0.0, 0.0);
    }
    let status = pill_status(input);
    let objective = clip(str_of(input, "objective"), 60, "...");
    let label = match status {
        "failed" => "swarm failed",
        "partial" => "swarm partial",
        "ended" => "swarm ended",
        "done" => "swarm done",
        "waiting" => "swarm waiting",
        _ => "swarm running",
    };
    let (border, fill, ink) = match status {
        "failed" => (tint(RISK, 30), tint(RISK, 10), tint(RISK, 80)),
        "partial" => (tint(WARN, 30), tint(WARN, 10), mn_color(WARN)),
        "ended" => (tint("#2c3036", 20), tint("#22262b", 15), mn_color(FAINT)),
        "done" => (tint("#2c3036", 30), tint("#22262b", 20), mn_color(FAINT)),
        "waiting" => (tint(WARN, 30), tint("#22262b", 60), mn_color(WARN)),
        _ => (tint("#2c3036", 60), tint("#22262b", 60), mn_color(MUTED)),
    };
    let dot = match status {
        "failed" => tint(RISK, 50),
        "partial" | "waiting" => tint(WARN, 50),
        "done" => tint(GOOD, 40),
        _ => tint(FAINT, 40),
    };
    let mark = if status == "running" { spinner(11.0, mn_color(ACCENT), s.reduced_motion()) } else { el().key("dot").size(6.0, 6.0).radius(3.0).fill(dot) };
    let key = pill_jobs(input).into_iter().next().unwrap_or_default();
    let mut words = row().key("words").gap(4.0).center_y().shrink().min_w(0.0).child(text(format!("{label}: {objective}")).font(UI_11).color(ink).truncate().shrink().min_w(0.0));
    if !key.is_empty() {
        words = words.child(job_link::<S>("job-0".into(), &key, MONO_10_5));
    }
    // React draws the rows while the swarm runs, or when no result card follows. A done pill
    // that a result covers is not in the timeline (`marionette_wire`), so a done pill shows them.
    let rows = if key.is_empty() { None } else { worker_rows::<S>(s, &key, status == "running") };
    col()
        .key(format!("swp-{id}"))
        .w_full()
        .child(fit("pill-row".into(), pill("pill".into(), border, fill).role("status").child(mark).child(words)))
        .children(rows)
}

/// `w-fit`: a row of the column as wide as its content.
fn fit(key: String, inner: El) -> El {
    row().key(key).w_full().child(inner)
}

/// `reuseStatusLabel`.
fn reuse_label(status: &str) -> Option<&'static str> {
    match status.to_lowercase().as_str() {
        "reused" => Some("prior validation reused"),
        "partial" => Some("partially revalidated"),
        "invalidated" => Some("prior validation invalidated"),
        _ => None,
    }
}

/// `visibleSwarmSummary`: the "N findings via X (M artifacts)" line says nothing new.
fn visible_summary(summary: &str) -> &str {
    let words: Vec<&str> = summary.split_whitespace().collect();
    let generic = words.len() >= 5
        && words[0].parse::<u64>().is_ok()
        && words[1].eq_ignore_ascii_case("findings")
        && words[2].eq_ignore_ascii_case("via")
        && summary.ends_with(')')
        && summary.rfind('(').is_some_and(|i| summary[i + 1..].trim_end_matches(')').split_whitespace().next().is_some_and(|n| n.parse::<u64>().is_ok()));
    if generic { "" } else { summary }
}

/// `SwarmResultCard`: one status line that opens to the job, goal, files and summary. `in_wave`: a
/// row in the list of its swarm, so it names its own state only.
fn swarm_card<S: TimelineHost>(s: &S, id: &str, input: &Value, same: usize, in_wave: bool) -> El {
    let applied = input["applied"] == true;
    let error = str_of(input, "error");
    let held = input["held_for_review"] == true;
    let analysis = input["analysis_ok"] == true;
    let job = str_of(input, "job_id").to_owned();
    let objective = str_of(input, "objective");
    let summary = visible_summary(str_of(input, "summary"));
    let files: Vec<&str> = input["files"].as_array().into_iter().flatten().filter_map(Value::as_str).collect();
    let reuse = reuse_label(str_of(input, "reuse_status"));
    let reason = match str_of(input, "reuse_reason") {
        "first_pass" | "no_reusable_candidate" => "",
        r => r,
    };
    let source = str_of(input, "source_job_id").to_owned();
    let invalidated: Vec<&str> = input["invalidated_paths"].as_array().into_iter().flatten().filter_map(Value::as_str).map(str::trim).filter(|p| !p.is_empty()).collect();
    let delivery = &input["artifact_delivery"];
    #[derive(PartialEq)]
    enum T {
        Applied,
        Held,
        Analysis,
        Failed,
    }
    let tone = if applied {
        T::Applied
    } else if !error.is_empty() {
        T::Failed
    } else if held {
        T::Held
    } else if analysis {
        T::Analysis
    } else {
        T::Failed
    };
    let (label, border, ink, glyph, glyph_ink) = match tone {
        T::Applied => ("swarm done", tint(GOOD, 30), mn_color(GOOD), &CHECK_CIRCLE, mn_color(GOOD)),
        T::Held => ("held for review", tint(ACCENT, 30), mn_color(ACCENT), &EYE, mn_color(ACCENT)),
        T::Analysis => ("analysis done", tint("#2c3036", 50), mn_color(MUTED), &CHECK_CIRCLE, mn_color(MUTED)),
        T::Failed => ("swarm failed", tint(RISK, 30), mn_color(RISK), &X_CIRCLE, mn_color(RISK)),
    };
    let label = label.strip_prefix("swarm ").filter(|_| in_wave).unwrap_or(label);
    let has_body = !summary.is_empty()
        || (tone == T::Failed && !error.is_empty())
        || (applied && !files.is_empty())
        || tone == T::Held
        || tone == T::Analysis
        || !job.is_empty()
        || !source.is_empty()
        || !reason.is_empty()
        || !invalidated.is_empty()
        || reuse.is_some()
        || delivery.is_object();
    let key = format!("swr-{id}");
    // A `tool:` key: the memo of the fold row reads those (`ToolsAuxStamp`).
    let fold = format!("tool:{id}:open");
    let open = has_body && crate::disclosure::is_open(s, &fold, false);
    let right = match tone {
        T::Applied if !files.is_empty() => Some((format!("{} file{}", files.len(), if files.len() == 1 { "" } else { "s" }), mn_color(FAINT))),
        T::Applied => (!summary.is_empty()).then(|| (summary.to_owned(), mn_color(FAINT))),
        T::Held => Some(("awaiting review".to_owned(), tint(ACCENT, 70))),
        T::Analysis => Some((if summary.is_empty() { "findings".to_owned() } else { summary.to_owned() }, mn_color(FAINT))),
        T::Failed => Some((if error.is_empty() { "error".to_owned() } else { cause(error, summary) }, tint(RISK, 70))),
    };
    let words = if tone == T::Failed && same > 1 { format!("{label} \u{d7}{same}") } else { label.to_owned() };
    let (toggle, held) = (fold, key.clone());
    let art_held = held.clone();
    let head = row()
        .key("swr-head")
        .role("button")
        .label(label)
        .help(if tone == T::Held { "Open Review tab".to_owned() } else { objective.to_owned() })
        .w_full()
        .px(mn_rem(0.625))
        .py(mn_rem(0.375))
        .gap(mn_rem(0.5))
        .center_y()
        .cursor(if has_body { Cursor::Pointer } else { Cursor::Default })
        .hover_fill(if has_body { tint("#22262b", 40) } else { Color::TRANSPARENT })
        .child(icon(glyph, 13.0).color(glyph_ink))
        .child(text(words).font(UI_11_MEDIUM).color(ink).single_line())
        .children(reuse.map(|r| {
            row().key("reuse").px(6.0).py(2.0).radius(4.0).border(1.0, tint("#2c3036", 50)).fill(tint("#22262b", 70)).child(text(r).font(MONO_9).color(mn_color(MUTED)).single_line())
        }))
        .child(text(if objective.is_empty() { "swarm".to_owned() } else { clip(objective, 70, "...") }).font(UI_11).color(mn_color(MUTED)).truncate().shrink().min_w(0.0))
        .child(el().key("gap").grow(1.0).min_w(8.0))
        .children(right.map(|(t, c)| text(t).key("right").font(UI_11).color(c).truncate().max_w(220.0)))
        .children(has_body.then(|| icon(if open { &MN_CHEVRON_DOWN } else { &MN_CHEVRON_RIGHT }, 12.0).color(mn_color(FAINT))))
        .on_press(move |s: &mut S, tx: &mut Tx| {
            if tone == T::Held {
                s.open_review(tx);
            }
            if has_body {
                crate::disclosure::flip_in_place(s, tx, &toggle, &held);
            }
        });
    let mut card = col().key(key).max_w_full().my(mn_rem(0.25)).radius(mn_rem(0.375)).border(1.0, border).fill(tint("#181a1d", 40)).clip_rounded(mn_rem(0.375)).child(head);
    // `SwarmWorkerRows` of the job, under the status line, open or not.
    if !job.is_empty()
        && let Some(rows) = worker_rows::<S>(s, &job, false)
    {
        card = card.child(row().key("swr-workers").w_full().px(mn_rem(0.625)).child(rows));
    }
    if open {
        let line = |k: &'static str, tag: &str, body: String, font: TextStyle| {
            row().key(k).w_full().child(text(format!("{tag} ")).font(UI_10).color(mn_color(FAINT)).single_line()).child(text(body).font(font).color(mn_color(MUTED)).wrap_anywhere().shrink().min_w(0.0))
        };
        let mut body = col().key("swr-body").w_full().px(mn_rem(0.625)).pb(mn_rem(0.5)).pt(mn_rem(0.375)).gap(mn_rem(0.375)).border_sides([1.0, 0.0, 0.0, 0.0], tint("#2c3036", 30)).border_layout();
        if !job.is_empty() {
            body = body.child(row().key("job").gap(6.0).center_y().child(text("job").font(MONO_10).color(mn_color(MUTED))).child(job_link::<S>("job-link".into(), &job, MONO_10)));
        }
        if !objective.is_empty() {
            body = body.child(line("goal", "goal", objective.to_owned(), UI_10));
        }
        if !str_of(input, "cwd").is_empty() {
            body = body.child(line("cwd", "cwd", str_of(input, "cwd").to_owned(), MONO_10));
        }
        if reuse.is_some() || !reason.is_empty() || !source.is_empty() {
            let mut r = row().key("reuse-line").gap(4.0).center_y().flex_wrap().child(text(reuse.unwrap_or("validation")).font(MONO_10).color(mn_color(MUTED)));
            if !source.is_empty() {
                r = r.child(text("from").font(MONO_10).color(mn_color(MUTED))).child(job_link::<S>("source-link".into(), &source, MONO_10));
            }
            if !reason.is_empty() {
                r = r.child(text(format!("({reason})")).font(MONO_10).color(mn_color(MUTED)));
            }
            body = body.child(r);
        }
        if delivery.is_object() {
            let n = delivery["pm_artifacts"].as_u64().unwrap_or(0);
            let ok = delivery["available_to_inspect"].as_u64().unwrap_or(0);
            let complete = delivery["complete"] == true;
            let mut d = col()
                .key("delivery")
                .w_full()
                .padding(mn_rem(0.5))
                .gap(mn_rem(0.25))
                .radius(4.0)
                .border(1.0, if complete { tint("#2c3036", 40) } else { tint(WARN, 40) })
                .fill(if complete { tint("#22262b", 20) } else { tint(WARN, 5) });
            // `swarm-delivery-toggle`: the counts, and a press shows the artifact list.
            let art_key = format!("tool:{id}:artifacts");
            let art_open = crate::disclosure::is_open(s, &art_key, false);
            let strong = |k: &'static str, t: String| text(t).key(k).font(UI_10_MEDIUM).color(mn_color(TXT)).single_line();
            d = d.child(
                row()
                    .key("delivery-toggle")
                    .role("button")
                    .w_full()
                    .gap(4.0)
                    .center_y()
                    .flex_wrap()
                    .cursor(Cursor::Pointer)
                    .hover_group_pointer()
                    .child(icon(if art_open { &MN_CHEVRON_DOWN } else { &MN_CHEVRON_RIGHT }, 11.0).color(mn_color(MUTED)))
                    .child(text("Artifacts").key("a").font(UI_10).color(mn_color(MUTED)).group_color(mn_color(TXT)).single_line())
                    .child(strong("an", n.to_string()))
                    .child(el().key("sp").w(12.0))
                    .child(text("Available to inspect").key("b").font(UI_10).color(mn_color(MUTED)).group_color(mn_color(TXT)).single_line())
                    .child(strong("bn", format!("{ok}/{n}")))
                    .on_press(move |s: &mut S, tx: &mut Tx| {
                        crate::disclosure::flip_in_place(s, tx, &art_key, &art_held);
                    }),
            );
            if !complete {
                d = d.child(text("Synthesis continued with incomplete PM evidence.").font(UI_10).color(mn_color(WARN)));
                for (i, m) in delivery["missing"].as_array().into_iter().flatten().enumerate() {
                    let task = Some(str_of(m, "task_id")).filter(|t| !t.is_empty()).unwrap_or("unknown task");
                    d = d.child(text(format!("{} \u{b7} {task}", str_of(m, "id"))).key(format!("miss-{i}")).font(MONO_10).color(mn_color(WARN)).wrap_anywhere());
                }
            }
            let artifacts: Vec<&Value> = input["artifacts"].as_array().into_iter().flatten().collect();
            if art_open && !artifacts.is_empty() {
                let mut list = col().key("artifacts").w_full().max_h(288.0).gap(4.0).scroll(rune::ScrollSpec::default());
                for (i, a) in artifacts.iter().enumerate() {
                    let aid = str_of(a, "id").to_owned();
                    // React opens the job, and names the artifact when it has an id.
                    let to = if aid.is_empty() || job.is_empty() { job.clone() } else { format!("{job}#artifact") };
                    let head = row()
                        .key("head")
                        .gap(8.0)
                        .center_y()
                        .flex_wrap()
                        .child(text(str_of(a, "type").to_uppercase()).key("type").font(UI_9).color(mn_color(FAINT)).single_line())
                        .children((!aid.is_empty()).then(|| text(aid.clone()).key("id").font(MONO_9).color(tint(ACCENT, 80)).wrap_anywhere()));
                    list = list.child(
                        col()
                            .key(format!("art-{i}"))
                            .role("button")
                            .help(if aid.is_empty() { "Inspect job artifacts".to_owned() } else { format!("Inspect {aid} in Jobs") })
                            .w_full()
                            .px(8.0)
                            .py(6.0)
                            .radius(4.0)
                            .border(1.0, tint("#2c3036", 30))
                            .fill(tint("#181a1d", 30))
                            .hover_fill(tint("#22262b", 35))
                            .cursor(Cursor::Pointer)
                            .child(head)
                            .child(text(str_of(a, "headline").to_owned()).key("headline").mt(4.0).font(UI_10_5).color(mn_color(MUTED)).wrap())
                            .on_press(move |s: &mut S, tx: &mut Tx| {
                                if !to.is_empty() {
                                    s.open_link(&to, tx);
                                }
                            }),
                    );
                }
                d = d.child(list);
            }
            body = body.child(d);
        }
        if !invalidated.is_empty() {
            let chips = invalidated.iter().enumerate().fold(row().key("paths").gap(4.0).flex_wrap(), |r, (i, p)| r.child(file_chip::<S>(format!("inv-{i}"), p)));
            body = body.child(col().key("invalidated").gap(4.0).child(text("invalidated paths").font(MONO_10).color(mn_color(MUTED))).child(chips));
        }
        if applied && !files.is_empty() {
            body = body.child(files.iter().enumerate().fold(row().key("files").gap(4.0).flex_wrap(), |r, (i, f)| r.child(file_chip::<S>(format!("file-{i}"), f))));
        }
        if !applied && !error.is_empty() {
            body = body.child(text(error.to_owned()).key("error").font(MONO_10).color(tint(RISK, 90)).wrap_anywhere());
        }
        if !summary.is_empty() {
            body = body.child(text(summary.to_owned()).key("summary").font(UI_10_5).color(mn_color(MUTED)).wrap_anywhere().selectable(true));
        }
        card = card.child(body);
    }
    // `w-fit max-w-full`: the card is as wide as its line, not the column.
    row().key(format!("swr-fit-{id}")).w_full().child(card)
}

/// The row of a receipt in the tool fold (`ActivityGroup` rows).
pub fn mark<S: TimelineHost>(s: &S, id: &str, payload: &opencode_kit::model::ToolPayload, same: usize) -> El {
    let input = payload.input();
    let line = |glyph: Option<(&'static Icon, f32, Color)>, words: String, ink: Color, font: TextStyle| {
        row()
            .key(format!("rc-{id}"))
            .max_w_full()
            .py(2.0)
            .gap(mn_rem(0.375))
            .center_y()
            .children(glyph.map(|(g, size, c)| icon(g, size).color(c)))
            .child(text(words).font(font).color(ink).truncate().shrink().min_w(0.0))
    };
    match kind(&input) {
        "codegraph_context" => {
            let n = input["symbols"].as_u64().unwrap_or(0);
            let query = str_of(&input, "query");
            line(Some((&SHARE, 9.0, tint(FAINT, 60))), format!("CodeGraph consulted{}", if n > 0 { format!(" -- {n} symbols") } else { String::new() }), tint(FAINT, 70), UI_10)
                .help(if query.is_empty() { "CodeGraph consulted".to_owned() } else { format!("CodeGraph consulted for: {query}") })
        }
        "vault_cite" => {
            let snippets: Vec<&str> = input["snippets"].as_array().into_iter().flatten().filter_map(Value::as_str).collect();
            let first = snippets.first().map_or("", |f| f.trim());
            let first = if first.chars().count() > 72 { clip(first, 70, "\u{2026}") } else { first.to_owned() };
            let key = format!("vault-{id}");
            let (toggle, held) = (format!("tool:{id}:open"), key.clone());
            let open = crate::disclosure::is_open(s, &toggle, false);
            let head = line(Some((&HISTORY, 9.0, tint(FAINT, 60))), format!("from compacted history{}", if first.is_empty() { String::new() } else { format!(" -- {first}") }), tint(FAINT, 70), UI_10);
            let title = std::iter::once(str_of(&input, "query")).chain(snippets.iter().copied()).filter(|t| !t.is_empty()).collect::<Vec<_>>().join("\n");
            col()
                .key(key)
                .max_w_full()
                .role("button")
                .help(title)
                .cursor(Cursor::Pointer)
                .child(head)
                .children((open && snippets.len() > 1).then(|| text(snippets[1..].join("\n")).key("more").font(MONO_10).color(mn_color(FAINT)).wrap_anywhere()))
                .on_press(move |s: &mut S, tx: &mut Tx| {
                    crate::disclosure::flip_in_place(s, tx, &toggle, &held);
                })
        }
        "checkpoint" => line(Some((&HISTORY, 10.0, tint(FAINT, 70))), format!("Restore point \u{b7} {}", str_of(&input, "label")), tint(FAINT, 80), UI_10)
            .role("status")
            .label(format!("restore point created: {}", str_of(&input, "label"))),
        "swarm_pending" => swarm_pill::<S>(s, id, &input),
        "swarm_result" => swarm_card::<S>(s, id, &input, same, false),
        _ => match presentation(&input) {
            Some((label, detail, _)) => {
                let words = if detail.is_empty() { label } else { format!("{label} \u{b7} {detail}") };
                let font = if kind(&input) == "command_blocked" { UI_10 } else { MONO_10 };
                let help = str_of(&input, "output").chars().take(400).collect::<String>();
                let r = line(None, words, tint(FAINT, 80), font);
                if help.is_empty() { r } else { r.help(help) }
            }
            None => el().key(format!("rc-{id}")),
        },
    }
}

/// `TraceCopy`: "Trace: <id>" (`text-ui-10 font-mono text-faint/90 hover:text-muted truncate
/// max-w-[28ch]`). A press copies the id, and a tick shows for 2 s.
fn trace_copy<S: TimelineHost>(s: &S, id: &str) -> Option<El> {
    let trace = s.trace_id().trim().to_owned();
    if trace.is_empty() {
        return None;
    }
    let mark = format!("trace:{id}");
    let copied = crate::copied::is_copied(s, &mark);
    let copy = trace.clone();
    Some(
        row()
            .key("trace")
            .mt(mn_rem(0.375))
            .w_full()
            .child(
                row()
                    .key("trace-button")
                    .role("button")
                    .label("Copy trace id for support")
                    .help("Copy trace id for support")
                    .focusable(true)
                    .cursor(Cursor::Pointer)
                    .max_w(28.0 * 6.0)
                    .min_w(0.0)
                    .gap(4.0)
                    .center_y()
                    .hover_group_pointer()
                    .child(text(format!("Trace: {trace}")).key("trace-text").font(MONO_10).color(tint(FAINT, 90)).group_color(mn_color(MUTED)).single_line().truncate().shrink().min_w(0.0))
                    .children(copied.then(|| icon(&CHECK, 11.0).key("tick").color(mn_color(GOOD))))
                    .on_press(move |s: &mut S, tx: &mut Tx| {
                        tx.copy(copy.clone());
                        crate::copied::mark_copied(s, mark.clone(), tx);
                    }),
            ),
    )
}

/// A receipt on a row of its own (`TranscriptList` top-level items).
pub fn row_view<S: TimelineHost>(s: &S, id: &str, payload: &opencode_kit::model::ToolPayload) -> El {
    let input = payload.input();
    match kind(&input) {
        "pending_review" => {
            let rid = str_of(&input, "id");
            let summary = Some(str_of(&input, "summary")).filter(|t| !t.is_empty()).unwrap_or("Patch held for review");
            fit(format!("review-{id}"), pill("pill".into(), tint(ACCENT, 25), tint(ACCENT, 10))
                .role("button")
                .label("Open Review tab")
                .help("Open Review tab")
                .cursor(Cursor::Pointer)
                .hover_fill(tint(ACCENT, 15))
                .child(icon(&EYE, 11.0).color(mn_color(ACCENT)))
                .child(text(format!("review ready: {summary} ({})", rid.chars().take(12).collect::<String>())).font(UI_10).color(mn_color(ACCENT)).truncate().shrink().min_w(0.0))
                .on_press(|s: &mut S, tx: &mut Tx| s.open_review(tx)))
        }
        "auth_failure" => {
            let message = str_of(&input, "message").to_owned();
            let button = row()
                .key("auth-settings")
                .role("button")
                .label("Open Settings > Accounts")
                .mt(mn_rem(0.5))
                .px(mn_rem(0.625))
                .py(mn_rem(0.25))
                .radius(mn_rem(0.375))
                .border(1.0, tint(RISK, 40))
                .fill(tint(RISK, 10))
                .hover_fill(tint(RISK, 20))
                .cursor(Cursor::Pointer)
                .focusable(true)
                .child(text("Open Settings > Accounts").font(UI_11_MEDIUM).color(mn_color(RISK)).single_line())
                .on_press(|s: &mut S, tx: &mut Tx| s.open_settings_page("providers", tx));
            let body = col()
                .key("auth-body")
                .grow(1.0)
                .shrink()
                .min_w(0.0)
                .child(text("Provider auth failure.").font(UI_12_BOLD).color(mn_color(RISK)))
                .child(
                    text("The provider rejected the credential. The model and the prompt are not the cause. Fix the account in Settings > Accounts, then run it again.")
                        .font(UI_12)
                        .color(tint(RISK, 90))
                        .wrap(),
                )
                .children((!message.is_empty()).then(|| text(message).key("auth-message").font(MONO_10_5).color(tint(RISK, 80)).wrap_anywhere().selectable(true).mt(mn_rem(0.25))))
                .children(trace_copy::<S>(s, id))
                .child(row().key("auth-actions").w_full().child(button));
            row()
                .key(format!("auth-{id}"))
                .role("alert")
                .w_full()
                .my(mn_rem(0.375))
                .py(mn_rem(0.625))
                .px(mn_rem(0.875))
                .gap(mn_rem(0.5))
                .radius(mn_rem(0.5))
                .border(1.0, tint(RISK, 50))
                .fill(tint(RISK, 10))
                .child(el().mt(2.0).child(icon(&X_CIRCLE, 15.0).color(mn_color(RISK))))
                .child(body)
        }
        // `w-fit`: the chip is as wide as its text.
        "turn_terminal" => row().key(format!("term-{id}")).w_full().child(row()
            .key("chip")
            .role("status")
            .max_w_full()
            .my(mn_rem(0.25))
            .py(mn_rem(0.25))
            .px(mn_rem(0.75))
            .radius(mn_rem(0.375))
            .border(1.0, tint("#2c3036", 50))
            .child(text(str_of(&input, "text").to_owned()).font(MONO_10_5).color(mn_color(MUTED)).wrap().shrink().min_w(0.0))),
        "swarm_pending" => swarm_pill::<S>(s, id, &input),
        _ => mark::<S>(s, id, payload, 1),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    /// The rows of the chat f99ecd267e27: 15 workers, 14 refused, one runs.
    #[test]
    fn one_swarm_is_one_row() {
        use opencode_kit::model::{ToolPayload, ToolStatus};
        let failed = |job: &str| json!({"receipt": "swarm_result", "job_id": job, "error": "agentic_orchestrator_failed"});
        let good = |job: &str| json!({"receipt": "swarm_result", "job_id": job, "applied": true});
        let inputs = [json!({"receipt": "swarm_pending", "job_ids": ["a", "b", "c"], "status": "running"}), failed("a"), good("x"), failed("b"), good("y")];
        let payloads: Vec<ToolPayload> = inputs.iter().map(|v| ToolPayload::new(crate::turns::RECEIPT_TOOL, v.clone(), json!({}))).collect();
        let status = ToolStatus::Completed;
        let steps: Vec<crate::turns::Step> = payloads.iter().map(|payload| crate::turns::Step::Tool { id: "x", name: crate::turns::RECEIPT_TOOL, status: &status, files: &[], payload }).collect();
        assert_eq!(waves(&steps), [(0, vec![1, 3]), (2, vec![2, 4])]);
        assert!(waves(&steps[1..3]).len() == 1 && waves(&steps[1..2]).is_empty());
        assert_eq!(wave_words(3, true, &[failed("a"), failed("b")]), ("running", "2 failed, 1 running".into()));
        assert_eq!(wave_words(3, false, &[failed("a"), good("b")]), ("partial", "1 failed, 1 done, 1 with no result".into()));
        assert_eq!(wave_words(2, true, &[failed("a"), failed("b")]), ("failed", "2 failed".into()));
        let summary = "[provenance] x: http_status:400. Worker produced no changes.\nAgentic engine error: swarm exited with incomplete tasks: implement task_1 failed (http_status:400)\nModel m isn't included in OpenCode Go.\ntasks: implement=failed";
        assert_eq!(cause("agentic_orchestrator_failed", summary), "Model m isn't included in OpenCode Go.");
        assert_eq!(cause("agentic_orchestrator_failed", ""), "agentic_orchestrator_failed");
    }

    #[test]
    fn telemetry_copy_follows_react() {
        let p = |v: Value| presentation(&v).map(|(l, d, _)| (l, d));
        assert_eq!(p(json!({"receipt": "quality_gate", "outcome": "failed", "cmd": "pytest", "attempts": 2, "block_finish": true})), Some(("Quality gate failed \u{b7} finish blocked".into(), "pytest \u{b7} attempt 2".into())));
        assert_eq!(p(json!({"receipt": "quality_gate", "passed": true})), Some(("Quality gate passed".into(), String::new())));
        assert_eq!(p(json!({"receipt": "quality_gate", "outcome": "skipped_unchanged"})), Some(("Quality gate skipped".into(), "unchanged workspace".into())));
        assert_eq!(p(json!({"receipt": "verifying", "auto": true, "cmd": "cargo test"})), Some(("Auto-verifying\u{2026}".into(), "cargo test".into())));
        assert_eq!(p(json!({"receipt": "auto_verify", "passed": false, "command": "x"})), Some(("Auto-verify failed".into(), "x".into())));
        assert_eq!(p(json!({"receipt": "command_blocked", "category": "rm"})), Some(("Command not run".into(), "rm".into())));
        assert_eq!(
            p(json!({"receipt": "auto_status", "cycle": 3, "snapshot": {"swarms_used": 2, "max_swarms": 20, "tokens_used": 4100, "max_tokens": 50000, "elapsed_s": 45.2}})),
            Some(("Full-auto \u{b7} cycle 3".into(), "2/20 swarms \u{b7} 4.1k/50k tok \u{b7} 45s".into()))
        );
        assert_eq!(p(json!({"receipt": "auto_halt", "reason": "Objective met"})).unwrap().0, "Full-auto finished");
        assert_eq!(p(json!({"receipt": "auto_halt", "reason": "user cancelled"})).unwrap().0, "Full-auto cancelled");
        assert_eq!(p(json!({"receipt": "auto_halt", "reason": "token ceiling"})).unwrap().0, "Full-auto halted");
        assert_eq!(p(json!({"receipt": "auto_halt"})).unwrap(), ("Full-auto stopped".into(), "Budget or policy ended the run".into()));
        assert_eq!(p(json!({"receipt": "checkpoint"})), None);
    }

    #[test]
    fn placement_and_fold_labels() {
        assert!(top_level(&json!({"receipt": "pending_review"})));
        assert!(top_level(&json!({"receipt": "swarm_pending", "status": "waiting"})));
        assert!(!top_level(&json!({"receipt": "swarm_pending", "status": "running"})));
        assert!(!top_level(&json!({"receipt": "checkpoint"})));
        assert_eq!(fold_label(&[json!({"receipt": "verification", "passed": true})]), "Verification passed");
        assert_eq!(fold_label(&[json!({"receipt": "verification"}), json!({"receipt": "swarm_result"})]), "Worked");
        assert_eq!(fold_label(&[json!({"receipt": "swarm_pending", "ts": 1000}), json!({"receipt": "swarm_result", "ts": 64000})]), "Worked for 1m 3s");
        assert_eq!(fold_label(&[json!({"receipt": "checkpoint"}), json!({"receipt": "verification", "passed": true})]), "Worked");
        assert_eq!(fold_label(&[json!({"receipt": "swarm_pending", "ts": 5}), json!({"receipt": "swarm_result", "ts": 5})]), "Worked for 1s");
        assert_eq!(visible_summary("3 findings via claude (4 artifacts)"), "");
        assert_eq!(visible_summary("Fixed the bug"), "Fixed the bug");
        assert_eq!(tokens(1_500_000.0), "1.5M");
        assert_eq!(tokens(50_000.0), "50k");
    }
}
