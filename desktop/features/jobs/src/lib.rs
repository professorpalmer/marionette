//! The Jobs panel of the right board (React `components/SwarmPane.tsx`, which draws
//! `components/MetadataJobs.tsx`).
//!
//! The app fetches [`WANTS`] (the metadata view). The view names the stores. Zero-size
//! elements then ask for the history snapshot of each store with its older pages, a few status
//! lists of each turn (`walk`), the native history and active jobs, and the detail of each
//! expanded job with `Action::Refresh` when they mount (see [`fetches`]). A key with a
//! time bucket mounts a new element, so the reads repeat while the card is open.
//!
//! Sizes: Tailwind spacing is rem (`tokens::rem`), `text-ui-*` sizes are px. A Rune border takes
//! no layout space and a CSS border does, so each box with a border gets 1 px more padding.
//!
//! The job headers come from `POST /api/jobs/metadata/pins` (React `refreshHeaders`). The panel
//! reads the reply with `shell.posted` and keeps the headers in local state, because the next
//! POST replaces the reply. The stop control reads the reply of `POST /api/swarm/cancel` the
//! same way (see `detail::cancel`).

pub mod data;
mod after;
mod detail;
mod icons;
mod markdown;
mod native;
mod walk;

use data::{Job, Lists, Scope, View};
use icons::*;
use marionette_ui::tokens::{self, colors, mono, rem, ui};
use marionette_ui::{Action, ShellHost};
use rune::tok::TextStyle;
use rune::{Align, Anim, Color, Curve, Easing, El, Key, KeyEvent, OverlayTarget, Side, Tx, col, el, icon, row, text};
use serde_json::{Value, json};

/// The board tab id of this panel (`marionette_ui::board::TABS`).
pub const TAB: &str = "swarm";

/// The `GET` paths that this panel reads. The view gives the context of every other read.
pub const WANTS: &[&str] = &[data::VIEW];

/// The React store reads again on each change event and retries each 2000 ms
/// (`MetadataJobs.tsx` tick). This panel has no change events, so it reads at the retry rate.
pub const POLL_MS: u64 = 2000;
/// The poll while no session runs a turn: the same as `POLL_MS`.
pub const IDLE_POLL_MS: u64 = POLL_MS;

/// The seconds between two reads of the same list.
const BUCKET: f64 = 2.0;
/// React asks for headers on the tenth scheduler turn, about 8 s after the first read, and
/// reads a header again after 15 s (`headerBatch`).
const PIN_AFTER: f64 = 8.0;
const PIN_EVERY: f64 = 15.0;
/// The coverage clock ticks each 10 s (`MetadataStatus`).
const CLOCK: f64 = 10.0;

/// `JOB_SCOPE_KEY` of `jobScope.ts`: `{scope, sessionId}`, one pick for the session it was made
/// in. The `storage:` prefix keeps it on disk under the React localStorage key.
const SCOPE: &str = "storage:marionette.jobScope.v2";
// The local keys below get the session id (see [`scoped`]), except the `storage:` keys.
/// The fields of the saved preferences (`JobPreferences` of `MetadataJobs.tsx`).
const EXPANDED: &str = "expanded";
/// React keeps the last 8 expanded jobs.
const EXPANDED_MAX: usize = 8;
/// The jobs that the user opened while they ran. Such a row stays after its end until the user
/// closes it, so that the text on the screen does not go away during the read.
const WATCHED: &str = "jobs.watched";
/// The localStorage key of the preferences: `pmharness.metadata.jobs:` and the JSON of
/// `[repo, session_id]` of the view (`MetadataJobs`, `preferenceKey`).
const PREFS: &str = "pmharness.metadata.jobs";
/// The waves of workers that the user opened.
const OPEN_WAVES: &str = "jobs.open_waves";
const COVERAGE: &str = "jobs.coverage";
const FILTER: &str = "jobs.filter";
const FILTER_OPEN: &str = "jobs.filter_open";
/// The marked option of the open filter list.
const FILTER_HI: &str = "jobs.filter_hi";
/// The laid-out width of each row title (by job key), for [`css_ellipsis`].
const TITLE_W: &str = "jobs.title_w";
/// The type-ahead prefix of the select and the frame clock of its last key.
const FILTER_TYPED: &str = "jobs.filter_typed";
/// True from a press on the select until it loses focus (`focus:border-accent/60` applies on a
/// click too). Keyboard focus uses `focus_border`. A focus that Rune moves to the select by
/// itself (after a pressed link goes away) does not count.
const FILTER_FOCUS: &str = "jobs.filter_focus";
const NOTICE: &str = "jobs.notice";
/// `sort` of `MetadataJobs`: `newest` (the default) or `oldest`.
const SORT: &str = "jobs.sort";
const SORT_OPEN: &str = "jobs.sort_open";
/// The marked option of the open sort list.
const SORT_HI: &str = "jobs.sort_hi";
/// `slashMenuPrefs.ts` `KEY`: the composer keeps the expert flag there (`useSlashMenuPrefs`).
const SLASH_PREFS: &str = "storage:marionette.slashMenu.v1";
/// `{path, seq}`: the dashboard read of a click and the reply count of that path at the click.
const DASHBOARD: &str = "jobs.dashboard";
const RETRY: &str = "jobs.retry";
/// The number of presses on "Next page". Each one moves the status lists and the header batch on.
const NEXT: &str = "jobs.next";
/// The keys of the jobs that had a failed check (`stickyQuality`).
const DEGRADED: &str = "jobs.degraded";
/// The open parts of the coverage block: "Coverage" and "Sources".
const COV_MORE: &str = "jobs.cov_more";
const COV_SOURCES: &str = "jobs.cov_sources";
/// The capture key of the last source refresh (`sourceCapture.key`).
const SOURCES: &str = "jobs.sources";
/// The rows of [`data::pin_headers`] by selection key, from the pins replies.
const HEADERS: &str = "jobs.headers";
/// The frame clock (`Tx::clock`) of the last changed reply of each list path (`observedAt`).
const SEEN: &str = "jobs.seen";
/// The frame clock and the wall time when the coverage block opened (`MetadataStatus` mounts).
const COV_AT: &str = "jobs.cov_at";
/// The header turn of the last pins request.
const PIN_TURN: &str = "jobs.pin_turn";
/// The keys of the jobs whose header the app asked for.
const PIN_ASKED: &str = "jobs.pin_asked";
/// The layer of the open filter and sort lists.
const MENUS: OverlayTarget = OverlayTarget::new("marionette.jobs.menus");
/// `--shell-rail-row-height`.
const HEAD_H: f32 = 28.0;

const SORTS: &[(&str, &str)] = &[("newest", "Newest first"), ("oldest", "Oldest first")];

/// The list shows only the jobs that run. The user picks the other jobs here (owner, 2026-12-28:
/// finished, failed and cancelled jobs are visible only when chosen).
const RUNNING: &str = "active";
const FILTERS: &[(&str, &str)] = &[
    (RUNNING, "Running"),
    ("finished", "Finished"),
    ("complete", "Completed"),
    ("failed", "Failed"),
    ("cancelled", "Cancelled"),
    ("attention", "Needs attention"),
    ("untrustworthy", "Failed checks"),
    ("all", "All jobs"),
];

fn body_tracking() -> f32 {
    rem(0.0040625)
}

pub(crate) fn sans(size: f32, weight: f32, lh: f32) -> TextStyle {
    ui(size, weight).lh(lh).tracking(body_tracking())
}

/// `uppercase tracking-wider`.
pub(crate) fn wide(size: f32, weight: f32, lh: f32) -> TextStyle {
    ui(size, weight).lh(lh).tracking(size * 0.05)
}

pub(crate) fn code(size: f32, weight: f32, lh: f32) -> TextStyle {
    mono(size, weight).lh(lh)
}

/// `text-xs`: 0.75rem on a 1rem line.
pub(crate) fn xs() -> TextStyle {
    sans(rem(0.75), 400.0, rem(1.0))
}

/// `transition-colors` with `duration-fast` and the one easing curve.
pub(crate) fn fade() -> Anim {
    let [a, b, c, d] = tokens::EASE;
    Anim::new(Curve::tween(tokens::DURATION_FAST, Easing::cubic(a, b, c, d)))
}

/// `animate-spin`: one turn each second.
pub(crate) fn spin() -> rune::LoopSpec {
    rune::LoopSpec::rotation(1.0)
}

/// `key` for the active session.
pub(crate) fn scoped<S: ShellHost>(s: &S, key: &str) -> String {
    format!("{key}@{}", s.shell().active.as_deref().unwrap_or_default())
}

pub(crate) fn local<'a, S: ShellHost>(s: &'a S, key: &str) -> Option<&'a Value> {
    s.shell().local(&scoped(s, key))
}

pub(crate) fn set<S: ShellHost>(s: &mut S, key: &str, v: Value) {
    let k = scoped(s, key);
    s.act(Action::Local(k, v));
}

/// `useSlashMenuPrefs().expert`: only a stored `true` turns expert mode on (`parse`).
fn expert<S: ShellHost>(s: &S) -> bool {
    s.shell().local(SLASH_PREFS).and_then(|p| p.get("expert")) == Some(&Value::Bool(true))
}

/// The sort of the job list. React keeps it in component state, so it also applies after the
/// expert mode goes off.
fn oldest_first<S: ShellHost>(s: &S) -> bool {
    local(s, SORT).and_then(Value::as_str) == Some("oldest")
}

/// The order of two creation times (`MetadataJobs` sort): known times by the sort, an undated
/// job last, then the metadata key.
fn by_created(a: (Option<f64>, &str), b: (Option<f64>, &str), oldest: bool) -> std::cmp::Ordering {
    use std::cmp::Ordering;
    match (a.0, b.0) {
        (Some(l), Some(r)) if l != r => {
            let o = l.partial_cmp(&r).unwrap_or(Ordering::Equal);
            if oldest { o } else { o.reverse() }
        }
        (None, Some(_)) => Ordering::Greater,
        (Some(_), None) => Ordering::Less,
        _ => a.1.cmp(b.1),
    }
}

/// The `shell.local` key of the saved preferences of the view (`storage:` saves it to disk).
fn prefs_key(view: Option<&View>) -> String {
    let id = match view {
        Some(v) => json!([v.repo, v.session]),
        None => json!([null, null]),
    };
    format!("{}{PREFS}:{id}", marionette_ui::shell::STORAGE_PREFIX)
}

/// The expanded jobs of the saved preferences, cut to the React limit.
fn expanded_of(stored: Option<&Value>) -> Vec<String> {
    let all: Vec<String> = stored.and_then(|p| p.get(EXPANDED)).and_then(Value::as_array).into_iter().flatten().filter_map(Value::as_str).map(str::to_owned).collect();
    all[all.len().saturating_sub(EXPANDED_MAX)..].to_vec()
}

fn expanded_jobs<S: ShellHost>(s: &S) -> Vec<String> {
    expanded_of(s.shell().local(&prefs_key(View::read(s.shell()).as_ref())))
}

/// Saves the expanded jobs, cut to the React limit (`.slice(-8)`).
fn set_expanded<S: ShellHost>(s: &mut S, list: Vec<String>) {
    let key = prefs_key(View::read(s.shell()).as_ref());
    s.act(Action::Local(key, json!({EXPANDED: list[list.len().saturating_sub(EXPANDED_MAX)..]})));
}

fn flag<S: ShellHost>(s: &S, key: &str) -> bool {
    local(s, key).and_then(Value::as_bool).unwrap_or(false)
}

fn scope<S: ShellHost>(s: &S) -> Scope {
    scope_for(s.shell().local(SCOPE), &view_session(s))
}

/// `metadataViewSessionId`: the session of the view, else the active session.
fn view_session<S: ShellHost>(s: &S) -> String {
    View::read(s.shell()).map(|v| v.session).or_else(|| s.shell().active.clone()).unwrap_or_default().trim().to_owned()
}

/// `parseJobScopeChoice` and `jobScopeForSession`: a stored pick applies only to its session.
fn scope_for(stored: Option<&Value>, session: &str) -> Scope {
    let Some(choice) = stored else { return Scope::Session };
    let scope = choice.get("scope").and_then(Value::as_str).and_then(Scope::parse);
    let owner = choice.get("sessionId").and_then(Value::as_str).map(str::trim).filter(|v| !v.is_empty());
    match (scope, owner) {
        (Some(sc), Some(id)) if !session.is_empty() && id == session => sc,
        _ => Scope::Session,
    }
}

