//! The Processes panel of the right board (React `components/ProcessesPane.tsx`,
//! `lib/processes.ts`).
//!
//! The panel lists the running and recent shell commands of the pilot in the active chat. A row
//! opens the detail view of its command: the command, the folder, the state, the elapsed time,
//! the exit code and the live output, with "Run in background" and "Stop".
//!
//! Data: the app polls [`marionette_ui::shell::PROCESSES`] (each second while a command runs,
//! else each 3 s), and the output of the open command ([`output_path`]) each 500 ms while it runs.
//! The open command is in `shell.local[OPEN_PROCESS]`.
//!
//! Sizes: Tailwind spacing is rem (`tokens::rem`), `text-ui-*` sizes are px. A Rune border takes
//! no layout space and a CSS border does, so each box with a border gets 1 px more padding.

use marionette_ui::shell::{OPEN_PROCESS, PROCESSES};
use marionette_ui::tokens::{self, colors, mono, rem, ui};
use marionette_ui::{Action, ShellHost};
use rune::tok::TextStyle;
use rune::{Anim, Color, Curve, Easing, El, Icon, Tx, col, el, icon, row, text};
use serde_json::{Value, json};

/// The board tab id of this panel (`marionette_ui::board::TABS`).
pub const TAB: &str = "processes";

/// The `GET` paths that this panel reads when its card opens.
pub const WANTS: &[&str] = &[PROCESSES];

/// The app polls the list and the output on its own timer (`useProcessRows`, `OUTPUT_POLL_MS`):
/// the chip of the composer needs the list while the card is shut.
pub const POLL_MS: u64 = 0;
pub const IDLE_POLL_MS: u64 = 0;

/// React `LIST_POLL_RUNNING_MS`, `LIST_POLL_IDLE_MS` and `OUTPUT_POLL_MS`.
pub const LIST_POLL_RUNNING_MS: u64 = 1000;
pub const LIST_POLL_IDLE_MS: u64 = 3000;
pub const OUTPUT_POLL_MS: u64 = 500;

const BACKGROUND: &str = "/api/processes/background";
const STOP: &str = "/api/processes/stop";
/// `shell.local`: is the "Finished" part of the list open?
const SHOW_FINISHED: &str = "processes.finished";
/// `shell.local`: the id of the command that shows whole.
const WHOLE_COMMAND: &str = "processes.whole";
/// `shell.local`: the command of the last control press, so that its refusal shows only there.
const ACTED: &str = "processes.acted";

/// `GET /api/processes/output`: the whole kept tail of the command (512 KB at most). React reads
/// from its last offset and joins the parts. The view is the same, and the panel keeps no state.
pub fn output_path(job_id: &str) -> String {
    format!("/api/processes/output?job_id={}&since=0", encode(job_id))
}

fn encode(v: &str) -> String {
    v.bytes()
        .map(|b| match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => (b as char).to_string(),
            _ => format!("%{b:02X}"),
        })
        .collect()
}

// ---------------------------------------------------------------------------------------------
// Data.

/// One row of `GET /api/processes` (React `ProcessRow`).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Process {
    pub job_id: String,
    pub action_id: String,
    pub command: String,
    /// What the model wrote about the command. An old row has none.
    pub note: String,
    pub cwd: String,
    pub background: bool,
    pub state: String,
    pub running: bool,
    pub exit_code: Option<i64>,
    pub started_at: f64,
    pub finished_at: Option<f64>,
    pub elapsed_s: f64,
    pub can_background: bool,
    pub can_stop: bool,
}

impl Process {
    pub fn from_api(v: &Value) -> Option<Self> {
        let s = |k: &str| v.get(k).and_then(Value::as_str).unwrap_or_default().to_owned();
        let b = |k: &str| v.get(k).and_then(Value::as_bool).unwrap_or(false);
        let f = |k: &str| v.get(k).and_then(Value::as_f64);
        Some(Self {
            job_id: v.get("job_id")?.as_str()?.to_owned(),
            action_id: s("action_id"),
            // The list has a cut preview only. The output reply also has the whole command.
            command: v.get("full_command").and_then(Value::as_str).map_or_else(|| s("command"), str::to_owned),
            note: s("note"),
            cwd: s("cwd"),
            background: s("mode") == "background",
            state: s("state"),
            running: b("running"),
            exit_code: v.get("exit_code").and_then(Value::as_i64),
            started_at: f("started_at").unwrap_or(0.0),
            finished_at: f("finished_at"),
            elapsed_s: f("elapsed_s").unwrap_or(0.0),
            can_background: b("can_background"),
            can_stop: b("can_stop"),
        })
    }

