//! The plan card under the newest turn (React `PlanCard.tsx`, `lib/composerTodos.ts`): the
//! pilot's `todos` snapshot with a header for a stale or settled plan, a phase line when there
//! are phases, a fold over long plans, a chip for each step that runs in a nested session, and
//! "Dismiss plan".
//!
//! [`model`] is pure: the host gives the inputs in [`PlanData`], and the turn latch of
//! `usePlanCardMode` stays in [`PlanLatch`].

use std::collections::{HashMap, HashSet};

use rune::{Cursor, El, Icon, Tx, col, el, icon, row, text};
use serde_json::Value;

use super::{ACCENT, EDGE, FAINT, GOOD, MUTED, PANEL, PANEL2, RISK, TXT, UI_11, UI_13, WARN, tone};
use crate::TimelineHost;
use crate::style::mn_rem;

/// `PLAN_FULL_LIST_MAX`.
pub const FULL_LIST_MAX: usize = 8;
/// `TODO_OPEN_CAP`.
pub const OPEN_CAP: usize = 5;
/// `TODO_CLOSED_CONTEXT`.
pub const CLOSED_CONTEXT: usize = 2;
/// `TODO_DESCRIPTION_MIN_OVERLAP`.
const MIN_OVERLAP: usize = 6;
const GENERIC: &[&str] =
    &["implement", "explore", "audit", "review", "architect", "worker", "swarm", "plan", "agentic", "analysis", "parallel", "wave", "coder"];

/// One nested child session (React `NestedChild`).
#[derive(Clone, Debug, Default, PartialEq, Eq, Hash)]
pub struct Child {
    pub id: String,
    /// `working`, `done`, `failed` or `stopped`.
    pub status: String,
    pub title: String,
    pub report: String,
}

/// What the host gives for the plan card of one session.
#[derive(Clone, Debug, Default, PartialEq, Hash)]
pub struct PlanData {
    /// The `todos` snapshot (`{phases: [{name, tasks: [{content, status, blocker?, session?,
    /// session_name?}]}]}`), only when it belongs to this session (React `storedSid`).
    pub snapshot: String,
    /// The version of the snapshot store (`getSessionTodosVersion`).
    pub version: u64,
    /// A turn of the session runs (`active`).
    pub active: bool,
    /// `sessionHasLiveTodoOwner(jobs, session)`.
    pub live_owner: bool,
    /// For each running job task (or a live job with no running task), the job goal and the task
    /// instruction (React `liveJobTodoLabelGroups` before its `usableTodoLabel` filter).
    pub job_labels: Vec<Vec<String>>,
    /// The nested children of the session.
    pub children: Vec<Child>,
}

/// The turn latch of `usePlanCardMode`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PlanLatch {
    pub active: bool,
    pub start_version: i64,
    pub published: bool,
}