/// `saveJobScope`: no pick is kept without a session.
fn save_scope<S: ShellHost>(s: &mut S, scope: Scope) {
    let session = view_session(s);
    if !session.is_empty() {
        s.act(Action::Local(SCOPE.into(), json!({"scope": scope.name(), "sessionId": session})));
    }
}

fn filter<S: ShellHost>(s: &S) -> String {
    local(s, FILTER).and_then(Value::as_str).unwrap_or(RUNNING).to_owned()
}

/// The quality of a job. A job that had a failed check stays degraded (`stickyJobQuality`),
/// also when a later read has no detail of it.
fn quality<S: ShellHost>(s: &S, view: &View, job: &Job) -> &'static str {
    if was_degraded(local(s, DEGRADED), &job.key) { "degraded" } else { live_quality(s, view, job) }
}

fn was_degraded(list: Option<&Value>, key: &str) -> bool {
    list.and_then(Value::as_array).is_some_and(|l| l.iter().any(|k| k.as_str() == Some(key)))
}

/// The degraded list with the keys of `now` added, or `None` when it holds them all.
fn degraded_with(list: Option<&Value>, now: &[String]) -> Option<Value> {
    let new: Vec<&String> = now.iter().filter(|k| !was_degraded(list, k)).collect();
    if new.is_empty() {
        return None;
    }
    let mut all: Vec<Value> = list.and_then(Value::as_array).cloned().unwrap_or_default();
    all.extend(new.into_iter().map(|k| json!(k)));
    Some(json!(all))
}

/// The jobs that show with the filter "Running": each job that runs, the ended workers of a call
/// that still runs, and a job that the user watches.
fn runs_now(jobs: &[Job], job: &Job, watched: &[String]) -> bool {
    job.active() || watched.contains(&job.key) || data::wave_workers(jobs, job).iter().any(|w| w.active())
}

/// A filter that shows `job`. A local job that is stalled or unknown does not run and did not end.
fn filter_with(job: &Job) -> &'static str {
    if job.active() {
        RUNNING
    } else if job.finished() {
        "finished"
    } else {
        "all"
    }
}

/// The quality from the cached detail (`currentExpert`), else from the header.
fn live_quality<S: ShellHost>(s: &S, view: &View, job: &Job) -> &'static str {
    if let Some(e) = data::job_detail(s.shell(), view, job).as_ref().and_then(|d| d.current_expert().cloned()) {
        return data::job_quality(&e);
    }
    match header_of(s, view, job).and_then(|h| h.quality) .as_deref() {
        Some("ok") => "ok",
        Some("degraded") => "degraded",
        _ => "unverified",
    }
}

/// The pinned header of a job, from the pins replies.
fn pinned<S: ShellHost>(s: &S, job: &Job) -> Option<data::Header> {
    let key = data::selection_key(job.selection.as_ref()?);
    local(s, HEADERS)?.get(&key)?.get("header").map(data::header)
}

/// `currentHeader`: the detail header, else the pinned header. A detail header with no model
/// provenance takes the model of the pinned header.
pub(crate) fn header_of<S: ShellHost>(s: &S, view: &View, job: &Job) -> Option<data::Header> {
    let pin = pinned(s, job);
    match data::job_detail(s.shell(), view, job).and_then(|d| d.header().cloned()) {
        Some(mut h) => {
            if h.model_provenance.is_none()
                && let Some(p) = pin.as_ref().filter(|p| p.model_provenance.is_some())
            {
                h.model = p.model.clone();
                h.model_provenance = p.model_provenance.clone();
            }
            Some(h)
        }
        None => pin,
    }
}

/// The rows of the panel and their counts (React `MetadataJobs` body).
struct Model {
    view: Option<View>,
    lists: Lists,
    scope: Scope,
    filter: String,
    jobs: Vec<Job>,
    /// The jobs of the scope that ended.
    ended: usize,
    shown: Vec<Job>,
    other_only: bool,
}

fn model<S: ShellHost>(s: &S) -> Model {
    let view = View::read(s.shell());
    let lists = match view.as_ref() {
        Some(v) => data::lists(s.shell(), v),
        // With no view, a failed read is not a load that goes on.
        None if s.shell().get_error(data::VIEW).is_some() => Lists::Failed,
        None => Lists::Pending,
    };
    let jobs = match &lists {
        Lists::Ready { jobs, .. } => jobs.clone(),
        _ => Vec::new(),
    };
    let scope = scope(s);
    let session = view.as_ref().map(|v| v.session.clone()).unwrap_or_default();
    let scoped_jobs = data::scoped(&jobs, scope, &session);
    // Commands are not workers: no line of the list shows them.
    let scoped_jobs: Vec<Job> = scoped_jobs.into_iter().filter(|j| !j.native_activity()).collect();
    let expanded = expanded_jobs(s);
    let watched: Vec<String> = keys_of(s, WATCHED).into_iter().filter(|k| expanded.contains(k)).collect();
    let ended = scoped_jobs.iter().filter(|j| !runs_now(&scoped_jobs, j, &watched)).count();
    let filter = filter(s);
    let mut shown: Vec<Job> = scoped_jobs
        .iter()
        .filter(|j| match filter.as_str() {
            "all" => true,
            "finished" => j.finished(),
            "attention" => j.status == "interrupted" || if j.local { data::has(data::NATIVE_ATTENTION, &j.status) } else { matches!(j.status.as_str(), "failed" | "stalled") },
            RUNNING => runs_now(&scoped_jobs, j, &watched),
            "failed" => data::has(data::FAILED, &j.status),
            "cancelled" => j.status == "cancelled",
            "complete" => data::has(data::SUCCEEDED, &j.status),
            "untrustworthy" => view.as_ref().is_some_and(|v| quality(s, v, j) == "degraded"),
            _ => false,
        })
        .cloned()
        .collect();
    let created = |j: &Job| -> Option<f64> {
        let header = view.as_ref().and_then(|v| header_of(s, v, j)).and_then(|h| h.created_at).and_then(|t| data::parse_time(&t));
        // A native row has seconds, a header gives milliseconds.
        header.or(j.created_at.map(|t| t * 1000.0))
    };
    let oldest = oldest_first(s);
    shown.sort_by(|a, b| by_created((created(a), &a.key), (created(b), &b.key), oldest));
    let other_only = scope == Scope::Session && !jobs.is_empty() && scoped_jobs.is_empty();
    Model { view, lists, scope, filter, jobs, ended, shown, other_only }
}

/// The panel body. It fills the card below the card header.
pub fn view<S: ShellHost>(s: &S) -> El {
    let m = model(s);
    let mut panel = col()
        .key("jobs-panel")
        .w_full()
        .h_full()
        .on_pointer_move_local(|s: &mut S, _ev, tx: &mut Tx| ask_pins(s, tx.clock()))
        .child(fetches::<S>(s, &m))
        .child(header::<S>(s, &m));
    if matches!(m.lists, Lists::Failed) {
        panel = panel.child(error_banner::<S>());
    }
    if flag(s, COVERAGE) {
        panel = panel.child(coverage(s, &m));
    }
    panel = panel.child(toolbar::<S>(s, &m));
    if m.filter == "untrustworthy" {
        panel = panel.child(
            row()
                .key("jobs-untrustworthy-note")
                .role("status")
                .w_full()
                .px(rem(0.5))
                .child(text("Jobs with a failed check, whatever their status.").key("jobs-untrustworthy-note-text").font(xs()).color(colors().muted).wrap().w_full()),
        );
    }
    if m.filter == "complete" && expert(s) {
        panel = panel.child(
            row()
                .key("jobs-complete-note")
                .w_full()
                .px(rem(0.5))
                .child(text("Completed lifecycle does not establish successful verification.").key("jobs-complete-note-text").font(xs()).color(colors().muted).wrap().w_full()),
        );
    }
    if let Some(msg) = local(s, NOTICE).and_then(Value::as_str) {
        panel = panel.child(
            row()
                .key("jobs-notice")
                .role("status")
                .w_full()
                .px(rem(0.5))
                .child(text(msg.to_owned()).key("jobs-notice-text").font(sans(rem(0.875), 400.0, rem(1.25))).color(colors().muted).wrap().w_full()),
        );
    }
    let body = list::<S>(s, &m);
    panel.child(body).child_opt(filter_menu::<S>(s)).child_opt(sort_menu::<S>(s))
}

trait ChildOpt {
    fn child_opt(self, c: Option<El>) -> Self;
}

impl ChildOpt for El {
    fn child_opt(self, c: Option<El>) -> Self {
        match c {
            Some(c) => self.child(c),
            None => self,
        }
    }
}

/// `shell::OPEN_JOB` (React `harness-open-swarm-job` and its navigation effect): when the lists
/// hold exactly one job with that id, show a filter that has it, expand the job, then clear the
/// key. Otherwise the navigation stays pending with the React notice.
fn open_job<S: ShellHost>(s: &S, m: &Model) -> Option<El> {
    let target = s.shell().local(marionette_ui::shell::OPEN_JOB)?.as_str()?.to_owned();
    if target.is_empty() || !matches!(m.lists, Lists::Ready { .. }) {
        return None;
    }
    let matches: Vec<&Job> = m.jobs.iter().filter(|j| j.id == target).collect();
    let key = match matches.as_slice() {
        [one] if !one.key.is_empty() => Some(one.key.clone()),
        _ => None,
    };
    let several = matches.len() > 1;
    let filter = matches.first().map_or(RUNNING, |j| filter_with(j));
    // The scope must have the job, else its row does not show.
    let session = m.view.as_ref().map_or("", |v| v.session.as_str());
    let wider = matches.first().filter(|j| data::scoped(std::slice::from_ref(**j), m.scope, session).is_empty()).map(|j| if j.cross_project { Scope::All } else { Scope::Repo });
    let mark = format!("jobs-open-job:{target}:{}:{}", m.jobs.len(), key.as_deref().unwrap_or("-"));
    let artifact = s.shell().local(marionette_ui::shell::OPEN_JOB_ARTIFACT).and_then(Value::as_bool).unwrap_or(false);
    Some(el().key(mark).size(0.0, 0.0).on_mount(move |s: &mut S, tx: &mut Tx| {
        let Some(key) = key.clone() else {
            let msg = if several {
                "This job ID exists in several sources. Select its exact source below."
            } else {
                "Target job is not observed in this view. Navigation remains pending."
            };
            set(s, NOTICE, json!(msg));
            return;
        };
        set(s, FILTER, json!(filter));
        if let Some(scope) = wider {
            save_scope(s, scope);
        }
        let mut e = expanded_jobs(s);
        e.retain(|k| *k != key);
        e.push(key.clone());
        if e.len() > 8 {
            e.remove(0);
        }
        set_expanded(s, e);
        set(s, NOTICE, if artifact { json!("Job opened. Artifact details are in the Puppetmaster dashboard.") } else { Value::Null });
        s.act(Action::Local(marionette_ui::shell::OPEN_JOB.to_owned(), Value::Null));
        s.act(Action::Local(marionette_ui::shell::OPEN_JOB_ARTIFACT.to_owned(), Value::Null));
        // React `button.scrollIntoView({ block: "nearest" })`.
        tx.scroll_into_view_in("jobs-scroll", format!("jobs-row:{key}"));
    }))
}

fn pending_job(shell: &marionette_ui::Shell) -> bool {
    shell.local(marionette_ui::shell::OPEN_JOB).and_then(Value::as_str).is_some_and(|t| !t.is_empty())
}