    /// React `rowElapsed`: a running row counts on the wall clock between polls.
    fn elapsed(&self, now: f64) -> f64 {
        if self.running { self.elapsed_s.max(now - self.started_at) } else { self.elapsed_s }
    }
}

/// The rows of the active chat. Empty before the first reply.
pub fn rows(shell: &marionette_ui::Shell) -> Vec<Process> {
    shell.get(PROCESSES).and_then(|v| v.get("processes")).and_then(Value::as_array).map_or_else(Vec::new, |a| a.iter().filter_map(Process::from_api).collect())
}

/// React `matchProcess`: a job id matches exactly. A card id matches the action id, also when
/// the backend scoped a positional call id as `sid/uN/<id>`.
pub fn match_process<'a>(rows: &'a [Process], id: &str) -> Option<&'a Process> {
    let key = id.trim();
    if key.is_empty() {
        return None;
    }
    let tail = format!("/{key}");
    rows.iter().find(|r| r.job_id == key).or_else(|| rows.iter().find(|r| r.action_id == key)).or_else(|| rows.iter().find(|r| r.action_id.ends_with(&tail)))
}

/// React `formatElapsed`: "4s", "2m 05s", "1h 02m".
pub fn format_elapsed(seconds: f64) -> String {
    let s = seconds.max(0.0).floor() as u64;
    if s < 60 {
        return format!("{s}s");
    }
    let m = s / 60;
    if m < 60 {
        return format!("{m}m {:02}s", s % 60);
    }
    format!("{}h {:02}m", m / 60, m % 60)
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Tone {
    Running,
    Good,
    Risk,
}

/// React `processStatus`: the label and the tone. The label says the state, so the color is not
/// the only sign.
pub fn status(p: &Process) -> (String, Tone) {
    match p.state.as_str() {
        "running" => ((if p.background { "Running in background" } else { "Running" }).into(), Tone::Running),
        "completed" => (format!("Exit {}", p.exit_code.unwrap_or(0)), Tone::Good),
        "failed" => (p.exit_code.map_or_else(|| "Failed".into(), |c| format!("Failed \u{b7} exit {c}")), Tone::Risk),
        "cancelled" => ("Stopped".into(), Tone::Risk),
        "timeout" => ("Timed out".into(), Tone::Risk),
        "truncated" => ("Output cap hit".into(), Tone::Risk),
        other => ((if other.is_empty() { "Unknown" } else { other }).to_owned(), Tone::Risk),
    }
}

/// React `plainOutput`: color codes go, and a carriage return keeps only the last write of its
/// line (a progress bar), as a terminal shows it.
pub fn plain_output(text: &str) -> String {
    let clean = strip_ansi(&text.replace("\r\n", "\n"));
    if !clean.contains('\r') {
        return clean;
    }
    clean.split('\n').map(|line| line.split('\r').rev().find(|p| !p.is_empty()).unwrap_or("")).collect::<Vec<_>>().join("\n")
}

/// React `ANSI`: CSI sequences, OSC sequences (ended by BEL or ESC \), and two-byte escapes.
fn strip_ansi(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut it = s.chars().peekable();
    while let Some(c) = it.next() {
        if c != '\x1b' {
            out.push(c);
            continue;
        }
        match it.peek().copied() {
            Some('[') => {
                // Parameter bytes, middle bytes, then one final byte. Other text is output and stays.
                let mut end = it.clone();
                end.next();
                while end.next_if(|n| ('0'..='?').contains(n)).is_some() {}
                while end.next_if(|n| (' '..='/').contains(n)).is_some() {}
                if end.next().is_some_and(|n| ('@'..='~').contains(&n)) {
                    it = end;
                } else {
                    out.push(c);
                }
            }
            Some(']') => {
                it.next();
                // With no end mark only the two start bytes go: the text after them is output.
                let mut end = it.clone();
                let mark = end.find(|n| matches!(n, '\x07' | '\x1b'));
                if mark == Some('\x07') || (mark.is_some() && end.next() == Some('\\')) {
                    it = end;
                }
            }
            Some(n) if ('@'..='Z').contains(&n) || ('\\'..='_').contains(&n) => {
                it.next();
            }
            _ => out.push(c),
        }
    }
    out
}

/// The open command: the target of a click, when it belongs to the active chat.
struct Target {
    id: String,
    command: String,
    output: String,
}

fn target<S: ShellHost>(s: &S) -> Option<Target> {
    let v = s.shell().local(OPEN_PROCESS).filter(|v| v.is_object())?;
    let sid = s.shell().active.as_deref().unwrap_or("");
    if v.get("for").and_then(Value::as_str).is_some_and(|f| f != sid) {
        return None;
    }
    let f = |k: &str| v.get(k).and_then(Value::as_str).unwrap_or_default().to_owned();
    Some(Target { id: f("id"), command: f("command"), output: f("output") })
}

/// Opens the detail of a command in the active chat (React `selectProcess`), and asks for its
/// output.
pub fn select<S: ShellHost>(s: &mut S, id: &str, command: &str, output: &str) {
    let sid = s.shell().active.clone().unwrap_or_default();
    s.act(Action::ForgetPost(BACKGROUND.into()));
    s.act(Action::ForgetPost(STOP.into()));
    s.act(Action::Local(OPEN_PROCESS.into(), json!({ "id": id, "command": command, "output": output, "for": sid })));
}

/// The output reply of `job`: the facts of the record, and its text. `Err` when the backend has
/// no live record (a restart, a pruned job: HTTP 404). After another failed read the last text
/// stays, and the next poll tries again.
fn output<S: ShellHost>(s: &S, job: &str) -> Option<Result<(Process, String), ()>> {
    let path = output_path(job);
    output_reply(s.shell().get(&path), s.shell().get_error(&path))
}

fn output_reply(reply: Option<&Value>, error: Option<&str>) -> Option<Result<(Process, String), ()>> {
    if error.is_some_and(|e| e.contains("HTTP 404:")) {
        return Some(Err(()));
    }
    let v = reply?;
    let facts = Process::from_api(v)?;
    Some(Ok((facts, v.get("text").and_then(Value::as_str).unwrap_or_default().to_owned())))
}

/// True when the last control press was on the shown command `id`.
fn acted_on(acted: Option<&Value>, id: Option<&str>) -> bool {
    id.is_some() && acted.and_then(Value::as_str) == id
}

/// The refusal of a control (React `processAction`): 409 or 404 is the race with the command.
/// Another error shows as it is.
fn notice<S: ShellHost>(s: &S) -> Option<String> {
    for (path, refused) in [(BACKGROUND, "The command is no longer a running foreground command."), (STOP, "The command is not running.")] {
        match s.shell().posted(path) {
            Some(Ok(v)) if v.get("ok").and_then(Value::as_bool) == Some(false) => return Some(refused.into()),
            Some(Err(e)) if e.contains("HTTP 409:") || e.contains("HTTP 404:") => return Some(refused.into()),
            Some(Err(e)) => return Some(e.clone()),
            _ => {}
        }
    }
    None
}

// ---------------------------------------------------------------------------------------------
// Look.

fn sans(size: f32, w: f32, lh: f32) -> TextStyle {
    ui(size, w).lh(lh).tracking(rem(0.0040625))
}
fn code(size: f32, lh: f32) -> TextStyle {
    mono(size, 400.0).lh(lh).tracking(-size * 0.0085)
}
fn wide(size: f32, w: f32, lh: f32) -> TextStyle {
    ui(size, w).lh(lh).tracking(size * 0.05)
}

/// `transition-colors` with `duration-fast` and the one easing curve.
fn fade() -> Anim {
    let [a, b, c, d] = tokens::EASE;
    Anim::new(Curve::tween(tokens::DURATION_FAST, Easing::cubic(a, b, c, d)))
}

/// `animate-spin`: one turn each second.
fn spin() -> rune::LoopSpec {
    rune::LoopSpec::rotation(1.0)
}

macro_rules! lucide {
    ($id:ident, $name:literal, $body:literal) => {
        static $id: Icon = Icon {
            name: $name,
            view: 24.0,
            body: concat!(r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">"#, $body, "</g>"),
        };
    };
}

lucide!(TERMINAL_SQUARE, "lucide-square-terminal", r#"<path d="m7 11 2-2-2-2"/><path d="M11 13h4"/><rect width="18" height="18" x="3" y="3" rx="2" ry="2"/>"#);
lucide!(LOADER, "lucide-loader-circle", r#"<path d="M21 12a9 9 0 1 1-6.219-8.56"/>"#);
lucide!(CHECK, "lucide-circle-check", r#"<circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/>"#);
lucide!(X_CIRCLE, "lucide-circle-x", r#"<circle cx="12" cy="12" r="10"/><path d="m15 9-6 6"/><path d="m9 9 6 6"/>"#);
lucide!(CHEVRON_LEFT, "lucide-chevron-left", r#"<path d="m15 18-6-6 6-6"/>"#);
lucide!(CHEVRON_DOWN, "lucide-chevron-down", r#"<path d="m6 9 6 6 6-6"/>"#);
lucide!(CHEVRON_RIGHT, "lucide-chevron-right", r#"<path d="m9 18 6-6-6-6"/>"#);
lucide!(ARROW_DOWN_TO_LINE, "lucide-arrow-down-to-line", r#"<path d="M12 17V3"/><path d="m6 11 6 6 6-6"/><path d="M19 21H5"/>"#);
lucide!(SQUARE, "lucide-square", r#"<rect width="18" height="18" x="3" y="3" rx="2"/>"#);

/// The status icon of a row (React `StatusIcon`, 12 px).
fn status_icon(key: &str, tone: Tone) -> El {
    let c = colors();
    match tone {
        Tone::Running => icon(&LOADER, 12.0).key(key.to_owned()).color(c.accent).looping(spin()),
        Tone::Good => icon(&CHECK, 12.0).key(key.to_owned()).color(c.good),
        Tone::Risk => icon(&X_CIRCLE, 12.0).key(key.to_owned()).color(c.risk),
    }
}

fn border(key: &str, tone: Color) -> El {
    el().key(key.to_owned()).w_full().h(1.0).fill(tone)
}

// ---------------------------------------------------------------------------------------------
// View.

pub fn view<S: ShellHost>(s: &S) -> El {
    let sid = s.shell().active.clone().unwrap_or_default();
    let body = match target(s) {
        Some(t) => detail(s, &t),
        None => list(s),
    };
    col().key(format!("processes-panel-{sid}")).w_full().h_full().child(body)
}

/// React `ProcessesPane` with no selection: the header, then the rows.
fn list<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let rows = rows(s.shell());
    let loaded = s.shell().get(PROCESSES).is_some() || s.shell().get_error(PROCESSES).is_some();
    let running = rows.iter().filter(|r| r.running).count();
    let title = row()
        .key("processes-title")
        .gap(rem(0.375))
        .center_y()
        .child(icon(&TERMINAL_SQUARE, 11.0).key("processes-title-icon").color(c.accent))
        .child(text("PROCESSES").key("processes-title-text").font(wide(10.0, 500.0, 15.0)).color(c.faint).single_line());
    let count = text(if running > 0 { format!("{running} running") } else { String::new() }).key("processes-running").font(sans(10.0, 400.0, 15.0)).color(c.faint).single_line();
    let header = col()
        .key("processes-header")
        .w_full()
        .child(row().key("processes-header-row").w_full().px(rem(0.75)).py(rem(0.5)).center_y().child(title).child(el().key("processes-header-gap").grow(1.0)).child(count))
        .child(border("processes-header-border", c.edge));
    let mut content = col().key("processes-content").w_full();
    if let Some(e) = s.shell().get_error(PROCESSES) {
        content = content.child(text(e.to_owned()).key("processes-error").role("alert").font(sans(10.5, 400.0, 15.75)).color(c.risk).wrap().w_full().px(rem(0.75)).py(rem(0.5)));
    }
    let now = s.shell().now;
    if !rows.is_empty() {
        // Owner change (2026-12-21): the running commands, then one closed "Finished" row.
        let mut ul = col().key("processes-list").role("list").label("Processes").w_full();
        for r in rows.iter().filter(|r| r.running) {
            ul = ul.child(list_row::<S>(r, now));
        }
        let done: Vec<&Process> = rows.iter().filter(|r| !r.running).collect();
        if !done.is_empty() {
            let open = s.shell().local(SHOW_FINISHED).and_then(Value::as_bool).unwrap_or(false);
            ul = ul.child(finished_row::<S>(&done, open));
            if open {
                for r in done {
                    ul = ul.child(list_row::<S>(r, now));
                }
            }
        }
        content = content.child(ul);
    } else if loaded {
        content = content.child(
            row().key("processes-empty").w_full().px(rem(0.75)).py(rem(1.5)).center().child(text("No commands in this chat yet.").key("processes-empty-text").font(sans(11.0, 400.0, 16.5)).color(c.faint).single_line()),
        );
    }
    let scroll = col().key("processes-scroll").w_full().grow(1.0).min_h(0.0).scroll(rune::ScrollSpec::default()).child(content);
    col().key("processes-list-view").w_full().h_full().child(header).child(scroll)
}

/// "Finished 23", with "2 failed" when some did not end well, so a closed list hides no failure.
fn finished_row<S: ShellHost>(done: &[&Process], open: bool) -> El {
    let c = colors();
    let failed = failures(done);
    let note = format!("{failed} failed");
    let mut b = row()
        .key("processes-finished")
        .role("button")
        .label(if failed > 0 { format!("Finished, {}, {note}", done.len()) } else { format!("Finished, {}", done.len()) })
        .expanded(open)
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .w_full()
        .px(rem(0.75))
        .py(rem(0.5))
        .gap(rem(0.5))
        .center_y()
        .hover_fill(c.panel2.alpha(0.5))
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .on_press(move |s: &mut S, _tx: &mut Tx| s.act(Action::Local(SHOW_FINISHED.into(), json!(!open))))
        .child(icon(if open { &CHEVRON_DOWN } else { &CHEVRON_RIGHT }, 12.0).key("chevron").color(c.faint).group_color(c.muted))
        .child(text("Finished").key("text").font(sans(11.0, 400.0, 16.5)).color(c.muted).group_color(c.txt).single_line())
        .child(text(done.len().to_string()).key("count").font(sans(11.0, 400.0, 16.5)).color(c.faint).single_line());
    if failed > 0 {
        b = b.child(el().key("gap").grow(1.0)).child(text(note).key("failed").font(sans(10.0, 400.0, 15.0)).color(c.risk).single_line());
    }
    col().key("processes-finished-box").w_full().child(b).child(border("border", c.edge.alpha(0.6)))
}

/// The commands that failed or ran out of time. A command that the user stopped is no failure.
fn failures(done: &[&Process]) -> usize {
    done.iter().filter(|p| matches!(p.state.as_str(), "failed" | "timeout" | "truncated")).count()
}

/// What the model wrote about the command, or its short form.
fn title_of(command: &str, note: &str, running: bool) -> String {
    command_title::title(command, note, running).text()
}

/// React `ProcessList` row: the status icon, what the command does (React: the command, mono)
/// over the status and the elapsed time, and a chevron.
fn list_row<S: ShellHost>(r: &Process, now: f64) -> El {
    let c = colors();
    let (label, tone) = status(r);
    let (job, command) = (r.job_id.clone(), r.command.clone());
    let lines = col()
        .key("lines")
        .min_w(0.0)
        .grow(1.0)
        .shrink()
        .child(text(title_of(&r.command, &r.note, r.running)).key("command").font(sans(12.0, 400.0, 18.0)).color(c.txt).single_line().truncate().w_full())
        .child(text(format!("{label} \u{b7} {}", format_elapsed(r.elapsed(now)))).key("status").font(sans(10.0, 400.0, 15.0)).color(c.faint).single_line().truncate().w_full());
    col()
        .key(format!("process-{}", r.job_id))
        .w_full()
        .child(
            row()
                .key("button")
                .role("button")
                .label(format!("{} \u{b7} {label}", r.command))
                .help(r.command.clone())
                .focusable(true)
                .cursor(rune::Cursor::Pointer)
                .w_full()
                .px(rem(0.75))
                .py(rem(0.5))
                .gap(rem(0.5))
                .center_y()
                .hover_fill(c.panel2.alpha(0.5))
                .hover_group_pointer()
                .hover_motion(fade(), fade())
                .on_press(move |s: &mut S, _tx: &mut Tx| select(s, &job, &command, ""))
                .child(status_icon("icon", tone))
                .child(lines)
                .child(icon(&CHEVRON_RIGHT, 12.0).key("chevron").color(c.faint).group_color(c.muted)),
        )
        .child(border("border", c.edge.alpha(0.6)))
}

/// A control button (React `ACTION`): `h-6 px-2 rounded-md border bg-panel2/60 text-ui-10.5`.
fn action<S: ShellHost>(key: &'static str, glyph: &'static Icon, size: f32, label: &str, help: &str, off: bool, path: &'static str, job: &str) -> El {
    let c = colors();
    let job = job.to_owned();
    let mut b = row()
        .key(key)
        .role("button")
        .label(label.to_owned())
        .focusable(!off)
        .cursor(if off { rune::Cursor::Default } else { rune::Cursor::Pointer })
        .h(rem(1.5))
        .px(rem(0.5) + 1.0)
        .gap(rem(0.25))
        .center_y()
        .radius(rem(0.375))
        .fill(c.panel2.alpha(0.6))
        .border(1.0, c.edge)
        .child(icon(glyph, size).key("icon").color(c.muted).group_color(c.txt))
        .child(text(label.to_owned()).key("text").font(sans(10.5, 500.0, 15.75)).color(c.muted).group_color(c.txt).single_line());
    if !help.is_empty() {
        b = b.help(help.to_owned());
    }
    if off {
        return b.opacity(0.4);
    }
    b.hover_border(c.edge2).hover_group_pointer().hover_motion(fade(), fade()).on_press(move |s: &mut S, _tx: &mut Tx| {
        if s.shell().is_posting(BACKGROUND) || s.shell().is_posting(STOP) {
            return;
        }
        s.act(Action::ForgetPost(BACKGROUND.into()));
        s.act(Action::ForgetPost(STOP.into()));
        s.act(Action::Local(ACTED.into(), json!(job)));
        s.act(Action::Post { path: path.into(), body: json!({ "job_id": job }) });
    })
}

/// React `ProcessDetail`.
fn detail<S: ShellHost>(s: &S, t: &Target) -> El {
    let c = colors();
    let rows = rows(s.shell());
    let loaded = s.shell().get(PROCESSES).is_some();
    let row_of = match_process(&rows, &t.id).cloned();
    let read = row_of.as_ref().and_then(|r| output(s, &r.job_id));
    let (facts, text_now, snapshot) = match (&read, &row_of) {
        (Some(Ok((f, txt))), _) => (Some(f.clone()), txt.clone(), false),
        (Some(Err(())), r) => (r.clone(), String::new(), true),
        (None, r) => (r.clone(), String::new(), false),
    };
    let no_record = loaded && row_of.is_none();
    let shown = if facts.is_some() && !snapshot { text_now } else { t.output.clone() };
    let command = facts.as_ref().map(|f| f.command.clone()).filter(|c| !c.is_empty()).unwrap_or_else(|| t.command.clone());
    let back = row()
        .key("processes-back")
        .role("button")
        .label("All processes")
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .h(rem(1.5))
        .px(rem(0.375))
        .gap(rem(0.125))
        .center_y()
        .radius(rem(0.375))
        .hover_group_pointer()
        .on_press(|s: &mut S, _tx: &mut Tx| s.act(Action::Local(OPEN_PROCESS.into(), Value::Null)))
        .child(icon(&CHEVRON_LEFT, 12.0).key("icon").color(c.faint).group_color(c.txt))
        .child(text("All processes").key("text").font(sans(10.5, 400.0, 15.75)).color(c.faint).group_color(c.txt).single_line());
    let top = col().key("processes-top").w_full().child(row().key("processes-top-row").w_full().px(rem(0.5)).py(rem(0.375)).center_y().child(back)).child(border("processes-top-border", c.edge));

    let mut head = col().key("processes-head").w_full().px(rem(0.75)).py(rem(0.5)).gap(rem(0.375));
    // What the command does, then the exact command: small, quiet, and whole after a press.
    let live = facts.as_ref().is_some_and(|f| f.running);
    head = head.child(text(title_of(&command, facts.as_ref().map_or("", |f| &f.note), live)).key("processes-what").help(command.clone()).font(sans(12.0, 400.0, 18.0)).color(c.txt).wrap().max_lines(2).w_full());
    let whole = s.shell().local(WHOLE_COMMAND).and_then(Value::as_str) == Some(t.id.as_str());
    // One line has no line breaks: Rune would give the row the height of all of them.
    let shown_command = if whole { command.clone() } else { command.split_whitespace().collect::<Vec<_>>().join(" ") };
    let raw = text(shown_command).key("processes-command").font(code(10.5, 15.75)).color(c.faint).group_color(c.muted);
    let id = t.id.clone();
    head = head.child(
        row()
            .key("processes-command-box")
            .role("button")
            .label(if whole { "Show less of the command" } else { "Show the whole command" })
            .help(if whole { "Show one line".to_owned() } else { command.clone() })
            .expanded(whole)
            .focusable(true)
            .cursor(rune::Cursor::Pointer)
            .w_full()
            .hover_group_pointer()
            .hover_motion(fade(), fade())
            .on_press(move |s: &mut S, _tx: &mut Tx| s.act(Action::Local(WHOLE_COMMAND.into(), if whole { Value::Null } else { json!(id) })))
            // `max-h-48 overflow-y-auto`: a long script does not push the output away.
            .child(if whole {
                col()
                    .key("processes-command-scroll")
                    .w_full()
                    .max_h(rem(12.0))
                    .scroll(rune::ScrollSpec::default())
                    .child(raw.wrap_anywhere().w_full())
            } else {
                raw.single_line().truncate().w_full()
            }),
    );
    if let Some(f) = facts.as_ref().filter(|f| !f.cwd.is_empty()) {
        head = head.child(text(f.cwd.clone()).key("processes-cwd").help(f.cwd.clone()).font(code(10.0, 15.0)).color(c.faint).single_line().truncate().w_full());
    }
    let mut line = row().key("processes-facts").w_full().gap(rem(0.75)).center_y();
    if let Some(f) = &facts {
        let (label, tone) = status(f);
        line = line
            .child(row().key("processes-status").gap(rem(0.25)).center_y().child(status_icon("icon", tone)).child(text(label).key("text").font(sans(10.5, 400.0, 15.75)).color(c.muted).single_line()))
            .child(text(format_elapsed(f.elapsed(s.shell().now))).key("processes-elapsed").font(sans(10.5, 400.0, 15.75)).color(c.muted).single_line());
    } else if no_record {
        line = line.child(text("No live record. This shows the output that the transcript holds.").key("processes-no-record").font(sans(10.5, 400.0, 15.75)).color(c.faint).wrap().w_full());
    } else {
        line = line.child(text("Loading...").key("processes-loading").font(sans(10.5, 400.0, 15.75)).color(c.faint).single_line());
    }
    head = head.child(line);
    if let Some(f) = facts.as_ref().filter(|f| f.can_background || f.can_stop) {
        let (moving, stopping) = (s.shell().is_posting(BACKGROUND), s.shell().is_posting(STOP));
        let off = moving || stopping;
        let mut buttons = row().key("processes-actions").gap(rem(0.375)).center_y();
        if f.can_background {
            let label = if moving { "Moving..." } else { "Run in background" };
            buttons = buttons.child(action::<S>("processes-background", &ARROW_DOWN_TO_LINE, 11.0, label, "Keep the command running and let the pilot continue", off, BACKGROUND, &f.job_id));
        }
        if f.can_stop {
            let label = if stopping { "Stopping..." } else { "Stop" };
            buttons = buttons.child(action::<S>("processes-stop", &SQUARE, 10.0, label, "", off, STOP, &f.job_id));
        }
        head = head.child(buttons);
    }
    let id = facts.as_ref().map(|f| f.job_id.as_str());
    if let Some(msg) = notice(s).filter(|_| acted_on(s.shell().local(ACTED), id)) {
        head = head.child(text(msg).key("processes-notice").role("alert").font(sans(10.5, 400.0, 15.75)).color(c.risk).wrap().w_full());
    }
    let head = col().key("processes-head-box").w_full().child(head).child(border("processes-head-border", c.edge));

    let running = facts.as_ref().is_some_and(|f| f.running);
    let plain = plain_output(&shown);
    let body = if plain.is_empty() {
        text(if running { "Waiting for output..." } else { "No output." }).key("processes-output-empty").font(code(11.0, 17.875)).color(c.faint).wrap().w_full()
    } else {
        text(plain).key("processes-output-text").font(code(11.0, 17.875)).color(c.txt).wrap().selectable(true).w_full()
    };
    let out = col()
        .key(format!("processes-output-{}", t.id))
        .role("log")
        .label("Command output")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .fill(c.bg)
        .scroll(rune::ScrollSpec::stick_bottom())
        .child(col().key("processes-output-pad").w_full().px(rem(0.75)).py(rem(0.5)).child(body));
    col().key("processes-detail").w_full().h_full().child(top).child(head).child(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row_of(job: &str, action: &str) -> Process {
        Process { job_id: job.into(), action_id: action.into(), ..Default::default() }
    }

    #[test]
    fn a_closed_finished_list_counts_its_failures() {
        let p = |state: &str| Process { state: state.into(), ..Process::default() };
        let all = [p("completed"), p("failed"), p("timeout"), p("cancelled"), p("truncated")];
        assert_eq!(failures(&all.iter().collect::<Vec<_>>()), 3);
    }

    #[test]
    fn a_failed_read_keeps_the_last_output() {
        let reply = json!({"job_id": "j1", "command": "make", "running": true, "text": "step 1\n"});
        let shown = |error: Option<&str>| output_reply(Some(&reply), error).map(|r| r.map(|(_, text)| text));
        assert_eq!(shown(None), Some(Ok("step 1\n".into())));
        assert_eq!(shown(Some("/api/processes/output: timeout")), Some(Ok("step 1\n".into())));
        assert_eq!(shown(Some("/api/processes/output: HTTP 404: not_found")), Some(Err(())));
        assert_eq!(output_reply(None, Some("timeout")), None);
    }

    #[test]
    fn the_detail_shows_the_whole_command() {
        let reply = json!({"job_id": "j1", "command": "make a...", "full_command": "make a\nmake b", "text": ""});
        assert_eq!(output_reply(Some(&reply), None).unwrap().unwrap().0.command, "make a\nmake b");
    }

    #[test]
    fn a_refusal_shows_only_on_its_command() {
        let acted = json!("j1");
        assert!(acted_on(Some(&acted), Some("j1")));
        assert!(!acted_on(Some(&acted), Some("j2")));
        assert!(!acted_on(Some(&acted), None));
        assert!(!acted_on(None, Some("j1")));
    }

    #[test]
    fn a_click_finds_its_row_by_job_or_card_id() {
        let rows = [row_of("j1", "call_a"), row_of("j2", "sid/u3/call_b")];
        assert_eq!(match_process(&rows, "j2").map(|r| r.job_id.as_str()), Some("j2"));
        assert_eq!(match_process(&rows, "call_a").map(|r| r.job_id.as_str()), Some("j1"));
        assert_eq!(match_process(&rows, "call_b").map(|r| r.job_id.as_str()), Some("j2"));
        assert!(match_process(&rows, " ").is_none());
        assert!(match_process(&rows, "nope").is_none());
    }

    #[test]
    fn elapsed_reads_as_react() {
        assert_eq!(format_elapsed(4.9), "4s");
        assert_eq!(format_elapsed(125.0), "2m 05s");
        assert_eq!(format_elapsed(3720.0), "1h 02m");
        assert_eq!(format_elapsed(-3.0), "0s");
    }

    #[test]
    fn status_labels_say_the_state() {
        let p = |state: &str, code: Option<i64>, background: bool| Process { state: state.into(), exit_code: code, background, ..Default::default() };
        assert_eq!(status(&p("running", None, false)), ("Running".into(), Tone::Running));
        assert_eq!(status(&p("running", None, true)).0, "Running in background");
        assert_eq!(status(&p("completed", Some(0), false)), ("Exit 0".into(), Tone::Good));
        assert_eq!(status(&p("failed", Some(2), false)).0, "Failed \u{b7} exit 2");
        assert_eq!(status(&p("failed", None, false)).0, "Failed");
        assert_eq!(status(&p("cancelled", None, false)).0, "Stopped");
        assert_eq!(status(&p("timeout", None, false)).0, "Timed out");
        assert_eq!(status(&p("truncated", None, false)).0, "Output cap hit");
    }

    #[test]
    fn output_drops_color_and_keeps_the_last_write_of_a_line() {
        assert_eq!(plain_output("\x1b[31mred\x1b[0m ok\r\n"), "red ok\n");
        assert_eq!(plain_output("10%\r50%\r100%\ndone"), "100%\ndone");
        assert_eq!(plain_output("a\r\x1b]0;title\x07b"), "b");
        assert_eq!(plain_output("x\ry\r"), "y");
        // A title that never ends hides no text.
        assert_eq!(plain_output("a\x1b]b\nc\x1b[0md"), "ab\ncd");
        // A CSI that is not whole is text, as in React.
        assert_eq!(plain_output("a\x1b[1\nb\x1b[?25l"), "a\x1b[1\nb");
    }
}