impl PlanLatch {
    pub fn new(active: bool) -> Self {
        Self { active, start_version: -1, published: false }
    }
    /// React updates the latch when `active` changes. True when it changed.
    pub fn step(&mut self, active: bool, version: u64) -> bool {
        if self.active == active {
            return false;
        }
        *self = if active {
            PlanLatch { active, start_version: version as i64, published: false }
        } else {
            PlanLatch { active, start_version: -1, published: version as i64 > self.start_version }
        };
        true
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Mode {
    Live,
    Stale,
    Settled,
}

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct Task {
    pub content: String,
    pub status: String,
    pub blocker: String,
    pub session: String,
    pub session_name: String,
}

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct Phase {
    pub name: String,
    pub done: usize,
    pub total: usize,
    pub tasks: Vec<Task>,
}

/// What the card draws.
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct Plan {
    pub mode: Mode,
    pub header: Option<String>,
    /// A phase line shows (more than one phase).
    pub named: bool,
    pub phases: Vec<Phase>,
    pub lit: Vec<String>,
    pub total: usize,
    /// Steps the fold hides (0 when open or short).
    pub hidden: usize,
    pub folded: bool,
}

fn closed(status: &str) -> bool {
    matches!(status, "completed" | "abandoned")
}

fn phases_of(snapshot: &Value) -> Vec<(String, Vec<Task>)> {
    let s = |v: &Value, k: &str| v[k].as_str().unwrap_or("").to_owned();
    snapshot["phases"]
        .as_array()
        .map(|ps| {
            ps.iter()
                .map(|p| {
                    let tasks = p["tasks"]
                        .as_array()
                        .map(|ts| {
                            ts.iter()
                                .map(|t| Task { content: s(t, "content"), status: s(t, "status"), blocker: s(t, "blocker"), session: s(t, "session"), session_name: s(t, "session_name") })
                                .collect()
                        })
                        .unwrap_or_default();
                    (s(p, "name"), tasks)
                })
                .collect()
        })
        .unwrap_or_default()
}

/// `normalizeForTodoMatch`: lower case, each run of other than a letter or a number is one space.
pub fn normalize(value: &str) -> String {
    let mut out = String::new();
    let mut gap = false;
    for c in value.to_lowercase().chars() {
        if c.is_alphanumeric() {
            if gap && !out.is_empty() {
                out.push(' ');
            }
            gap = false;
            out.push(c);
        } else {
            gap = true;
        }
    }
    out
}

/// `isGenericTodoLabel`.
pub fn is_generic(value: &str) -> bool {
    let n = normalize(value);
    let words: Vec<&str> = n.split(' ').filter(|w| !w.is_empty() && (w.chars().count() >= 3 || w.chars().any(|c| c.is_ascii_digit()))).collect();
    words.is_empty() || words.iter().all(|w| GENERIC.contains(w))
}

fn usable(value: &str) -> bool {
    normalize(value).chars().count() >= MIN_OVERLAP && !is_generic(value)
}

/// `todoMatchScore`.
fn score(content: &str, descriptions: &[String]) -> usize {
    let target = normalize(content);
    if target.is_empty() {
        return 0;
    }
    let tl = target.chars().count();
    let mut best = 0;
    for d in descriptions.iter().filter(|d| usable(d)) {
        let cand = normalize(d);
        if target == cand {
            return best.max(tl + 1000);
        }
        if tl >= MIN_OVERLAP && cand.contains(&target) {
            best = best.max(tl);
        }
        let cl = cand.chars().count();
        if cl >= MIN_OVERLAP && target.contains(&cand) {
            best = best.max(cl);
        }
    }
    best
}

/// `litTodoContentsFromGroups` (each group: the best open step).
pub fn lit(phases: &[(String, Vec<Task>)], groups: &[Vec<String>]) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    for g in groups {
        let g: Vec<String> = g.iter().filter(|l| usable(l)).cloned().collect();
        let mut winner: Option<&Task> = None;
        let mut best = 0;
        for t in phases.iter().flat_map(|(_, ts)| ts).filter(|t| matches!(t.status.as_str(), "pending" | "in_progress")) {
            let sc = score(&t.content, &g);
            if sc == 0 {
                continue;
            }
            if sc > best || (sc == best && t.status == "in_progress" && winner.is_none_or(|w| w.status != "in_progress")) {
                winner = Some(t);
                best = sc;
            }
        }
        if let Some(w) = winner
            && !out.contains(&w.content)
        {
            out.push(w.content.clone());
        }
    }
    out
}

/// `collapseTodoTasks`: the last closed steps, then the open steps (lit first), capped.
pub fn collapse(tasks: &[Task], lit: &[String]) -> (Vec<Task>, usize) {
    let closed_tasks: Vec<&Task> = tasks.iter().filter(|t| closed(&t.status)).collect();
    let lead = &closed_tasks[closed_tasks.len().saturating_sub(CLOSED_CONTEXT)..];
    let open = tasks.iter().filter(|t| !closed(&t.status));
    let (lit_open, rest): (Vec<&Task>, Vec<&Task>) = open.partition(|t| lit.contains(&t.content));
    let items: Vec<Task> = lead.iter().copied().chain(lit_open.into_iter().chain(rest).take(OPEN_CAP)).cloned().collect();
    let hidden = tasks.len().saturating_sub(items.len());
    (items, hidden)
}

/// `usePlanCardMode` and the card body. `None`: no card.
pub fn model(d: &PlanData, latch: PlanLatch, show_all: bool) -> Option<Plan> {
    let snapshot: Value = serde_json::from_str(&d.snapshot).ok()?;
    let raw = phases_of(&snapshot);
    if !raw.iter().any(|(_, ts)| !ts.is_empty()) {
        return None;
    }
    let open = raw.iter().any(|(_, ts)| ts.iter().any(|t| matches!(t.status.as_str(), "pending" | "in_progress" | "blocked")));
    let linked: HashSet<&str> = raw.iter().flat_map(|(_, ts)| ts.iter().map(|t| t.session.as_str())).filter(|s| !s.is_empty()).collect();
    let working_child = d.children.iter().any(|c| c.status == "working" && linked.contains(c.id.as_str()));
    let mode = if d.live_owner || working_child {
        Mode::Live
    } else if d.active {
        if d.version as i64 > latch.start_version {
            Mode::Live
        } else if open {
            Mode::Stale
        } else {
            return None;
        }
    } else if open && latch.published {
        Mode::Settled
    } else {
        return None;
    };
    let done: usize = raw.iter().map(|(_, ts)| ts.iter().filter(|t| closed(&t.status)).count()).sum();
    let total: usize = raw.iter().map(|(_, ts)| ts.len()).sum();
    let header = match mode {
        Mode::Stale => Some("Plan from before your last message".to_owned()),
        Mode::Settled => Some(format!("Plan \u{b7} {done} of {total} steps done")),
        Mode::Live => None,
    };
    let lit = lit(&raw, &d.job_labels);
    let folded = !show_all && total > FULL_LIST_MAX;
    let mut hidden = 0;
    let named = raw.len() > 1;
    let phases = raw
        .into_iter()
        .map(|(name, tasks)| {
            let done = tasks.iter().filter(|t| closed(&t.status)).count();
            let total = tasks.len();
            let tasks = if folded {
                let (items, h) = collapse(&tasks, &lit);
                hidden += h;
                items
            } else {
                tasks
            };
            Phase { name, done, total, tasks }
        })
        .collect();
    Some(Plan { mode, header, named, phases, lit, total, hidden, folded })
}

/// `STATUS_WORD`.
pub fn status_word(status: &str) -> &str {
    match status {
        "pending" => "Not started",
        "in_progress" => "In progress",
        "completed" => "Done",
        "abandoned" => "Dropped",
        "blocked" => "Blocked",
        s => s,
    }
}

/// The local state of the plan card of each session: the latch and "Show all".
#[derive(Default)]
pub struct PlanState {
    /// Steps as the view reads the host data, so it lives in a cell.
    latches: std::cell::RefCell<HashMap<String, PlanLatch>>,
    show_all: HashSet<String>,
}

impl PlanState {
    /// Steps the latch of `session` with the host data. True when it changed.
    pub fn sync(&self, session: &str, d: &PlanData) -> PlanLatch {
        let mut all = self.latches.borrow_mut();
        let l = all.entry(session.to_owned()).or_insert_with(|| PlanLatch::new(d.active));
        l.step(d.active, d.version);
        *l
    }
}

static CIRCLE_CHECK: Icon = Icon { name: "lucide-circle-check", view: 24.0, body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/></g>"# };
static CIRCLE_MINUS: Icon = Icon { name: "lucide-circle-minus", view: 24.0, body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M8 12h8"/></g>"# };
static BAN: Icon = Icon { name: "lucide-ban", view: 24.0, body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4.929 4.929 19.07 19.071"/><circle cx="12" cy="12" r="10"/></g>"# };
static CIRCLE_ELLIPSIS: Icon = Icon { name: "lucide-circle-ellipsis", view: 24.0, body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M17 12h.01"/><path d="M12 12h.01"/><path d="M7 12h.01"/></g>"# };
static CIRCLE_DASHED: Icon = Icon { name: "lucide-circle-dashed", view: 24.0, body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.1 2.182a10 10 0 0 1 3.8 0"/><path d="M13.9 21.818a10 10 0 0 1-3.8 0"/><path d="M17.609 3.721a10 10 0 0 1 2.69 2.7"/><path d="M2.182 13.9a10 10 0 0 1 0-3.8"/><path d="M20.279 17.609a10 10 0 0 1-2.7 2.69"/><path d="M21.818 10.1a10 10 0 0 1 0 3.8"/><path d="M3.721 6.391a10 10 0 0 1 2.7-2.69"/><path d="M6.391 20.279a10 10 0 0 1-2.69-2.7"/></g>"# };
static X: Icon = Icon { name: "lucide-x", view: 24.0, body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></g>"# };

/// `StepMark` and `stepTone`.
fn mark<S: TimelineHost>(s: &S, status: &str, lit: bool) -> (El, &'static str) {
    let i = |g: &'static Icon, c: &str| el().size(14.0, 14.0).mt(3.0).child(icon(g, 14.0).color(tone(c, 1.0)));
    match status {
        "completed" => (i(&CIRCLE_CHECK, FAINT), FAINT),
        "abandoned" => (i(&CIRCLE_MINUS, FAINT), FAINT),
        "blocked" => (i(&BAN, WARN), MUTED),
        _ if lit => (el().mt(3.0).child(crate::receipts::spinner(14.0, tone(ACCENT, 1.0), s.reduced_motion())), TXT),
        "in_progress" => (i(&CIRCLE_ELLIPSIS, TXT), TXT),
        "pending" => (i(&CIRCLE_DASHED, FAINT), MUTED),
        _ => (i(&CIRCLE_DASHED, FAINT), FAINT),
    }
}

fn chip<S: TimelineHost>(task: &Task, child: Option<&Child>) -> El {
    let name = if task.session_name.is_empty() { task.session.clone() } else { task.session_name.clone() };
    let tip = match child {
        Some(c) if !c.report.is_empty() => format!("{}\n{}", c.title, c.report),
        _ => format!("Open {name}"),
    };
    let (dot, label) = match child.map(|c| c.status.as_str()) {
        Some("working") => (MUTED, Some("Working")),
        Some("done") => (GOOD, Some("Done")),
        Some("failed") => (RISK, Some("Failed")),
        Some("stopped") => (FAINT, Some("Stopped")),
        _ => (FAINT, None),
    };
    let id = task.session.clone();
    row()
        .key("chip")
        .role("button")
        .label(tip.clone())
        .help(tip)
        .mt(mn_rem(0.125))
        .max_w_full()
        .gap(mn_rem(0.375))
        .center_y()
        .radius(mn_rem(0.375))
        .fill(tone(PANEL, 0.45))
        .hover_fill(tone(PANEL, 0.7))
        .px(mn_rem(0.375))
        .py(mn_rem(0.125))
        .cursor(Cursor::Pointer)
        .child(el().key("dot").size(6.0, 6.0).radius(3.0).fill(tone(dot, 1.0)))
        .child(text(name).font(UI_11).color(tone(TXT, 1.0)).single_line().truncate().shrink().min_w(0.0))
        .children(label.map(|l| text(format!("\u{b7} {l}")).font(UI_11).color(tone(FAINT, 1.0)).single_line()))
        .on_press(move |s: &mut S, tx: &mut Tx| s.open_nested_session(&id, tx))
}

/// The card of `session`, or `None`.
pub fn view<S: TimelineHost>(s: &S, session: &str) -> Option<El> {
    let d = s.plan(session)?;
    let show_all = s.mn().plan.show_all.contains(session);
    let plan = model(&d, s.mn().plan.sync(session, &d), show_all)?;
    let sid = session.to_owned();
    let dismiss = row()
        .key("dismiss")
        .role("button")
        .label("Dismiss plan")
        .help("Dismiss plan")
        // `absolute right-1.5 top-1.5`.
        .pin(None, Some(6.0), Some(6.0), None)
        .padding(4.0)
        .radius(4.0)
        .hover_fill(tone(PANEL2, 0.6))
        .cursor(Cursor::Pointer)
        .hover_group_pointer()
        .group_opacity(0.0, 1.0)
        .child(icon(&X, 12.0).color(tone(FAINT, 1.0)))
        .on_press(move |s: &mut S, tx: &mut Tx| s.dismiss_plan(&sid, tx));
    let mut body = col().key("phases").w_full().gap(mn_rem(0.5));
    for (pi, ph) in plan.phases.iter().enumerate() {
        if ph.tasks.is_empty() {
            continue;
        }
        let mut steps = col().key("steps").w_full().gap(mn_rem(0.375));
        for (ti, t) in ph.tasks.iter().enumerate() {
            let is_lit = plan.lit.contains(&t.content);
            let (m, ink) = mark(s, &t.status, is_lit);
            let word = status_word(&t.status);
            let tip = if t.blocker.is_empty() { word.to_owned() } else { format!("{word}: {}", t.blocker) };
            let child = d.children.iter().find(|c| c.id == t.session);
            let words = col()
                .key("words")
                .shrink()
                .min_w(0.0)
                .child(text(t.content.clone()).font(UI_13).color(tone(ink, 1.0)).wrap_anywhere())
                .children((!t.blocker.is_empty()).then(|| text(t.blocker.clone()).font(UI_11).color(tone(FAINT, 1.0)).wrap_anywhere()))
                .children((!t.session.is_empty()).then(|| chip::<S>(t, child)));
            steps = steps.child(row().key(format!("t{ti}")).w_full().gap(mn_rem(0.5)).help(tip).child(m).child(words));
        }
        body = body.child(
            col()
                .key(format!("p{pi}"))
                .w_full()
                .children(plan.named.then(|| text(format!("{} \u{b7} {}/{}", ph.name, ph.done, ph.total)).font(UI_11).color(tone(FAINT, 1.0)).mb(mn_rem(0.25))))
                .child(steps),
        );
    }
    let toggle_sid = session.to_owned();
    let more = (plan.total > FULL_LIST_MAX).then(|| {
        let words = if plan.folded { format!("Show all {} steps ({} more)", plan.total, plan.hidden) } else { "Show fewer steps".to_owned() };
        row()
            .key("more")
            .role("button")
            .label(words.clone())
            .mt(mn_rem(0.375))
            .cursor(Cursor::Pointer)
            .hover_group_pointer()
            .child(text(words).font(UI_11).color(tone(FAINT, 1.0)).group_color(tone(TXT, 1.0)))
            .on_press(move |s: &mut S, _tx: &mut Tx| {
                let st = &mut s.mn_mut().plan;
                if !st.show_all.remove(&toggle_sid) {
                    st.show_all.insert(toggle_sid.clone());
                }
                s.mn_mut().bump();
            })
    });
    Some(
        col()
            .key("plan-card")
            .label("Plan")
            .w_full()
            .mt(mn_rem(0.5))
            .px(mn_rem(0.875))
            .py(mn_rem(0.625))
            .radius(mn_rem(0.75))
            .border(1.0, tone(EDGE, 0.6))
            .hover_group_pointer()
            .child(dismiss)
            .children(plan.header.map(|h| text(h).key("header").font(UI_11).color(tone(FAINT, 1.0)).mb(mn_rem(0.375)).pr(mn_rem(1.5))))
            .child(body)
            .children(more),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn data(tasks: Value, active: bool, version: u64) -> PlanData {
        PlanData { snapshot: json!({"phases": [{"name": "Main", "tasks": tasks}]}).to_string(), version, active, ..Default::default() }
    }

    fn task(content: &str, status: &str) -> Value {
        json!({"content": content, "status": status})
    }

    #[test]
    fn modes() {
        let open = json!([task("a", "pending")]);
        // Active turn that wrote the plan: live.
        let mut l = PlanLatch::new(false);
        l.step(true, 3);
        assert_eq!(model(&data(open.clone(), true, 4), l, false).unwrap().mode, Mode::Live);
        // Active turn, plan from before: stale with the header.
        let p = model(&data(open.clone(), true, 3), l, false).unwrap();
        assert_eq!((p.mode, p.header.as_deref()), (Mode::Stale, Some("Plan from before your last message")));
        // Active turn, old plan with no open step: no card.
        assert!(model(&data(json!([task("a", "completed")]), true, 3), l, false).is_none());
        // Turn ends after it wrote the plan: settled.
        l.step(false, 4);
        let p = model(&data(json!([task("a", "completed"), task("b", "pending")]), false, 4), l, false).unwrap();
        assert_eq!((p.mode, p.header.as_deref()), (Mode::Settled, Some("Plan \u{b7} 1 of 2 steps done")));
        // Turn ends with no new plan: no card.
        let mut l2 = PlanLatch::new(false);
        l2.step(true, 4);
        l2.step(false, 4);
        assert!(model(&data(open.clone(), false, 4), l2, false).is_none());
        // A live job owns it: live.
        let mut d = data(open, false, 4);
        d.live_owner = true;
        assert_eq!(model(&d, l2, false).unwrap().mode, Mode::Live);
        // No step: no card.
        assert!(model(&data(json!([]), true, 9), l, false).is_none());
    }

    #[test]
    fn working_linked_child_is_live() {
        let mut d = data(json!([{"content": "a", "status": "pending", "session": "c1"}]), false, 1);
        d.children = vec![Child { id: "c1".into(), status: "working".into(), ..Default::default() }];
        assert_eq!(model(&d, PlanLatch::new(false), false).unwrap().mode, Mode::Live);
        d.children[0].status = "done".into();
        assert!(model(&d, PlanLatch::new(false), false).is_none());
    }

    #[test]
    fn long_plan_folds() {
        let tasks: Vec<Value> = (0..10).map(|i| task(&format!("step {i}"), if i < 4 { "completed" } else { "pending" })).collect();
        let mut l = PlanLatch::new(false);
        l.step(true, 0);
        let p = model(&data(json!(tasks), true, 1), l, false).unwrap();
        assert!(p.folded);
        // 2 closed + 5 open shown of 10.
        assert_eq!((p.phases[0].tasks.len(), p.hidden, p.total), (7, 3, 10));
        assert_eq!(p.phases[0].tasks[0].content, "step 2");
        let p = model(&data(json!(tasks), true, 1), l, true).unwrap();
        assert_eq!((p.phases[0].tasks.len(), p.hidden, p.folded), (10, 0, false));
    }

    #[test]
    fn lit_step_leads_the_fold() {
        let tasks: Vec<Task> = (0..8).map(|i| Task { content: format!("step number {i}"), status: "pending".into(), blocker: String::new(), session: String::new(), session_name: String::new() }).collect();
        let (items, hidden) = collapse(&tasks, &["step number 7".to_owned()]);
        assert_eq!(items[0].content, "step number 7");
        assert_eq!((items.len(), hidden), (5, 3));
    }

    #[test]
    fn label_match() {
        assert_eq!(normalize("  Fix: the API_v2!! "), "fix the api v2");
        assert!(is_generic("implement"));
        assert!(is_generic("Swarm worker"));
        assert!(!is_generic("Fix login bug"));
        let phases = vec![("".to_owned(), vec![
            Task { content: "Fix login bug".into(), status: "pending".into(), blocker: String::new(), session: String::new(), session_name: String::new() },
            Task { content: "Write docs".into(), status: "pending".into(), blocker: String::new(), session: String::new(), session_name: String::new() },
        ])];
        assert_eq!(lit(&phases, &[vec!["Fix login bug in the auth flow".into()]]), vec!["Fix login bug".to_owned()]);
        assert!(lit(&phases, &[vec!["implement".into()]]).is_empty());
    }

    #[test]
    fn status_words() {
        assert_eq!(status_word("in_progress"), "In progress");
        assert_eq!(status_word("abandoned"), "Dropped");
    }
}