/// Zero-size elements that read the lists and the details when they mount.
fn fetches<S: ShellHost>(s: &S, m: &Model) -> El {
    let mut host = el().key("jobs-fetches").size(0.0, 0.0);
    if let Some(open) = open_job::<S>(s, m) {
        host = host.child(open);
    }
    let Some(view) = &m.view else { return host };
    if let Some(due) = view.refresh_due(s.shell()).filter(|due| local(s, SOURCES).and_then(Value::as_str) != Some(due.as_str())) {
        host = host.child(el().key(format!("jobs-sources:{due}")).size(0.0, 0.0).on_mount(|s: &mut S, _tx: &mut Tx| refresh_sources(s)));
    }
    let bucket = (s.shell().now / BUCKET).floor() as i64;
    let next_page = local(s, NEXT).and_then(Value::as_u64).unwrap_or(0);
    let retry = local(s, RETRY).and_then(Value::as_u64).unwrap_or(0) + next_page;
    // The first pages, then a few status lists: a view can have 33 stores with 6 lists each.
    let mut first = view.history_paths();
    if view.local.is_some() {
        first.push(view.local_path());
    }
    let status: Vec<walk::Status> = view
        .status_paths()
        .into_iter()
        .map(|p| {
            let reply = s.shell().get(&p);
            let read = reply.is_some() || s.shell().get_error(&p).is_some();
            let busy = reply.and_then(|v| v.get("rows")).and_then(Value::as_array).is_some_and(|r| !r.is_empty());
            walk::Status { path: p, read, busy }
        })
        .collect();
    let mut paths = first.clone();
    paths.extend(walk::choose(&status, (bucket.max(0) as usize).wrapping_add(next_page as usize)));
    if view.local_active {
        paths.push(view.local_active_path());
    }
    for base in &first {
        host = older_pages::<S>(s, host, view, base);
    }
    // The reply times. The status lists count a read, the other lists count a change.
    for p in first.iter().chain(status.iter().map(|x| &x.path)) {
        let Some(reply) = s.shell().get(p) else { continue };
        let mark = if first.contains(p) { digest(reply) } else { s.shell().get_seq(p) };
        let path = p.clone();
        host = host.child(el().key(format!("jobs-seen:{p}:{mark}")).size(0.0, 0.0).on_mount(move |s: &mut S, tx: &mut Tx| {
            let now = tx.clock();
            let mut seen = local(s, SEEN).cloned().unwrap_or_else(|| json!({}));
            seen[path.as_str()] = json!(now);
            set(s, SEEN, seen);
        }));
    }
    let degraded: Vec<String> = m.jobs.iter().filter(|j| live_quality(s, view, j) == "degraded").map(|j| j.key.clone()).collect();
    if let Some(all) = degraded_with(local(s, DEGRADED), &degraded) {
        host = host.child(el().key(format!("jobs-degraded:{all}")).size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| set(s, DEGRADED, all.clone())));
    }
    let expanded = expanded_jobs(s);
    // `followCanonicalExpansion`: an expanded native row that a PM row replaced opens that row.
    if let Some(next) = data::follow_expansion(&expanded, &m.jobs) {
        let mark = format!("jobs-follow:{}", json!(next));
        host = host.child(el().key(mark).size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| set_expanded(s, next.clone())));
    }
    for job in &m.jobs {
        if expanded.contains(&job.key)
            && let Some(p) = job.selection.as_ref().and_then(|sel| view.detail_path(sel))
        {
            paths.push(p);
        }
        // A native row with a canonical PM ref reads that detail on its own cadence (the
        // hydrate effect of `MetadataInspection`).
        if expanded.contains(&job.key)
            && let Some(c) = job.canonical.as_ref()
            && let Some(p) = view.detail_path(c)
            && let Some(tick) = canonical_tick(s.shell(), &p, s.shell().now, data::listed_revision(s.shell(), view, c))
        {
            let path = p.clone();
            host = host.child(el().key(format!("jobs-canonical-fetch:{p}:{tick}:{retry}")).size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| s.act(Action::Refresh(path.clone()))));
        }
        // A native job reads its `tasks` lane, then its `routing` lane, once when its row opens
        // (`initialNativeRead`, `initialRoutingRead`). The key has no time bucket.
        if expanded.contains(&job.key) {
            for p in native::wants(s.shell(), view, job) {
                let path = p.clone();
                host = host.child(el().key(format!("jobs-native-fetch:{p}:{retry}")).size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| s.act(Action::Refresh(path.clone()))));
            }
        }
    }
    // The expert of an open detail stays for a read that misses it (`carryExpert`).
    for job in m.jobs.iter().filter(|j| expanded.contains(&j.key)) {
        for p in [job.selection.as_ref(), job.canonical.as_ref()].into_iter().flatten().filter_map(|sel| view.detail_path(sel)) {
            if let Some(all) = data::keep_expert(s.shell(), &p) {
                host = host.child(el().key(format!("jobs-expert:{p}:{}", digest(&all))).size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| s.act(Action::Local(data::EXPERTS.into(), all.clone()))));
            }
        }
    }
    for p in &paths {
        let path = p.clone();
        host = host.child(el().key(format!("jobs-fetch:{p}:{bucket}:{retry}")).size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| s.act(Action::Refresh(path.clone()))));
    }
    host = pins::<S>(s, host);
    // The dashboard reply of a click: open the board or show why it did not open.
    if let Some((path, seq)) = local(s, DASHBOARD).and_then(|d| Some((d.get("path")?.as_str()?.to_owned(), d.get("seq")?.as_u64()?)))
        && s.shell().get_seq(&path) > seq
    {
        let answer = dashboard_answer(s.shell().get(&path), s.shell().get_error(&path));
        host = host.child(el().key(format!("jobs-dashboard:{path}:{seq}")).size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| {
            set(s, DASHBOARD, Value::Null);
            match &answer {
                Ok(url) => s.act(Action::OpenUrl(url.clone())),
                Err(msg) => set(s, NOTICE, json!(msg)),
            }
        }));
    }
    host
}

/// Reads the pages of the list `base` after its first page, one at a time (see `walk`).
fn older_pages<S: ShellHost>(s: &S, mut host: El, view: &View, base: &str) -> El {
    let sh = s.shell();
    let Some(first) = sh.get(base) else { return host };
    let walk = sh.local(walk::OLDER).and_then(|o| o.get(base));
    let page = walk::cursor(walk).map(|c| View::cursor_path(base, c));
    let reply = page.as_deref().and_then(|p| sh.get(p));
    let failed = page.as_deref().is_some_and(|p| sh.get_error(p).is_some());
    let cap = if view.local.is_some() && base == view.local_path() { data::LOCAL_MAX } else { data::PM_MAX };
    if let Some(p) = page.clone()
        && reply.is_none()
        && !failed
    {
        host = host.child(el().key(format!("jobs-older:{p}")).size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| s.act(Action::Refresh(p.clone()))));
    }
    if let Some(next) = walk::next(walk, first, reply, failed, sh.now, cap) {
        let (base, session, read) = (base.to_owned(), form_session(view), page.filter(|_| reply.is_some() || failed));
        host = host.child(el().key(format!("jobs-walk:{base}:{}", digest(&next))).size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| {
            // Only the lists of this view stay.
            let mut all = s.shell().local(walk::OLDER).and_then(Value::as_object).cloned().unwrap_or_default();
            all.retain(|k, _| k.contains(&session));
            all.insert(base.clone(), next.clone());
            s.act(Action::Local(walk::OLDER.into(), Value::Object(all)));
            // Its rows are in the walk now, and its cursor does not come again.
            if let Some(page) = &read {
                s.act(Action::ForgetGet(page.clone()));
            }
        }));
    }
    host
}

/// The context of the view in each list path.
fn form_session(view: &View) -> String {
    let p = view.local_path();
    p.split_once('?').and_then(|(_, q)| q.split_once("&mode=")).map(|(c, _)| c.to_owned()).unwrap_or_default()
}

/// The words of the backend in an error text: the part after `HTTP <status>: `, else all of it.
fn error_words(err: &str) -> &str {
    err.split_once("HTTP ").and_then(|(_, r)| r.split_once(": ")).map_or(err, |(_, m)| m).trim()
}

const NO_DASHBOARD: &str = "Could not locate the Puppetmaster dashboard.";

/// The URL of a dashboard reply, or the reason that it did not open (`popOutBoard`,
/// `dashboardLocateError`). `error` is the text of a failed read.
fn dashboard_answer(reply: Option<&Value>, error: Option<&str>) -> Result<String, String> {
    let words = |v: &Value| {
        let t = |k: &str| v.get(k).and_then(Value::as_str).map(str::trim).filter(|t| !t.is_empty());
        let base = t("detail").or_else(|| t("error"))?;
        Some(t("stderr").map_or_else(|| base.to_owned(), |e| format!("{base}: {}", e.chars().take(280).collect::<String>())))
    };
    if let Some(e) = error {
        let text = Some(error_words(e)).filter(|e| !e.is_empty()).unwrap_or(NO_DASHBOARD);
        return Err(serde_json::from_str::<Value>(text).ok().as_ref().and_then(words).unwrap_or_else(|| text.to_owned()));
    }
    let Some(v) = reply else { return Err(NO_DASHBOARD.into()) };
    let url = v.get("url").or_else(|| v.get("embed_url")).and_then(Value::as_str).unwrap_or_default();
    if v.get("ok").and_then(Value::as_bool) == Some(true) && !url.is_empty() {
        return Ok(url.to_owned());
    }
    Err(words(v).unwrap_or_else(|| NO_DASHBOARD.into()))
}

/// React reads a canonical detail again each 4 s while it is live.
const CANONICAL_EVERY: f64 = 4.0;

/// The read bucket of the canonical detail at `path`, or `None` when no read is due: a fresh
/// detail with a terminal lifecycle is not read again, unless the listed row (`listed`
/// revision) is newer than the detail (`listedRevision > hydrated`).
fn canonical_tick(shell: &marionette_ui::Shell, path: &str, now: f64, listed: Option<i64>) -> Option<i64> {
    let due = match shell.get(path) {
        None => true,
        Some(d) => {
            let rev = |lane: &str| d.get(lane).and_then(|l| l.get("page")).and_then(|p| p.get("revision")).and_then(Value::as_i64).unwrap_or(0);
            let hydrated = rev("tasks").min(rev("artifacts"));
            listed.is_some_and(|l| l > hydrated)
                || shell.get_error(path).is_some()
                || d.get("lifecycle").and_then(Value::as_str).is_none_or(|l| !data::has(data::TERMINAL, l))
        }
    };
    due.then(|| (now / CANONICAL_EVERY).floor() as i64)
}

/// A short digest of a reply. A changed reply mounts a new element.
fn digest(v: &Value) -> u64 {
    use std::hash::{Hash, Hasher};
    let mut h = std::collections::hash_map::DefaultHasher::new();
    v.to_string().hash(&mut h);
    h.finish()
}

/// The observation times of the history lists (`observedAt`), or of the status lists when the
/// view has no history.
fn seen_times<S: ShellHost>(s: &S) -> Vec<f64> {
    let (Some(seen), Some(view)) = (local(s, SEEN).and_then(Value::as_object), View::read(s.shell())) else { return Vec::new() };
    // The lists of an older view get no more reads.
    let current = form_session(&view);
    let times = |status: bool| -> Vec<f64> { seen.iter().filter(|(k, _)| k.contains(&current) && k.contains("&status=") == status).filter_map(|(_, v)| v.as_f64()).collect() };
    let first = times(false);
    if first.is_empty() { times(true) } else { first }
}

/// The header lane (`refreshHeaders`): ask for the headers of up to 8 PM jobs, and keep each
/// header of the reply in local state.
///
/// React asks first about 8 s after the first read, then each 15 s. The view sees only the
/// wall time, so an element that mounts for each read bucket runs the check with the frame
/// clock. A scripted snapshot moves the frame clock faster than the wall clock, so a pointer
/// move over the panel runs the same check (see [`view`]).
fn pins<S: ShellHost>(s: &S, mut host: El) -> El {
    let bucket = (s.shell().now / BUCKET).floor() as i64;
    host = host.child(el().key(format!("jobs-pins:{bucket}")).size(0.0, 0.0).on_mount(|s: &mut S, tx: &mut Tx| ask_pins(s, tx.clock())));
    if let Some(Ok(reply)) = s.shell().posted(data::PINS) {
        host = host.child(el().key(format!("jobs-pins-reply:{}", digest(reply))).size(0.0, 0.0).on_mount(|s: &mut S, _tx: &mut Tx| take_pins(s)));
    }
    host
}

/// Keeps the headers of the last pins reply. A reply counts one time: each header has the time of
/// its reply, so a second look stored a new time, which woke the app for the next look, and so on.
fn take_pins<S: ShellHost>(s: &mut S) {
    let Some(Ok(reply)) = s.shell().posted(data::PINS) else { return };
    let found = data::pin_headers(reply, s.shell().now);
    s.act(Action::ForgetPost(data::PINS.into()));
    if found.is_empty() {
        return;
    }
    let mut all = local(s, HEADERS).cloned().filter(Value::is_object).unwrap_or_else(|| json!({}));
    for (k, h) in &found {
        all[k.as_str()] = h.clone();
    }
    if local(s, HEADERS) != Some(&all) {
        set(s, HEADERS, all);
    }
}

/// The number of workers and swarms that run, for the live dot (`metadataActivity(..).count`): the
/// same rows as the tracker.
pub fn live<S: ShellHost>(s: &S) -> usize {
    let Some(view) = View::read(s.shell()) else { return 0 };
    let Lists::Ready { jobs, .. } = data::lists(s.shell(), &view) else { return 0 };
    jobs.iter().filter(|j| j.active() && j.tracker() && !j.native_activity()).count()
}

/// The details that the tracker shows when its card opens: the open rows, and the jobs that run.
/// The app reads them while the card is shut, so the card opens with its data.
pub fn warm_details<S: ShellHost>(s: &S) -> Vec<String> {
    let Some(view) = View::read(s.shell()) else { return Vec::new() };
    let Lists::Ready { jobs, .. } = data::lists(s.shell(), &view) else { return Vec::new() };
    let open = expanded_jobs(s);
    let mut out: Vec<String> = Vec::new();
    for job in jobs.iter().filter(|j| !j.native_activity() && (j.active() || open.contains(&j.key))) {
        if let Some(p) = job.pm_selection().and_then(|sel| view.detail_path(sel))
            && (job.active() || s.shell().get(&p).is_none())
        {
            out.push(p);
        }
        out.extend(native::wants(s.shell(), &view, job).into_iter().filter(|p| s.shell().get(p).is_none()));
        if out.len() >= WARM_MAX {
            break;
        }
    }
    out
}

/// The most details of one warm read.
const WARM_MAX: usize = 8;

/// The headers while the card is shut: keeps the last reply and asks for the next one.
pub fn warm_pins<S: ShellHost>(s: &mut S) {
    take_pins(s);
    ask_new_pins(s);
}

/// Asks for the headers of up to 8 jobs that have none yet. True when it asked.
fn ask_new_pins<S: ShellHost>(s: &mut S) -> bool {
    if s.shell().is_posting(data::PINS) {
        return false;
    }
    let Some(view) = View::read(s.shell()) else { return false };
    let Lists::Ready { jobs, .. } = data::lists(s.shell(), &view) else { return false };
    let mut asked = keys_of(s, PIN_ASKED);
    let new: Vec<&Job> = jobs.iter().filter(|j| !j.local && j.selection.is_some() && !asked.contains(&j.key)).take(8).collect();
    if new.is_empty() {
        return false;
    }
    asked.extend(new.iter().map(|j| j.key.clone()));
    let mut body = view.post_context();
    body["selections"] = new.iter().filter_map(|j| j.selection.clone()).collect();
    set(s, PIN_ASKED, json!(asked));
    s.act(Action::Post { path: data::PINS.into(), body });
    true
}

/// Posts the pins request when a header turn is due on the frame clock `clock`.
fn ask_pins<S: ShellHost>(s: &mut S, clock: f64) {
    if ask_new_pins(s) {
        return;
    }
    let first = seen_times(s).into_iter().fold(f64::INFINITY, f64::min);
    if !first.is_finite() || clock < first + PIN_AFTER || s.shell().is_posting(data::PINS) {
        return;
    }
    let turn = ((clock - first - PIN_AFTER) / PIN_EVERY).floor() as i64 + 1;
    let retry = local(s, RETRY).and_then(Value::as_i64).unwrap_or(0);
    let next = local(s, NEXT).and_then(Value::as_i64).unwrap_or(0);
    let mark = json!([turn, retry, next]);
    if local(s, PIN_TURN) == Some(&mark) {
        return;
    }
    let Some(view) = View::read(s.shell()) else { return };
    let jobs = match data::lists(s.shell(), &view) {
        Lists::Ready { jobs, .. } => jobs,
        _ => return,
    };
    let all: Vec<Value> = jobs.iter().filter(|j| !j.local).filter_map(|j| j.selection.clone()).collect();
    let selections = walk::batch(&all, turn.saturating_add(next));
    if selections.is_empty() {
        return;
    }
    let mut body = view.post_context();
    body["selections"] = json!(selections);
    set(s, PIN_TURN, mark);
    s.act(Action::Post { path: data::PINS.into(), body });
}

/// `popOutBoard`: ask the backend for the dashboard of `job`. This read starts the dashboard
/// server, so it runs only on a click.
pub(crate) fn open_dashboard<S: ShellHost>(s: &mut S, job: &Job) {
    let repo = View::read(s.shell()).map(|v| v.repo).unwrap_or_default();
    let path = data::dashboard_path(job, &repo);
    set(s, NOTICE, Value::Null);
    // Only a reply after this click counts: the last reply of this path can still be here.
    let seq = s.shell().get_seq(&path);
    set(s, DASHBOARD, json!({"path": path, "seq": seq}));
    s.act(Action::Refresh(path));
}

/// The header row: Network icon, "Swarm Tracker", the count of the jobs that run and the coverage button.
fn header<S: ShellHost>(s: &S, m: &Model) -> El {
    let c = colors();
    let running = m.shown.iter().filter(|j| j.active()).count();
    let mut glyph = el().key("jobs-network").size(11.0, 11.0).child(icon(&NETWORK, 11.0).key("jobs-network-icon").color(if running > 0 { c.accent } else { c.faint.alpha(0.7) }));
    if running > 0 {
        glyph = glyph.child(el().key("jobs-network-dot").size(rem(0.375), rem(0.375)).radius(rem(0.375)).fill(c.accent).absolute(11.0 - rem(0.375) + rem(0.125), -rem(0.125)).cycle(detail::PULSE));
    }
    let title = row()
        .key("jobs-title")
        .gap(rem(0.375))
        .center_y()
        .child(glyph)
        .child(text("SWARM TRACKER").key("jobs-title-text").font(ui(10.0, 500.0).lh(15.0)).color(c.faint).single_line());
    let mut right = row().key("jobs-head-right").gap(rem(0.625)).center_y();
    if running > 0 {
        right = right.child(
            row()
                .key("jobs-running")
                .gap(rem(0.25))
                .center_y()
                .child(icon(&LOADER, 10.0).key("jobs-running-icon").color(c.accent).looping(spin()))
                .child(text(format!("{running} running")).key("jobs-running-text").font(sans(10.0, 400.0, 15.0)).color(c.accent).single_line()),
        );
    }
    let open = flag(s, COVERAGE);
    right = right.child(
        el().key("jobs-coverage-btn")
            .role("button")
            .label("Coverage details")
            .help_delay(detail::HELP_DELAY_S)
            .help("Coverage details")
            .focusable(true)
            .cursor(rune::Cursor::Pointer)
            .padding(rem(0.125))
            .radius(rem(0.25))
            .hover_group_pointer()
            .on_press(move |s: &mut S, tx: &mut Tx| {
                if !open {
                    let at = json!({"clock": tx.clock(), "wall": s.shell().now});
                    set(s, COV_AT, at);
                }
                set(s, COVERAGE, json!(!open));
            })
            .child(icon(&INFO, 11.0).key("jobs-coverage-icon").color(if open { c.txt } else { c.faint.alpha(0.7) }).group_color(if open { c.txt } else { c.muted })),
    );
    col()
        .key("jobs-head")
        .w_full()
        .h(HEAD_H)
        .child(row().key("jobs-head-row").w_full().grow(1.0).px(rem(0.5)).center_y().justify_between().child(title).child(right))
        .child(el().key("jobs-head-border").w_full().h(1.0).fill(marionette_ui::tokens::panel_border()))
}

/// `Job updates stopped. Retry`.
fn error_banner<S: ShellHost>() -> El {
    let c = colors();
    let retry = col()
        .key("jobs-error-retry")
        .role("button")
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .on_press(|s: &mut S, _tx: &mut Tx| retry(s))
        .child(text("Retry").key("jobs-error-retry-text").font(xs()).color(c.risk).group_color(c.txt).single_line())
        .child(el().key("jobs-error-retry-line").w_full().h(1.0).mt(-2.0).fill(c.risk));
    row()
        .key("jobs-error")
        .role("alert")
        .w_full()
        .px(rem(0.5))
        .py(rem(0.25))
        .child(text("Job updates stopped. ").key("jobs-error-text").font(xs()).color(c.risk).single_line())
        .child(retry)
}

/// `refreshView`: asks the backend to find the job stores of the view, unless it is busy with
/// that. After the post works, the host reads the view again.
fn refresh_sources<S: ShellHost>(s: &mut S) {
    let Some(view) = data::View::read(s.shell()) else { return };
    if view.refreshing || s.shell().is_posting(data::REFRESH) {
        return;
    }
    let due = view.refresh_due(s.shell()).unwrap_or_else(|| view.capture_key());
    set(s, SOURCES, json!(due));
    s.act(Action::Post { path: data::REFRESH.into(), body: json!({"view_generation": view.generation}) });
}

fn retry<S: ShellHost>(s: &mut S) {
    let n = local(s, RETRY).and_then(Value::as_u64).unwrap_or(0) + 1;
    set(s, RETRY, json!(n));
    s.act(Action::Refresh(data::VIEW.into()));
}

/// "Next page" (`store.advance`): the older pages, the status lists and the headers move on.
fn next_page<S: ShellHost>(s: &mut S) {
    let n = local(s, NEXT).and_then(Value::as_u64).unwrap_or(0) + 1;
    set(s, NEXT, json!(n));
    let older = walk::again(s.shell().local(walk::OLDER));
    s.act(Action::Local(walk::OLDER.into(), older));
}

/// The lines of `SessionWorkerUsage` before its last one.
fn usage_lines(u: &data::Usage) -> Vec<String> {
    let data::Usage::Complete { jobs, workers, tokens, cost, measured, estimated, routing, cache, compaction } = u else {
        let data::Usage::Partial(why) = u else { return Vec::new() };
        return vec!["Session PM workers · partial coverage".into(), format!("{why}. Headers retry automatically.")];
    };
    let tokens = tokens.map_or_else(|| "Tokens unknown".to_owned(), |t| format!("{} tokens", data::grouped(t)));
    let cost = cost.map_or_else(|| "Cost unknown".to_owned(), data::dollars);
    let mut out = vec!["Session PM workers · complete known-store coverage".into(), format!("{jobs} jobs · {workers} workers · {tokens} · {cost}")];
    let spent: Vec<String> = [("Measured", measured), ("Estimated", estimated)].into_iter().filter_map(|(w, v)| v.map(|v| format!("{w} {}", data::dollars(v)))).collect();
    if !spent.is_empty() {
        out.push(spent.join(" "));
    }
    out.extend([("routing", routing), ("cache", cache), ("compaction", compaction)].into_iter().filter_map(|(w, v)| v.map(|v| format!("Estimated {w} savings {}", data::dollars(v)))));
    out
}

/// The state and the missing parts of one list, as `MetadataStatus` names them.
fn list_state(shell: &marionette_ui::Shell, path: &str) -> (String, String) {
    if let Some(e) = shell.get_error(path) {
        return ("unavailable".into(), error_words(e).replace('_', " "));
    }
    let Some(v) = shell.get(path) else { return ("ready".into(), String::new()) };
    let walk = shell.local(walk::OLDER).and_then(|o| o.get(path));
    let outcome = v.pointer("/page/outcome").and_then(Value::as_str).unwrap_or("unavailable");
    let state = if walk::complete(v, walk) { "complete" } else { outcome };
    let missing: Vec<&str> = v.get("missing").and_then(Value::as_array).into_iter().flatten().filter_map(Value::as_str).collect();
    (state.to_owned(), missing.join(", ").replace('_', " "))
}

/// The coverage block: `MetadataStatus` (`px-2 py-1 text-ui-10`), `SessionWorkerUsage` and the
/// sort note (`px-2 text-xs`), in a `py-1 border-b` box.
fn coverage<S: ShellHost>(s: &S, m: &Model) -> El {
    let c = colors();
    let active = m.jobs.iter().filter(|j| j.active()).count();
    let line = |key: &'static str, t: String, color: Color| row().key(key).w_full().px(rem(0.5)).child(text(t).key(format!("{key}-text")).font(xs()).color(color).wrap().w_full());
    // The clock of `MetadataStatus` starts when the block opens and ticks each 10 s.
    let at = local(s, COV_AT);
    let wall = s.shell().now;
    let opened = at.and_then(|v| v.get("clock")).and_then(Value::as_f64).unwrap_or(f64::NAN);
    let opened_wall = at.and_then(|v| v.get("wall")).and_then(Value::as_f64).unwrap_or(wall);
    let clock = opened + ((wall - opened_wall) / CLOCK).floor().max(0.0) * CLOCK;
    let oldest = seen_times(s).into_iter().fold(f64::INFINITY, f64::min);
    let age = if oldest.is_finite() && clock.is_finite() { format!(" · Oldest observation {}s ago", (clock - oldest).floor().max(0.0) as i64) } else { String::new() };
    // With no active job the line is for a screen reader only (`sr-only`).
    let status = if active > 0 { format!("At least {active} active jobs; coverage incomplete{age}") } else { format!("Job activity unknown; coverage incomplete{age}") };
    let ten = sans(10.0, 400.0, rem(1.0));
    let mut buttons = row().key("jobs-cov-buttons").w_full().gap(rem(0.25));
    for (i, label) in ["Retry updates", "Next page", "Refresh sources"].into_iter().enumerate() {
        buttons = buttons.child(
            row()
                .key(format!("jobs-cov-btn-{i}"))
                .role("button")
                .focusable(true)
                .focus_ring(2.0, -2.0, c.accent)
                .cursor(rune::Cursor::Pointer)
                .px(rem(0.375))
                .py(rem(0.125))
                .hover_group_pointer()
                .on_press(move |s: &mut S, _tx: &mut Tx| match i {
                    0 => retry(s),
                    1 => next_page(s),
                    _ => refresh_sources(s),
                })
                .child(text(label).key("jobs-cov-btn-text").font(sans(10.5, 400.0, rem(1.0))).color(c.muted).group_color(c.txt).single_line()),
        );
    }
    let more = flag(s, COV_MORE);
    let summary = row()
        .key("jobs-cov-summary")
        .role("button")
        .expanded(more)
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .on_press(move |s: &mut S, _tx: &mut Tx| set(s, COV_MORE, json!(!more)))
        .w_full()
        // The `<details>` marker of Chromium: about 5.5 by 6.5 px of ink, its text 1 px lower and
        // closer than a 0.25rem gap (measured on the React crop).
        .mt(rem(0.125) + 1.0)
        .gap(1.5)
        .center_y()
        .child(icon(if more { &DISCLOSURE_OPEN } else { &DISCLOSURE_FLUSH }, 7.75).key("jobs-cov-tri").color(c.faint))
        .child(text("Coverage").key("jobs-cov-summary-text").font(ten).color(c.faint).single_line());
    let mut status_box = col().key("jobs-cov-status").role("status").label(status.clone()).w_full().px(rem(0.5)).py(rem(0.25));
    if active > 0 {
        status_box = status_box.child(text(status).key("jobs-cov-status-text").font(ten).color(c.accent).wrap().w_full());
    }
    status_box = status_box.child(buttons).child(summary);
    if more {
        status_box = status_box.child(coverage_more(s, m, clock));
    }
    let usage = m.view.as_ref().map_or(data::Usage::Partial("Source enumeration incomplete"), |v| data::session_usage(s.shell(), v, local(s, HEADERS)));
    let mut lines = col().key("jobs-cov-usage").w_full();
    for (i, t) in usage_lines(&usage).into_iter().enumerate() {
        lines = lines.child(row().key(format!("jobs-cov-usage-{i}")).w_full().px(rem(0.5)).child(text(t).key("jobs-cov-usage-text").font(xs()).color(c.muted).wrap().w_full()));
    }
    col()
        .key("jobs-coverage")
        .w_full()
        .pt(rem(0.25))
        .fill(c.panel2.alpha(0.1))
        .child(status_box)
        .child(lines)
        .child(line("jobs-cov-excluded", "Native, pilot and legacy unowned usage excluded. Known session membership and current worker headers only.".into(), c.muted))
        .child(line(
            "jobs-cov-sort",
            "Sorting and filters apply only to observed jobs; history coverage is incomplete. Known creation times are ordered within each lifecycle group; undated jobs remain last.".into(),
            c.muted,
        ))
        .child(el().key("jobs-cov-border").w_full().h(1.0).mt(rem(0.25)).fill(marionette_ui::tokens::panel_border()))
}

/// The open "Coverage" part of `MetadataStatus`: what the lists can miss, the native lanes and
/// the state of each source list.
fn coverage_more<S: ShellHost>(s: &S, m: &Model, clock: f64) -> El {
    let c = colors();
    let ten = sans(10.0, 400.0, rem(1.0));
    let sh = s.shell();
    let mut lines = vec!["Only observed jobs are shown. Older and undiscovered work may be missing. Native spend is shown only when reported with provenance. Observations do not authorize totals.".to_owned()];
    if matches!(m.lists, Lists::Ready { limited: true, .. }) {
        lines.push(format!("Display window limited to {} observations, with up to {} native jobs.", data::PM_MAX, data::LOCAL_MAX));
    }
    if let Some(v) = &m.view {
        for (name, path) in [("active", v.local_active_path()), ("history", v.local_path())] {
            let (state, missing) = list_state(sh, &path);
            lines.push(format!("Native {name}: {state} · {missing}"));
        }
    }
    let mut out = col().key("jobs-cov-more").w_full();
    for (i, t) in lines.into_iter().enumerate() {
        out = out.child(text(t).key(format!("jobs-cov-more-{i}")).font(ten).color(c.muted).wrap().w_full());
    }
    let open = flag(s, COV_SOURCES);
    out = out.child(
        row()
            .key("jobs-cov-sources")
            .role("button")
            .expanded(open)
            .focusable(true)
            .cursor(rune::Cursor::Pointer)
            .w_full()
            .gap(1.5)
            .center_y()
            .on_press(move |s: &mut S, _tx: &mut Tx| set(s, COV_SOURCES, json!(!open)))
            .child(icon(if open { &DISCLOSURE_OPEN } else { &DISCLOSURE_FLUSH }, 7.75).key("jobs-cov-sources-tri").color(c.muted))
            .child(text("Sources").key("jobs-cov-sources-text").font(ten).color(c.muted).single_line()),
    );
    let Some(v) = m.view.as_ref().filter(|_| open) else { return out };
    let seen = local(s, SEEN);
    for src in &v.sources {
        let history = (!src.cross_project).then(|| (v.list_path(src), "history"));
        let active = data::PM_ACTIVE.iter().filter(|_| src.available).map(|st| (v.status_path(src, st), *st));
        for (path, what) in history.into_iter().chain(active) {
            let at = seen.and_then(|o| o.get(&path)).and_then(Value::as_f64).filter(|_| clock.is_finite());
            let age = at.map_or_else(|| "not observed".to_owned(), |t| format!("{}s ago", (clock - t).floor().max(0.0) as i64));
            let words = format!("{} / {}: {} {what} · {age}", src.source, src.state_id, list_state(sh, &path).0);
            out = out.child(text(words).key(format!("jobs-cov-source:{path}")).font(ten).color(c.muted).wrap_anywhere().w_full());
        }
    }
    out
}

/// The scope switch and the filter select.
fn toolbar<S: ShellHost>(s: &S, m: &Model) -> El {
    let c = colors();
    let h = rem(1.5);
    // `overflow-hidden`: in a narrow card each `flex-1` button keeps its text width and the
    // row clips them.
    let mut seg = row().key("jobs-scope").grow(1.0).min_w(0.0).h(h).padding(1.0).radius(rem(0.25)).border(1.0, c.edge).clip_x();
    for (sc, label, aria) in [(Scope::Session, "Session", "This session"), (Scope::Repo, "Repo", "This repo"), (Scope::All, "All", "All projects")] {
        let on = m.scope == sc;
        let mut b = row()
            .key(format!("jobs-scope-{}", sc.name()))
            .role("button")
            .label(aria)
            .focusable(true)
            .cursor(rune::Cursor::Pointer)
            .grow(1.0)
            .h_full()
            .center()
            .fill(if on { c.accent.alpha(0.15) } else { c.panel2.alpha(0.4) })
            .hover_group_pointer()
            .on_press(move |s: &mut S, _tx: &mut Tx| save_scope(s, sc))
            .child(text(label).key("jobs-scope-text").font(sans(10.0, 400.0, 15.0)).color(if on { c.txt } else { c.muted }).group_color(c.txt).single_line());
        b = match sc {
            Scope::Session => b.corners([rem(0.25) - 1.0, 0.0, 0.0, rem(0.25) - 1.0]),
            Scope::All => b.corners([0.0, rem(0.25) - 1.0, rem(0.25) - 1.0, 0.0]),
            Scope::Repo => b,
        };
        seg = seg.child(b);
    }
    let label = FILTERS.iter().find(|(k, _)| *k == m.filter).map_or("Running", |(_, l)| l);
    let open = flag(s, FILTER_OPEN);
    let select = row()
        .key("jobs-filter")
        .role("button")
        .label("Filter jobs")
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .w(rem(7.0))
        .h(h)
        .pl(rem(0.375) + 1.0)
        .pr(1.4)
        .center_y()
        .justify_between()
        .radius(rem(0.25))
        .fill(c.panel2.alpha(0.4))
        .border(1.0, if open || flag(s, FILTER_FOCUS) { c.accent.alpha(0.6) } else { c.edge })
        .focus_border(c.accent.alpha(0.6))
        .on_focus_change(|s: &mut S, focused: bool, _tx: &mut Tx| {
            if !focused {
                set(s, FILTER_FOCUS, json!(false));
            }
        })
        .no_focus_ring()
        .on_press(move |s: &mut S, _tx: &mut Tx| {
            let at = FILTERS.iter().position(|(k, _)| *k == filter(s)).unwrap_or(0);
            set(s, FILTER_HI, json!(at));
            set(s, FILTER_OPEN, json!(!open));
            set(s, FILTER_FOCUS, json!(true));
            set(s, SORT_OPEN, json!(false));
        })
        .on_key(|s: &mut S, k: &KeyEvent, tx: &mut Tx| filter_key(s, k, tx.clock()))
        .child(text(label).key("jobs-filter-text").font(sans(10.0, 400.0, 15.0)).color(c.muted).single_line().truncate().min_w(0.0).shrink())
        // The native select arrow: about 8.75 px wide, its right end 4 px from the border.
        .child(icon(&SELECT_ARROW, 14.5).key("jobs-filter-chevron").color(c.muted));
    col()
        .key("jobs-toolbar")
        .w_full()
        .fill(c.panel2.alpha(0.1))
        .child(row().key("jobs-toolbar-row").w_full().px(rem(0.5)).py(rem(0.25)).gap(rem(0.25)).center_y().child(seg).child(select).child_opt(expert(s).then(|| sort_select::<S>(s))))
        .child(el().key("jobs-toolbar-border").w_full().h(1.0).fill(marionette_ui::tokens::panel_border()))
}

/// The keys of the select, as in the native menu: Up and Down move the mark, Enter picks the
/// marked option, Escape closes the list. With the list closed, Up and Down open it.
fn filter_key<S: ShellHost>(s: &mut S, k: &KeyEvent, now: f64) -> bool {
    let open = flag(s, FILTER_OPEN);
    let at = local(s, FILTER_HI).and_then(Value::as_u64).unwrap_or(0) as usize;
    if let Key::Text(t) = &k.key
        && !(k.mods.cmd || k.mods.ctrl || k.mods.alt || k.mods.logo)
        && !t.trim().is_empty()
    {
        for ch in t.chars() {
            type_ahead(s, ch, now, open);
        }
        return true;
    }
    match k.key {
        Key::Up | Key::Down if !open => {
            let at = FILTERS.iter().position(|(k, _)| *k == filter(s)).unwrap_or(0);
            set(s, FILTER_HI, json!(at));
            set(s, FILTER_OPEN, json!(true));
        }
        Key::Down => set(s, FILTER_HI, json!((at + 1).min(FILTERS.len() - 1))),
        Key::Up => set(s, FILTER_HI, json!(at.saturating_sub(1))),
        Key::Enter if open => pick_filter(s, FILTERS[at.min(FILTERS.len() - 1)].0),
        Key::Escape if open => set(s, FILTER_OPEN, json!(false)),
        _ => return false,
    }
    true
}

/// Chromium's type-ahead on a `<select>`: keys typed within 1 s join one prefix. A prefix of one
/// letter (or the same letter again) moves to the next option that starts with it, after the
/// current one. A longer prefix picks the first option from the current one that starts with it.
/// A closed select changes its value at once (React `onChange`). An open list moves its mark.
fn type_ahead<S: ShellHost>(s: &mut S, ch: char, now: f64, open: bool) {
    let prev = local(s, FILTER_TYPED).cloned().unwrap_or(Value::Null);
    let fresh = prev.get("at").and_then(Value::as_f64).is_none_or(|at| !(0.0..1.0).contains(&(now - at)));
    let mut buf = if fresh { String::new() } else { prev.get("text").and_then(Value::as_str).unwrap_or_default().to_owned() };
    buf.extend(ch.to_lowercase());
    set(s, FILTER_TYPED, json!({"text": buf, "at": now}));
    let cur = if open {
        local(s, FILTER_HI).and_then(Value::as_u64).unwrap_or(0) as usize
    } else {
        FILTERS.iter().position(|(k, _)| *k == filter(s)).unwrap_or(0)
    };
    let first = buf.chars().next().unwrap_or(ch);
    let (prefix, start) = if buf.chars().all(|c| c == first) { (first.to_string(), cur + 1) } else { (buf.clone(), cur) };
    let n = FILTERS.len();
    let hit = (0..n).map(|i| (start + i) % n).find(|&i| FILTERS[i].1.to_lowercase().starts_with(&prefix));
    let Some(i) = hit else { return };
    if open {
        set(s, FILTER_HI, json!(i));
    } else if i != cur {
        pick_filter(s, FILTERS[i].0);
    }
}

fn pick_filter<S: ShellHost>(s: &mut S, key: &str) {
    set(s, FILTER, json!(key));
    set(s, FILTER_OPEN, json!(false));
}

/// The open filter list. React uses a native `<select>`, so the list has no React reference.
fn filter_menu<S: ShellHost>(s: &S) -> Option<El> {
    if !flag(s, FILTER_OPEN) {
        return None;
    }
    let c = colors();
    let mut menu = col().key("jobs-filter-menu").role("listbox").w(rem(7.0) + 20.0).py(rem(0.25)).radius(rem(0.375)).fill(c.panel).border(1.0, c.edge).shadow_outside();
    let hi = local(s, FILTER_HI).and_then(Value::as_u64).unwrap_or(0) as usize;
    for (i, (k, label)) in FILTERS.iter().enumerate() {
        let on = i == hi;
        let key = *k;
        menu = menu.child(
            row()
                .key(format!("jobs-filter-{k}"))
                .role("option")
                .cursor(rune::Cursor::Pointer)
                .w_full()
                .px(rem(0.5))
                .py(rem(0.125))
                .fill(if on { c.accent.alpha(0.15) } else { Color::TRANSPARENT })
                .hover_fill(c.panel2)
                .on_press(move |s: &mut S, _tx: &mut Tx| pick_filter(s, key))
                .child(text(*label).key("jobs-filter-option").font(sans(10.0, 400.0, 15.0)).color(if on { c.txt } else { c.muted }).single_line()),
        );
    }
    Some(menu_layer::<S>("jobs-filter", FILTER_OPEN, menu))
}

/// The open list `menu` below its select. A press outside the list closes it.
fn menu_layer<S: ShellHost>(select: &'static str, open_key: &'static str, menu: El) -> El {
    let scrim = el()
        .key(format!("{select}-scrim"))
        .anchored_backdrop(select)
        .w_full()
        .h_full()
        .focusable(false)
        .hover_passes_below()
        .press_focuses_below()
        .a11y_hidden()
        .on_press(move |s: &mut S, _tx: &mut Tx| set(s, open_key, json!(false)));
    let menu = menu.anchored(select, Side::Bottom, Align::End, rem(0.25));
    el().key(format!("{select}-layer")).size(0.0, 0.0).portal(MENUS, scrim).portal(MENUS, menu)
}

/// `!w-24`: the width of the sort select.
const SORT_W: f32 = 96.0;

/// "Sort jobs": a `compactSelect` (`!w-24`) that shows only in expert mode.
fn sort_select<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let open = flag(s, SORT_OPEN);
    let label = if oldest_first(s) { SORTS[1].1 } else { SORTS[0].1 };
    row()
        .key("jobs-sort")
        .role("button")
        .label("Sort jobs")
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .w(SORT_W)
        .h(rem(1.5))
        .pl(rem(0.375) + 1.0)
        .pr(1.4)
        .center_y()
        .justify_between()
        .radius(rem(0.25))
        .fill(c.panel2.alpha(0.4))
        .border(1.0, if open { c.accent.alpha(0.6) } else { c.edge })
        .focus_border(c.accent.alpha(0.6))
        .no_focus_ring()
        .on_press(move |s: &mut S, _tx: &mut Tx| {
            set(s, SORT_HI, json!(usize::from(oldest_first(s))));
            set(s, SORT_OPEN, json!(!open));
            set(s, FILTER_OPEN, json!(false));
        })
        .on_key(|s: &mut S, k: &KeyEvent, _tx: &mut Tx| sort_key(s, k))
        .child(text(label).key("jobs-sort-text").font(sans(10.0, 400.0, 15.0)).color(c.muted).single_line().truncate().min_w(0.0).shrink())
        .child(icon(&SELECT_ARROW, 14.5).key("jobs-sort-chevron").color(c.muted))
}

/// The keys of the sort select, as for the filter select. A letter picks the first option that
/// starts with it (`n`, `o`).
fn sort_key<S: ShellHost>(s: &mut S, k: &KeyEvent) -> bool {
    let open = flag(s, SORT_OPEN);
    let at = local(s, SORT_HI).and_then(Value::as_u64).unwrap_or(0).min(1) as usize;
    if let Key::Text(t) = &k.key
        && !(k.mods.cmd || k.mods.ctrl || k.mods.alt || k.mods.logo)
    {
        // Space opens a closed native select.
        if t == " " && !open {
            set(s, SORT_HI, json!(usize::from(oldest_first(s))));
            set(s, SORT_OPEN, json!(true));
            return true;
        }
        let Some(ch) = t.chars().next().map(|c| c.to_ascii_lowercase()) else { return false };
        // A key that matches no option is not taken.
        let Some(i) = SORTS.iter().position(|(_, l)| l.to_lowercase().starts_with(ch)) else { return false };
        if open { set(s, SORT_HI, json!(i)) } else { pick_sort(s, SORTS[i].0) }
        return true;
    }
    match k.key {
        Key::Up | Key::Down if !open => {
            set(s, SORT_HI, json!(usize::from(oldest_first(s))));
            set(s, SORT_OPEN, json!(true));
        }
        Key::Down => set(s, SORT_HI, json!(1)),
        Key::Up => set(s, SORT_HI, json!(0)),
        Key::Enter if open => pick_sort(s, SORTS[at].0),
        Key::Escape if open => set(s, SORT_OPEN, json!(false)),
        _ => return false,
    }
    true
}

/// `setSort(e.target.value === 'oldest' ? 'oldest' : 'newest')`.
fn pick_sort<S: ShellHost>(s: &mut S, key: &str) {
    set(s, SORT, json!(if key == "oldest" { "oldest" } else { "newest" }));
    set(s, SORT_OPEN, json!(false));
}

/// The open sort list (a native `<select>` in React, so it has no React reference).
fn sort_menu<S: ShellHost>(s: &S) -> Option<El> {
    if !flag(s, SORT_OPEN) || !expert(s) {
        return None;
    }
    let c = colors();
    let hi = local(s, SORT_HI).and_then(Value::as_u64).unwrap_or(0) as usize;
    let mut menu = col().key("jobs-sort-menu").w(SORT_W + 20.0).py(rem(0.25)).radius(rem(0.375)).fill(c.panel).border(1.0, c.edge).shadow_outside();
    for (i, (k, label)) in SORTS.iter().enumerate() {
        let on = i == hi;
        let key = *k;
        menu = menu.child(
            row()
                .key(format!("jobs-sort-{k}"))
                .role("option")
                .cursor(rune::Cursor::Pointer)
                .w_full()
                .px(rem(0.5))
                .py(rem(0.125))
                .fill(if on { c.accent.alpha(0.15) } else { Color::TRANSPARENT })
                .hover_fill(c.panel2)
                .on_press(move |s: &mut S, _tx: &mut Tx| pick_sort(s, key))
                .child(text(*label).key("jobs-sort-option").font(sans(10.0, 400.0, 15.0)).color(if on { c.txt } else { c.muted }).single_line()),
        );
    }
    Some(menu_layer::<S>("jobs-sort", SORT_OPEN, menu))
}

/// The scroll box with the empty state or the jobs: first those that run.
fn list<S: ShellHost>(s: &S, m: &Model) -> El {
    let mut content = col().key("jobs-content").w_full().px(rem(0.5)).py(rem(0.25)).gap(rem(0.125));
    let view = m.view.as_ref();
    let expanded = expanded_jobs(s);
    let (active, finished) = data::lines(&m.shown);
    let line = |l: &data::Line, last: bool| if l.wave { wave_row::<S>(s, view, &m.shown, l.first, &expanded, last) } else { job_row::<S>(s, view, l.first, expanded.contains(&l.first.key), last) };
    if m.shown.is_empty() && m.filter != "untrustworthy" {
        content = content.child(empty::<S>(s, m));
    }
    for (i, l) in active.iter().enumerate() {
        content = content.child(line(l, i + 1 == active.len()));
    }
    // A swarm with a result has its own line. With "Finished" and "All", one line holds the others.
    let (mut rows, mut rest) = (Vec::new(), Vec::new());
    for l in &finished {
        let workers = data::wave_workers(&m.shown, l.first);
        let open = expanded.contains(&l.first.key);
        let (row, end) = if l.wave {
            (after::wave::<S>(s, view, &workers, wave_open(s, &workers, &expanded), &expanded), data::wave_end(&workers).0)
        } else if l.first.finished() && l.first.status != "stalled" {
            (after::job::<S>(s, view, l.first, open), data::job_end(&l.first.status, None, None, false).0)
        } else {
            (line(l, true), data::Ended::Partial)
        };
        let result = matches!(end, data::Ended::Done | data::Ended::Partial);
        if result || !matches!(m.filter.as_str(), "finished" | "all") { rows.push(row) } else { rest.push(row) }
    }
    if rows.is_empty() {
        rows.append(&mut rest);
    }
    content = content.children(rows);
    if !rest.is_empty() {
        content = content.child(after::rest::<S>(s, rest));
    }
    marionette_ui::scroll::scroller::<S>("jobs-scroll", content)
}

/// "Start a swarm" puts this request in the composer (`MetadataJobs` empty state).
const START_SWARM: &str = "prefill:Use a swarm to review this repository for bugs and report what you find.";

/// The empty state (`h-48` centered).
fn empty<S: ShellHost>(s: &S, m: &Model) -> El {
    let c = colors();
    let undiscovered = m.jobs.is_empty() && m.view.as_ref().is_some_and(View::discovery_failed);
    let failed = matches!(m.lists, Lists::Failed) || undiscovered;
    let loading = !failed
        && match (&m.view, &m.lists) {
            (None, _) => true,
            (Some(_), Lists::Pending) => true,
            (Some(v), Lists::Ready { settled, .. }) => !*settled || (!v.known && m.jobs.is_empty()),
            _ => false,
        };
    let msg = if failed {
        "Could not read jobs."
    } else if loading {
        "Loading jobs..."
    } else if m.jobs.is_empty() {
        "Jobs that the pilot starts show here."
    } else if m.other_only {
        "No jobs in this session."
    } else if m.filter == RUNNING {
        "No workers run now."
    } else {
        "No jobs match this filter."
    };
    let link = |label: String, press: fn(&mut S)| -> El {
        row()
            .key("jobs-empty-link")
            .role("button")
            .focusable(true)
            .cursor(rune::Cursor::Pointer)
            .on_press(move |s: &mut S, _tx: &mut Tx| press(s))
            .child(text(label).key("jobs-empty-link-text").font(sans(10.5, 400.0, 15.75)).color(c.accent).single_line())
    };
    let action: Option<El> = if failed {
        Some(link("Retry".into(), if undiscovered { refresh_sources::<S> } else { retry::<S> }))
    } else if loading {
        None
    } else if m.filter != RUNNING && !m.jobs.is_empty() {
        Some(link("Show running".into(), |s| set(s, FILTER, json!(RUNNING))))
    } else if m.ended > 0 {
        Some(link(format!("Show {} finished", m.ended), |s| set(s, FILTER, json!("finished"))))
    } else if m.other_only {
        let n = m.jobs.len();
        Some(link(format!("Show {n} {} from other sessions", if n == 1 { "job" } else { "jobs" }), |s| save_scope(s, Scope::All)))
    } else if m.jobs.is_empty() {
        Some(link("Start a swarm".into(), |s| s.act(Action::Command(START_SWARM.into()))))
    } else {
        None
    };
    let _ = s;
    col()
        .key("jobs-empty")
        .w_full()
        .h(rem(12.0))
        .px(rem(1.5))
        .gap(rem(0.5))
        .center()
        .child(icon(&NETWORK, 20.0).key("jobs-empty-icon").color(c.faint.alpha(0.5)))
        .child(text(msg).key("jobs-empty-text").font(sans(12.0, 500.0, 18.0)).color(c.muted).wrap().align(rune::Align::Center).w_full())
        .child_opt(action)
}

/// The row title. React cuts it with `text-overflow: ellipsis`: whole glyphs that fit beside the
/// "…", a space before the cut included. Rune's `truncate` trims that space, so the panel cuts
/// the text itself from the width of the last layout. `truncate` stays for the first frame.
fn title_text<S: ShellHost>(s: &S, key: &str, goal: &str) -> El {
    let style = sans(11.0, 600.0, 16.5);
    let wkey = format!("{TITLE_W}:{key}");
    let width = local(s, &wkey).and_then(Value::as_f64).map(|w| w as f32);
    let shown = width.map_or_else(|| goal.to_owned(), |w| css_ellipsis(goal, style, w));
    text(shown)
        .key("jobs-row-title")
        .font(style)
        .color(colors().txt)
        .single_line()
        .truncate()
        .min_w(0.0)
        .shrink()
        .grow(1.0)
        .on_layout(move |s: &mut S, r: [f32; 4]| {
            let prev = local(s, &wkey).and_then(Value::as_f64).unwrap_or(-1.0) as f32;
            if (prev - r[2]).abs() > 0.25 {
                set(s, &wkey, json!(r[2]));
            }
        })
}

/// `text-overflow: ellipsis` in Chromium: the longest prefix of whole characters whose advance
/// plus the advance of "…" fits `width`. Spaces at the cut stay.
fn css_ellipsis(full: &str, style: TextStyle, width: f32) -> String {
    const ELLIPSIS: &str = "\u{2026}";
    // Rune and Chromium place glyphs a fraction of a pixel apart. On the parity crops React keeps
    // a prefix that is 0.06 px over and drops one that is 0.23 px over, so the slack is between.
    const SLACK: f32 = 0.15;
    if rune::text::advance(full, style) <= width + 0.01 {
        return full.to_owned();
    }
    let room = width - rune::text::advance(ELLIPSIS, style);
    let ends: Vec<usize> = full.char_indices().map(|(i, _)| i).skip(1).chain([full.len()]).collect();
    let (mut lo, mut hi) = (0usize, ends.len());
    while lo < hi {
        let mid = (lo + hi).div_ceil(2);
        if rune::text::advance(&full[..ends[mid - 1]], style) <= room + SLACK {
            lo = mid;
        } else {
            hi = mid - 1;
        }
    }
    let cut = if lo == 0 { 0 } else { ends[lo - 1] };
    format!("{}{ELLIPSIS}", &full[..cut])
}

fn keys_of<S: ShellHost>(s: &S, key: &str) -> Vec<String> {
    local(s, key).and_then(Value::as_array).into_iter().flatten().filter_map(Value::as_str).map(str::to_owned).collect()
}

fn wave_open<S: ShellHost>(s: &S, workers: &[&Job], expanded: &[String]) -> bool {
    workers.first().is_some_and(|w| keys_of(s, OPEN_WAVES).contains(&w.wave)) || workers.iter().any(|w| expanded.contains(&w.key))
}

/// Opens or closes the line of a wave. A closed wave closes its workers.
fn toggle_wave<S: ShellHost>(s: &mut S, wave: &str, keys: &[String], open: bool) {
    let mut waves = keys_of(s, OPEN_WAVES);
    waves.retain(|w| w != wave);
    if open {
        let mut e = expanded_jobs(s);
        e.retain(|k| !keys.contains(k));
        set_expanded(s, e);
        let mut w = keys_of(s, WATCHED);
        w.retain(|k| !keys.contains(k));
        set(s, WATCHED, json!(w));
    } else {
        waves.push(wave.to_owned());
    }
    set(s, OPEN_WAVES, json!(waves));
}

/// Opens or closes the line of a job. A job that runs stays in the list when it ends.
fn toggle_job<S: ShellHost>(s: &mut S, key: &str, runs: bool) {
    // The user picks a job, so a navigation that waits for its job ends.
    if pending_job(s.shell()) {
        s.act(Action::Local(marionette_ui::shell::OPEN_JOB.to_owned(), Value::Null));
        s.act(Action::Local(marionette_ui::shell::OPEN_JOB_ARTIFACT.to_owned(), Value::Null));
        set(s, NOTICE, Value::Null);
    }
    let mut watched = keys_of(s, WATCHED);
    watched.retain(|k| k != key);
    let mut e = expanded_jobs(s);
    if let Some(i) = e.iter().position(|k| k == key) {
        e.remove(i);
    } else {
        e.push(key.to_owned());
        if e.len() > 8 {
            e.remove(0);
        }
        if runs {
            watched.push(key.to_owned());
        }
    }
    set(s, WATCHED, json!(watched));
    set_expanded(s, e);
}

/// The workers of one `run_parallel` call: one line with their state, the workers inside.
fn wave_row<S: ShellHost>(s: &S, view: Option<&View>, shown: &[Job], first: &Job, expanded: &[String], last: bool) -> El {
    let c = colors();
    let workers = data::wave_workers(shown, first);
    let (title, outcome) = (data::wave_title(&workers), data::wave_outcome(&workers));
    let open = wave_open(s, &workers, expanded);
    let active = workers.iter().any(|w| w.active());
    let failed = data::wave_failures(&workers) > 0;
    let ended = workers.iter().filter(|w| !w.active()).count();
    let keys: Vec<String> = workers.iter().map(|w| w.key.clone()).collect();
    let wave = first.wave.clone();
    let status_icon = if active {
        icon(&LOADER, 12.0).key("jobs-wave-loader").color(c.accent).looping(spin())
    } else if failed {
        icon(&X_CIRCLE, 12.0).key("jobs-wave-failed").color(c.risk)
    } else {
        icon(&CHECK_CIRCLE, 12.0).key("jobs-wave-done").color(c.faint)
    };
    let (press_keys, press_wave) = (keys.clone(), wave.clone());
    let mut line = row()
        .key("jobs-wave-btn")
        .role("button")
        .label(format!("{title} · {outcome}"))
        .focusable(true)
        .focus_ring(2.0, -2.0, c.accent)
        .cursor(rune::Cursor::Pointer)
        .w_full()
        .min_h(rem(1.625))
        .py(rem(0.25))
        .pl(rem(0.375))
        .pr(rem(1.5))
        .gap(rem(0.5))
        .center_y()
        .hover_fill(c.panel2.alpha(0.25))
        .hover_motion(fade(), fade())
        .on_press(move |s: &mut S, _tx: &mut Tx| toggle_wave(s, &press_wave, &press_keys, open))
        .child(icon(if open { &CHEVRON_DOWN } else { &CHEVRON_RIGHT }, 12.0).key("jobs-wave-chevron").color(c.faint))
        .child(row().key("jobs-wave-icon").h(12.0).center_y().child(status_icon))
        .child(title_text::<S>(s, &wave, &title));
    if active {
        line = line.child(text(format!("{ended}/{}", workers.len())).key("jobs-wave-count").font(code(9.0, 400.0, 13.5)).color(c.muted).single_line());
    }
    line = line.child(text(outcome).key("jobs-wave-status").font(sans(9.0, 500.0, 13.5)).color(if failed { c.risk } else if active { c.accent.alpha(0.8) } else { c.muted }).single_line());
    let mut trailing = row().key("jobs-wave-trailing").absolute(0.0, rem(0.4375)).w_full().justify_end().pr(rem(0.25)).center_y();
    // The wave takes the stop as its workers do: the same post with the id of the wave.
    let stop = view.filter(|v| active && v.session == first.session_id).and_then(|v| {
        let inc = serde_json::from_str::<Value>(&first.key).ok()?.get(1)?.clone();
        native::control(&Job { key: json!(["local", inc, wave]).to_string(), id: wave.clone(), ..Default::default() }, v)
    });
    let button = |key: &'static str, label: String, help: &'static str| {
        el().key(key).role("button").label(label).help_delay(detail::HELP_DELAY_S).help(help).focusable(true).cursor(rune::Cursor::Pointer).size(12.0, 12.0).hover_group_pointer()
    };
    if let Some(selection) = stop {
        trailing = trailing.child(
            button("jobs-wave-stop", format!("Stop all workers: {title}"), "Stop all workers")
                .on_press(move |s: &mut S, _tx: &mut Tx| detail::stop_wave(s, &wave, &selection))
                .child(el().key("jobs-wave-stop-icon").size(8.0, 8.0).radius(1.5).border(1.0, c.muted).group_fill(c.risk)),
        );
    }
    let mut card = col().key(format!("jobs-wave:{}", first.wave)).w_full().child(el().key("jobs-wave-top").w_full().child(line).child(trailing));
    if open {
        let mut inside = col().key("jobs-wave-workers").w_full().pl(rem(0.75));
        for (i, w) in workers.iter().enumerate() {
            inside = inside.child(job_row::<S>(s, view, w, expanded.contains(&w.key), i + 1 == workers.len()));
        }
        card = card.child(inside);
    }
    if !last {
        card = card.child(el().key("jobs-wave-border").w_full().h(1.0).fill(c.edge.alpha(0.25)));
    }
    card
}

/// One job row and, when open, its inspection.
fn job_row<S: ShellHost>(s: &S, view: Option<&View>, job: &Job, open: bool, last: bool) -> El {
    let c = colors();
    let detail = view.and_then(|v| data::job_detail(s.shell(), v, job));
    let q = view.map_or("unverified", |v| quality(s, v, job));
    let expert = detail.as_ref().and_then(|d| d.current_expert());
    let header = view.and_then(|v| header_of(s, v, job));
    let model = expert.and_then(data::job_model).or_else(|| data::header_model(header.as_ref()));
    let ring = !job.local && job.status == "running";
    let status_icon = if ring {
        icon(&RING, rem(0.75)).key("jobs-row-ring").color(c.txt).looping(spin())
    } else if job.active() {
        icon(&LOADER, 12.0).key("jobs-row-loader").color(c.accent).looping(spin())
    } else if data::has(data::FAILED, &job.status) {
        icon(&X_CIRCLE, 12.0).key("jobs-row-failed").color(c.risk)
    } else if q == "degraded" {
        icon(&ALERT, 12.0).key("jobs-row-degraded").color(c.warn)
    } else if data::has(data::SUCCEEDED, &job.status) {
        icon(&CHECK_CIRCLE, 12.0).key("jobs-row-done").color(c.faint)
    } else if job.status == "cancelled" {
        icon(&X_CIRCLE, 12.0).key("jobs-row-cancelled").color(c.muted)
    } else {
        icon(&CIRCLE, 12.0).key("jobs-row-idle").color(c.muted)
    };
    let mut line = row()
        .key("jobs-row-btn")
        .role("button")
        .label(format!("{} · {}", job.goal, data::outcome_label(&job.status)))
        .focusable(true)
        .focus_ring(2.0, -2.0, c.accent)
        .cursor(rune::Cursor::Pointer)
        .w_full()
        .min_h(rem(1.625))
        .py(rem(0.25))
        .pl(rem(0.375))
        .pr(rem(1.25))
        .gap(rem(0.5))
        .center_y()
        .hover_fill(c.panel2.alpha(0.25))
        .hover_motion(fade(), fade())
        .child(icon(if open { &CHEVRON_DOWN } else { &CHEVRON_RIGHT }, 12.0).key("jobs-row-chevron").color(c.faint))
        // `MetadataActivityIndicator` is an inline box on the body line (18.3 px), so a running
        // PM row is about 1 px taller than `min-h`. The other icons are 12 px.
        .child(row().key("jobs-row-icon").h(if ring { rem(1.21875) } else { 12.0 }).center_y().child(status_icon))
        .child(title_text::<S>(s, &job.key, &job.goal));
    if let Some(h) = header
        && let (Some(w), Some(f)) = (h.selected_workers, h.completed_workers)
        && w > 0
    {
        let full = f >= w;
        let pct = if full { 1.0 } else { ((f as f32 / w as f32) * 100.0).round().max(8.0) / 100.0 };
        let bar_color = if full { if q == "degraded" { c.warn.alpha(0.7) } else { c.good.alpha(0.7) } } else { c.accent.alpha(0.7) };
        line = line.child(
            row()
                .key("jobs-row-progress")
                .gap(rem(0.25))
                .center_y()
                .child(el().key("jobs-row-bar").w(rem(2.0)).h(rem(0.125)).radius(rem(0.125)).fill(c.edge.alpha(0.5)).child(el().key("jobs-row-bar-fill").w(rem(2.0) * pct).h_full().radius(rem(0.125)).fill(bar_color)))
                .child(text(format!("{f}/{w}")).key("jobs-row-progress-text").font(code(9.0, 400.0, 13.5)).color(if q == "degraded" { c.warn.alpha(0.8) } else { c.muted }).single_line()),
        );
    }
    if !job.adapter.is_empty() {
        line = line.child(text(job.adapter.clone()).key("jobs-row-adapter").help_delay(detail::HELP_DELAY_S).help(format!("Adapter: {}", job.adapter)).font(sans(9.0, 400.0, 13.5)).color(c.faint).single_line().truncate().min_w(0.0).shrink());
    }
    if let Some(model) = &model {
        line = line.child(text(format!("· {model}")).key("jobs-row-model").help_delay(detail::HELP_DELAY_S).help(format!("Model: {model}")).font(sans(rem(0.8125), 400.0, rem(1.21875))).color(c.faint).single_line().truncate().min_w(0.0).shrink());
    }
    let (label, tone) = if q == "degraded" {
        ("degraded".to_owned(), c.warn)
    } else if q == "ok" && data::has(data::SUCCEEDED, &job.status) {
        ("done".to_owned(), c.good)
    } else if job.status == "cancelled" {
        (job.status.clone(), c.muted)
    } else if data::has(data::FAILED, &job.status) {
        (data::outcome_label(&job.status).to_owned(), c.risk)
    } else {
        (data::outcome_label(&job.status).to_owned(), c.muted)
    };
    line = line.child(text(label).key("jobs-row-status").font(sans(9.0, 500.0, 13.5)).color(tone).single_line());
    let (key, runs) = (job.key.clone(), job.active());
    line = line.on_press(move |s: &mut S, _tx: &mut Tx| toggle_job(s, &key, runs));
    let job_c = job.clone();
    let board = el()
        .key("jobs-row-board")
        .role("button")
        .label("Open Puppetmaster board")
        .help_delay(detail::HELP_DELAY_S)
        .help("Open Puppetmaster board")
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .size(11.0, 11.0)
        .hover_group_pointer()
        .on_press(move |s: &mut S, _tx: &mut Tx| open_dashboard(s, &job_c))
        .child(icon(&EXTERNAL, 11.0).key("jobs-row-board-icon").color(c.faint.alpha(0.5)).group_color(c.muted));
    let trailing = row().key("jobs-row-trailing").absolute(0.0, rem(0.25)).w_full().justify_end().pr(rem(0.25)).center_y().child(board);
    let top = el().key("jobs-row-top").w_full().child(line).child(trailing);
    let mut card = col().key(format!("jobs-row:{}", job.key)).w_full().child(top);
    if job.status == "stalled" {
        let msg = if job.local { "May still be active; terminal state unconfirmed." } else { "Finished for liveness; recoverable." };
        card = card.child(row().key("jobs-row-stalled").w_full().px(rem(0.5)).child(text(msg).key("jobs-row-stalled-text").font(xs()).color(c.muted).wrap().w_full()));
    }
    if open {
        card = card.child(detail::inspection::<S>(s, view, job, detail.as_ref()));
    }
    if !last {
        card = card.child(el().key("jobs-row-border").w_full().h(1.0).fill(c.edge.alpha(0.25)));
    }
    card
}

#[cfg(test)]
mod tests {
    use super::*;

    fn view() -> View {
        View {
            session: "s1".into(),
            repo: "/Users/dev/work".into(),
            generation: "g1".into(),
            known: true,
            refreshing: false,
            sources: Vec::new(),
            unavailable: false,
            local: None,
            local_active: false,
            no_workers_lane: false,
            missing: Vec::new(),
        }
    }

    struct H(marionette_ui::Shell);

    impl ShellHost for H {
        fn shell(&self) -> &marionette_ui::Shell {
            &self.0
        }
        fn act(&mut self, _: Action) {}
        fn field(&self, _: &str) -> Option<&rune::TextEdit> {
            None
        }
        fn field_mut(&mut self, _: &str) -> &mut rune::TextEdit {
            unreachable!()
        }
    }

    #[test]
    fn the_age_comes_from_the_lists_of_this_view() {
        let mut h = H(Default::default());
        h.0.get.insert(data::VIEW.into(), json!({"context": {"session_id": "s1", "repo": "/Users/dev/work", "view_generation": "g1"}}));
        let path = |generation: &str| View { generation: generation.into(), ..view() }.local_path();
        h.0.local.insert(scoped(&h, SEEN), json!({path("g0"): 1.0, path("g1"): 9.0}));
        assert_eq!(seen_times(&h), [9.0]);
    }

    #[test]
    fn the_preferences_key_is_the_react_storage_key() {
        assert_eq!(prefs_key(Some(&view())), "storage:pmharness.metadata.jobs:[\"/Users/dev/work\",\"s1\"]");
        assert_eq!(prefs_key(None), "storage:pmharness.metadata.jobs:[null,null]");
    }

    #[test]
    fn stored_preferences_keep_the_react_limit() {
        let many: Vec<String> = (0..250).map(|i| format!("k{i}")).collect();
        // A file of an older version also has the list of the hidden jobs.
        let e = expanded_of(Some(&json!({EXPANDED: many, "dismissed": many})));
        assert_eq!((e.len(), e.first().map(String::as_str)), (8, Some("k242")));
        assert!(expanded_of(Some(&json!({EXPANDED: 3}))).is_empty() && expanded_of(None).is_empty());
    }

    #[test]
    fn the_sort_keeps_undated_jobs_last() {
        use std::cmp::Ordering::*;
        assert_eq!(by_created((Some(2.0), "a"), (Some(1.0), "b"), false), Less);
        assert_eq!(by_created((Some(2.0), "a"), (Some(1.0), "b"), true), Greater);
        assert_eq!(by_created((None, "a"), (Some(1.0), "b"), true), Greater);
        assert_eq!(by_created((Some(1.0), "a"), (None, "b"), false), Less);
        assert_eq!(by_created((Some(1.0), "b"), (Some(1.0), "a"), true), Greater);
    }

    #[test]
    fn only_jobs_that_run_show_until_the_user_picks_other_jobs() {
        let job = |key: &str, status: &str, wave: &str| Job { key: key.into(), status: status.into(), local: true, wave: wave.into(), ..Default::default() };
        let jobs = [job("a", "running", ""), job("b", "failed", ""), job("c", "cancelled", ""), job("d", "completed", "w"), job("e", "running", "w"), job("f", "completed", "old"), job("g", "failed", "old")];
        let shows = |watched: &[String]| jobs.iter().filter(|j| runs_now(&jobs, j, watched)).map(|j| j.key.as_str()).collect::<String>();
        assert_eq!(FILTERS[0].0, RUNNING);
        assert_eq!(shows(&[]), "ade");
        // The user reads "b", which ended.
        assert_eq!(shows(&["b".into()]), "abde");
        // A job that opens gets a filter that has it.
        assert_eq!(["running", "failed", "stalled", "unknown"].map(|status| filter_with(&job("x", status, ""))), [RUNNING, "finished", "all", "all"]);
    }

    #[test]
    fn a_failed_check_stays_on_its_job() {
        let list = degraded_with(None, &["a".into()]).unwrap();
        assert!(was_degraded(Some(&list), "a"));
        assert!(!was_degraded(Some(&list), "b"));
        assert_eq!(degraded_with(Some(&list), &["a".into()]), None);
        assert_eq!(degraded_with(Some(&list), &[]), None);
        assert_eq!(degraded_with(Some(&list), &["b".into()]), Some(json!(["a", "b"])));
    }

    #[test]
    fn a_dashboard_that_does_not_open_says_why() {
        let ok = json!({"ok": true, "url": "http://127.0.0.1:8788/?job=1"});
        assert_eq!(dashboard_answer(Some(&ok), None), Ok("http://127.0.0.1:8788/?job=1".into()));
        // A stored good reply does not hide the error of the new read.
        assert_eq!(dashboard_answer(Some(&ok), Some("/api/dashboard: HTTP 503: It did not start.")), Err("It did not start.".into()));
        assert_eq!(dashboard_answer(None, Some("connection refused")), Err("connection refused".into()));
        assert_eq!(dashboard_answer(Some(&json!({"ok": false, "error": "exit 1", "stderr": "no port\n"})), None), Err("exit 1: no port".into()));
        assert_eq!(dashboard_answer(Some(&json!({"ok": false})), None), Err(NO_DASHBOARD.into()));
    }

    #[test]
    fn the_session_totals_read_as_react() {
        let partial = usage_lines(&data::Usage::Partial("Worker count unavailable"));
        assert_eq!(partial, ["Session PM workers · partial coverage", "Worker count unavailable. Headers retry automatically."]);
        let full = data::Usage::Complete { jobs: 2, workers: 5, tokens: Some(12500), cost: Some(0.5), measured: Some(0.4), estimated: Some(0.1), routing: Some(1.0), cache: None, compaction: None };
        assert_eq!(
            usage_lines(&full),
            ["Session PM workers · complete known-store coverage", "2 jobs · 5 workers · 12,500 tokens · $0.50", "Measured $0.40 Estimated $0.10", "Estimated routing savings $1.00"]
        );
        let unknown = data::Usage::Complete { jobs: 0, workers: 0, tokens: None, cost: None, measured: None, estimated: None, routing: None, cache: None, compaction: None };
        assert_eq!(usage_lines(&unknown)[1], "0 jobs · 0 workers · Tokens unknown · Cost unknown");
    }

    #[test]
    fn a_scope_pick_applies_only_to_its_session() {
        assert_eq!(SCOPE, "storage:marionette.jobScope.v2");
        let pick = json!({"scope": "all", "sessionId": "s1"});
        assert_eq!(scope_for(Some(&pick), "s1"), Scope::All);
        assert_eq!(scope_for(Some(&pick), "s2"), Scope::Session);
        assert_eq!(scope_for(Some(&pick), ""), Scope::Session);
        assert_eq!(scope_for(Some(&json!({"scope": "everything", "sessionId": "s1"})), "s1"), Scope::Session);
        assert_eq!(scope_for(Some(&json!("all")), "s1"), Scope::Session);
        assert_eq!(scope_for(None, "s1"), Scope::Session);
    }

    #[test]
    fn a_canonical_detail_is_read_until_it_is_fresh_and_terminal() {
        let mut sh = marionette_ui::Shell::default();
        assert_eq!(canonical_tick(&sh, "/d", 9.0, None), Some(2));
        sh.get.insert("/d".into(), json!({"lifecycle": "running"}));
        assert_eq!(canonical_tick(&sh, "/d", 12.0, None), Some(3));
        sh.get.insert("/d".into(), json!({"lifecycle": "completed", "tasks": {"page": {"revision": 5}}, "artifacts": {"page": {"revision": 6}}}));
        assert_eq!(canonical_tick(&sh, "/d", 12.0, None), None);
        assert_eq!(canonical_tick(&sh, "/d", 12.0, Some(5)), None, "a listed row at the hydrated revision");
        assert_eq!(canonical_tick(&sh, "/d", 12.0, Some(6)), Some(3), "a listed row newer than one of the two lists reads it again");
        sh.get_errors.insert("/d".into(), "timeout".into());
        assert_eq!(canonical_tick(&sh, "/d", 12.0, None), Some(3));
    }
}
