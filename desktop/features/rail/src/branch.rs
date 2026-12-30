//! The BRANCHES section of the rail: the branch list of `GET /api/workspaces`, a press that checks
//! out a branch or opens its worktree, New branch, Prune, and the resize grip.
//! React sources: `LeftRail.tsx` (`switchWs`, `openWorktreeBranch`, `newWs`,
//! `pruneEditBranches`, the Branches `Section`) and `leftRailBranches.ts`.

use crate::fork::backend_error;
use crate::{
    BRUSH, CHECK, FOLDER_GIT, GIT_BRANCH, LOADER, OPEN_WORKSPACE, PLUS, WORKSPACE, caps_font, check_ink, empty_line, faint, fade,
    focus, folder_font, home_dir, line, muted, r, same_path, workspace,
};
use marionette_ui::modal::{self, Spec};
use marionette_ui::shell::STORAGE_PREFIX;
use marionette_ui::tokens::{self, colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::{El, Icon, MessageDialog, Tx, col, el, icon, row, spacer, text};
use serde_json::{Value, json};

/// `api.workspaces()`: the branches of the open workspace (`cfg.repo`).
pub const WORKSPACES: &str = "/api/workspaces";
/// `api.switchWorkspace(name, {allow_dirty})`.
const SWITCH: &str = "/api/workspaces/switch";
/// `api.createWorkspace(name)`.
const CREATE: &str = "/api/workspaces/create";
/// `api.pruneEditBranches(repo)`.
const PRUNE: &str = "/api/worktrees/prune-edit-branches";

/// `shell.local` key: the branch action in flight, `{kind, name, allow_dirty?, path?}`. `kind` is
/// `switch`, `worktree` (an open of a linked worktree) or `create`. React `swapping` is its name.
const OP: &str = "rail.branch_op";
/// `shell.local` key: true while the prune post runs (React `pruningBranches`).
const PRUNING: &str = "rail.pruning";
/// The modal id and the field of the New branch prompt (React `prompt(...)`).
const NEW_MODAL: &str = "rail-new-branch";
const NEW_FIELD: &str = "rail.new_branch";
const NEW_INPUT: &str = "rail-new-branch-input";
/// The window layer of the prompt.
const DIALOG: rune::OverlayTarget = rune::OverlayTarget::new("marionette.rail.branch_dialog");

/// `BRANCHES_HEIGHT_KEY`, `BRANCHES_DEFAULT_HEIGHT`, `BRANCHES_MIN_HEIGHT`,
/// `BRANCHES_PROJECTS_RESERVE` (px).
pub const HEIGHT_KEY: &str = "pmharness.leftRail.branchesHeight.v1";
const DEFAULT_H: f32 = 140.0;
const MIN_H: f32 = 90.0;
const PROJECTS_RESERVE: f32 = 160.0;
/// `shell.local` key: the list height while the grip drags (saved to [`HEIGHT_KEY`] at the end).
const DRAG_H: &str = "rail.branches_h";

/// One row of `GET /api/workspaces` (`Workspace` of `lib/api.ts`).
#[derive(Debug, PartialEq)]
pub struct Branch {
    pub name: String,
    pub current: bool,
    pub dirty: bool,
    /// The sibling worktree where this branch is checked out.
    pub worktree: Option<String>,
}

/// Reads the branch list: `/api/workspaces` answers `[{name, branch, active, dirty,
/// worktree_path}]`. The `{branches: [...]}` shape and `current` are also read. Stale local
/// release rows do not show (`filterBranchWorkspaces` with no origin list).
pub fn branch_list(v: Option<&Value>) -> Vec<Branch> {
    let Some(v) = v else { return Vec::new() };
    let current = v.get("current").and_then(Value::as_str).unwrap_or_default();
    let Some(items) = v.as_array().or_else(|| v.get("branches").and_then(Value::as_array)) else { return Vec::new() };
    items
        .iter()
        .filter_map(|b| {
            let name = b.as_str().or_else(|| b.get("name").and_then(Value::as_str))?;
            let flag = ["active", "current", "is_current"].iter().find_map(|k| b.get(*k).and_then(Value::as_bool));
            let worktree = b.get("worktree_path").and_then(Value::as_str).filter(|p| !p.is_empty()).map(str::to_owned);
            let dirty = b.get("dirty").and_then(Value::as_bool).unwrap_or(false);
            Some(Branch { name: name.to_owned(), current: flag.unwrap_or(name == current), dirty, worktree })
        })
        .filter(|b| !is_stale_release(b))
        .collect()
}

/// `isStaleLocalReleaseBranch` with no origin list: `dest`, `absorb/*` and `release/v0.9.*`
/// rows that are not the checkout.
fn is_stale_release(b: &Branch) -> bool {
    !b.current && (b.name == "dest" || b.name.starts_with("absorb/") || b.name.starts_with("release/v0.9."))
}

/// The tag of a linked branch: `worker`, `edit`, `worktree`, or none.
pub fn link_kind(b: &Branch) -> Option<&'static str> {
    if b.name.starts_with("pmworker-") {
        Some("worker")
    } else if b.name.starts_with("pmedit-") {
        Some("edit")
    } else if b.worktree.is_some() {
        Some("worktree")
    } else {
        None
    }
}

/// The kind in the "Opened <kind> worktree" notice (`openWorktreeBranch`).
fn open_kind(name: &str) -> &'static str {
    if name.starts_with("pmworker-") {
        "worker"
    } else if name.starts_with("pmedit-") {
        "edit"
    } else {
        "linked"
    }
}

/// The next step after a reply of `POST /api/workspaces/switch` (`switchWs`).
#[derive(Debug, PartialEq)]
pub enum SwitchStep {
    /// The checkout worked.
    Done,
    /// The tree has tracked changes: ask with this text, then post again with `allow_dirty`.
    AskDirty(String),
    /// The branch is busy in another worktree: open that folder.
    OpenWorktree(String),
    /// A toast with this text.
    Fail(String),
}

/// `switchWs` after the reply `v` of a switch to `name`.
pub fn switch_step(v: &Value, name: &str, allow_dirty: bool) -> SwitchStep {
    if v.get("ok").and_then(Value::as_bool) != Some(false) {
        return SwitchStep::Done;
    }
    if !allow_dirty && v["dirty"].as_bool() == Some(true) {
        let paths: Vec<&str> = v["dirty_paths"].as_array().map(|a| a.iter().filter_map(Value::as_str).collect()).unwrap_or_default();
        let hint = if paths.is_empty() {
            String::new()
        } else {
            let more = if paths.len() > 8 { format!("\n(+{} more)", paths.len() - 8) } else { String::new() };
            format!("\n\nTracked changes:\n{}{more}", paths[..paths.len().min(8)].join("\n"))
        };
        return SwitchStep::AskDirty(format!(
            "Uncommitted tracked changes in this repo. Switch branch anyway? (may fail if checkout would overwrite files){hint}"
        ));
    }
    if v["worktree_busy"].as_bool() == Some(true)
        && let Some(p) = v["worktree_path"].as_str().filter(|p| !p.is_empty())
    {
        return SwitchStep::OpenWorktree(p.to_owned());
    }
    SwitchStep::Fail(v["error"].as_str().filter(|e| !e.is_empty()).map_or_else(|| format!("Could not switch to {name}"), str::to_owned))
}

/// The toast after the reply of a prune (`pruneEditBranches`).
pub fn prune_message(v: &Value) -> String {
    let count = v["count"].as_u64().unwrap_or(0);
    let head = match count {
        0 => "No unused edit or leftover release branches to prune".to_owned(),
        1 => "Pruned 1 unused branch".to_owned(),
        n => format!("Pruned {n} unused branches"),
    };
    let skipped: Vec<String> = v["skipped"]
        .as_array()
        .map(|a| {
            a.iter()
                .map(|item| {
                    let at = item["path"].as_str().filter(|p| !p.is_empty()).or_else(|| item["branch"].as_str()).unwrap_or("");
                    format!("{at} ({})", item["reason"].as_str().unwrap_or(""))
                })
                .collect()
        })
        .unwrap_or_default();
    if skipped.is_empty() { head } else { format!("{head}; kept {}: {}", skipped.len(), skipped.join("; ")) }
}

/// `loadBranchesHeight`: the saved height, at least the minimum and at most 40% of the window
/// height. A missing or bad value gives the default.
pub fn saved_height(v: Option<&Value>, window_h: f32) -> f32 {
    let n = match v {
        Some(Value::Number(n)) => n.as_f64(),
        Some(Value::String(t)) => t.trim().parse::<f64>().ok(),
        _ => None,
    };
    match n.map(|n| n.trunc() as f32) {
        Some(n) if n.is_finite() && n > 0.0 => n.max(MIN_H).min(MIN_H.max((window_h * 0.4).round())),
        _ => DEFAULT_H,
    }
}

/// `getMaxBranchesHeight`: the rail height under the top chrome, less the room of the projects.
fn max_height() -> f32 {
    let (_, window_h) = tokens::viewport();
    // The top bar, the four nav rows with `pb-2`, and the tabs (`pt-2`, `h-8`).
    let top = crate::TOP_H + 4.0 * r(2.0) + r(0.5) + 1.0 + r(0.5) + r(2.0) + 1.0;
    MIN_H.max(window_h - top - PROJECTS_RESERVE)
}

/// `branchesHeightFromPointerDelta`.
pub fn height_from_delta(start: f32, dy: f32, max: f32) -> f32 {
    (start + dy).max(MIN_H).min(max)
}

fn list_height<S: ShellHost>(s: &S) -> f32 {
    let shell = s.shell();
    if let Some(h) = shell.local(DRAG_H).and_then(Value::as_f64) {
        return h as f32;
    }
    let saved = saved_height(shell.local(&format!("{STORAGE_PREFIX}{HEIGHT_KEY}")), tokens::viewport().1);
    saved.min(max_height()).max(MIN_H)
}

fn local<'a, S: ShellHost>(s: &'a S, k: &str) -> Option<&'a Value> {
    s.shell().local(k).filter(|v| !v.is_null())
}

fn set<S: ShellHost>(s: &mut S, k: &str, v: Value) {
    s.act(Action::Local(k.into(), v));
}

fn current_repo<S: ShellHost>(s: &S) -> String {
    workspace(s.shell().get(WORKSPACE), &home_dir()).current
}

/// `switchWs(name)`: the checkout of a branch, or the open of its worktree.
fn switch<S: ShellHost>(s: &mut S, b: &Branch) {
    if b.current || local(s, OP).is_some() {
        return;
    }
    match &b.worktree {
        Some(path) => open_worktree(s, &b.name, path),
        None => {
            let repo = current_repo(s);
            post_switch(s, &b.name, &repo, false);
        }
    }
}

/// `repo` is the folder of the press: the backend refuses the switch when another one is open.
fn post_switch<S: ShellHost>(s: &mut S, name: &str, repo: &str, allow_dirty: bool) {
    set(s, OP, json!({"kind": "switch", "name": name, "repo": repo, "allow_dirty": allow_dirty}));
    s.act(Action::ForgetPost(SWITCH.into()));
    s.act(Action::Post { path: SWITCH.into(), body: json!({"name": name, "repo": repo, "allow_dirty": allow_dirty}) });
}

/// `openWorktreeBranch`: the app opens the folder (`follow_open_folder`). The notice shows when
/// the open worked.
fn open_worktree<S: ShellHost>(s: &mut S, name: &str, path: &str) {
    if s.shell().is_posting(OPEN_WORKSPACE) {
        return;
    }
    set(s, OP, json!({"kind": "worktree", "name": name, "path": path}));
    s.act(Action::Post { path: OPEN_WORKSPACE.into(), body: json!({"path": path}) });
}

/// `pruneEditBranches`: a confirm, then the post. Nothing while a prune runs or with no folder.
fn prune<S: ShellHost>(s: &mut S) {
    let repo = current_repo(s);
    if repo.is_empty() || local(s, PRUNING).is_some() {
        return;
    }
    let ask = format!(
        "Prune unused local edit/worker and leftover branches in {repo}? Eligible clean release worktrees may be removed. Dirty, locked, active, and other attached worktrees are kept."
    );
    if MessageDialog::warning(ask).ok_cancel("OK", "Cancel").show() != Some(0) {
        return;
    }
    set(s, PRUNING, json!(repo));
    s.act(Action::ForgetPost(PRUNE.into()));
    s.act(Action::Post { path: PRUNE.into(), body: json!({"repo": repo}) });
}

/// The New branch prompt opens with an empty field.
fn open_new<S: ShellHost>(s: &mut S, tx: &mut Tx) {
    *s.field_mut(NEW_FIELD) = rune::TextEdit::new("");
    modal::open_from(s, tx, NEW_MODAL);
    tx.focus_when_shown(NEW_INPUT, false);
}

/// `newWs` after the prompt: an empty name does nothing.
fn submit_new<S: ShellHost>(s: &mut S, tx: &mut Tx) {
    if local(s, OP).is_some() {
        return;
    }
    let name = s.field(NEW_FIELD).map(|f| f.text.clone()).unwrap_or_default();
    modal::close(s, tx.focus_visible() || tx.by_keys());
    if name.is_empty() {
        return;
    }
    set(s, OP, json!({"kind": "create", "name": name}));
    s.act(Action::ForgetPost(CREATE.into()));
    s.act(Action::Post { path: CREATE.into(), body: json!({"name": name}) });
}

/// An element that runs `f` once when it mounts (as `fork::settle`).
fn once<S: ShellHost>(key: String, f: impl Fn(&mut S, &mut Tx) + 'static) -> El {
    el().key(key).size(0.0, 0.0).on_mount(f)
}

/// The elements that apply the replies of the branch posts, each once.
pub fn settle<S: ShellHost>(s: &S) -> Vec<El> {
    let shell = s.shell();
    let mut out = Vec::new();
    if let Some(op) = local(s, OP).cloned() {
        let name = op["name"].as_str().unwrap_or("").to_owned();
        match op["kind"].as_str() {
            Some("switch") if !shell.is_posting(SWITCH) => {
                if let Some(reply) = shell.posted(SWITCH).cloned() {
                    let allow = op["allow_dirty"].as_bool().unwrap_or(false);
                    let repo = op["repo"].as_str().unwrap_or("").to_owned();
                    out.push(once::<S>(format!("rail-switch-settle-{name}-{allow}"), move |s, _tx| {
                        s.act(Action::ForgetPost(SWITCH.into()));
                        set(s, OP, Value::Null);
                        match reply.as_ref().map(|v| switch_step(v, &name, allow)) {
                            Ok(SwitchStep::Done) => s.act(Action::Command("config-changed".into())),
                            Ok(SwitchStep::AskDirty(ask)) => {
                                if MessageDialog::warning(ask).ok_cancel("OK", "Cancel").show() == Some(0) {
                                    post_switch(s, &name, &repo, true);
                                }
                            }
                            Ok(SwitchStep::OpenWorktree(path)) => open_worktree(s, &name, &path),
                            Ok(SwitchStep::Fail(m)) => s.act(Action::Notice(m)),
                            Err(e) => {
                                let m = backend_error(e);
                                s.act(Action::Notice(if m.is_empty() { format!("Could not switch to {name}") } else { m }));
                            }
                        }
                    }));
                }
            }
            Some("worktree") if !shell.is_posting(OPEN_WORKSPACE) => {
                // The app took the reply (`follow_open_folder`): the open worked when the folder
                // is now the current one.
                let path = op["path"].as_str().unwrap_or("").to_owned();
                let opened = same_path(&workspace(shell.get(WORKSPACE), &home_dir()).current, &path);
                out.push(once::<S>(format!("rail-worktree-settle-{name}"), move |s, _tx| {
                    set(s, OP, Value::Null);
                    if opened {
                        s.act(Action::Notice(format!("Opened {} worktree \u{b7} {name}", open_kind(&name))));
                    }
                }));
            }
            Some("create") if !shell.is_posting(CREATE) => {
                if let Some(reply) = shell.posted(CREATE).cloned() {
                    out.push(once::<S>(format!("rail-create-settle-{name}"), move |s, _tx| {
                        s.act(Action::ForgetPost(CREATE.into()));
                        set(s, OP, Value::Null);
                        let fallback = format!("Could not create branch {name}");
                        match &reply {
                            Ok(v) if v["ok"].as_bool() == Some(false) => {
                                s.act(Action::Notice(v["error"].as_str().filter(|e| !e.is_empty()).map_or(fallback, str::to_owned)))
                            }
                            Ok(_) => s.act(Action::Command("config-changed".into())),
                            Err(e) => {
                                let m = backend_error(e);
                                s.act(Action::Notice(if m.is_empty() { fallback } else { m }));
                            }
                        }
                    }));
                }
            }
            _ => {}
        }
    }
    if local(s, PRUNING).is_some()
        && !shell.is_posting(PRUNE)
        && let Some(reply) = shell.posted(PRUNE).cloned()
    {
        out.push(once::<S>("rail-prune-settle".into(), move |s, _tx| {
            s.act(Action::ForgetPost(PRUNE.into()));
            set(s, PRUNING, Value::Null);
            s.act(Action::Notice(match &reply {
                Ok(v) => prune_message(v),
                Err(e) => {
                    let m = backend_error(e);
                    if m.is_empty() { "Could not prune edit branches".into() } else { m }
                }
            }));
        }));
    }
    out
}

/// `IconBtn`: `text-faint hover:text-txt p-1 rounded hover:bg-panel2/60
/// disabled:opacity-50 disabled:pointer-events-none`.
fn icon_button<S: ShellHost>(key: &'static str, glyph: El, label: &'static str, disabled: bool, on: impl Fn(&mut S, &mut Tx) + 'static) -> El {
    let b = row().key(key).size(crate::ICON_TREE + 2.0 * r(0.25), crate::ICON_TREE + 2.0 * r(0.25)).center().radius(r(0.25)).child(glyph);
    if disabled {
        return b.opacity(0.5).role("button").label(label).disabled(true);
    }
    focus(b)
        .role("button")
        .label(label)
        .help(label)
        .cursor(rune::Cursor::Pointer)
        .hover(colors().panel2.alpha(0.6))
        .hover_group_focus()
        .hover_motion(fade(), fade())
        .on_press(on)
}

/// The BRANCHES section, only for a git folder (`branchRepoInfo?.is_git`).
pub fn section<S: ShellHost>(s: &S) -> Option<El> {
    let shell = s.shell();
    let ws = shell.get(WORKSPACE);
    if ws.and_then(|w| w["is_git"].as_bool()) != Some(true) {
        return None;
    }
    let repo = current_repo(s);
    let pruning = local(s, PRUNING).is_some();
    let swapping = local(s, OP).and_then(|o| o["name"].as_str()).map(str::to_owned);
    let glyph = |g: &'static Icon, spin: bool| {
        let i = icon(g, crate::ICON_TREE).color(faint()).group_color(colors().txt);
        if spin { i.looping(rune::LoopSpec::rotation(1.0)) } else { i }
    };
    let tidy = icon_button::<S>(
        "tidy",
        if pruning { glyph(&LOADER, true) } else { glyph(&BRUSH, false) },
        "Prune unused edit/worker and leftover release branches",
        pruning || repo.is_empty(),
        |s, _tx| prune(s),
    );
    let add = icon_button::<S>("add", glyph(&PLUS, false), "New branch", swapping.is_some(), |s, tx| open_new(s, tx));
    let head = row()
        .key("head")
        .w_full()
        .h(crate::ICON_TREE + 2.0 * r(0.25))
        .px(r(0.375))
        .center_y()
        .child(text("BRANCHES").font(caps_font()).color(faint()).single_line())
        .child(spacer())
        .child(row().gap(r(0.125)).child(tidy).child(add));
    let data = shell.get(WORKSPACES);
    let list = branch_list(data);
    let empty = (data.is_some() && list.is_empty()).then(|| {
        let unborn = ws.and_then(|w| w["head_unborn"].as_bool()).unwrap_or(false);
        empty_line(if unborn { "No commits yet" } else { "No branches" })
    });
    let rows: Vec<El> = list.into_iter().map(|b| branch_row::<S>(b, swapping.as_deref())).collect();
    let height = list_height(s);
    let box_ = col()
        .key("list")
        .w_full()
        .h(height)
        .mt(r(0.375))
        .gap(r(0.125))
        .scroll(rune::ScrollSpec::default())
        .children(rows);
    // The grip: `h-3 mt-0.5 cursor-row-resize`, the bar `w-8 h-0.5 bg-edge/80
    // group-hover:bg-muted/80`. A drag down grows the list.
    let grip = row()
        .key("grip")
        .w_full()
        .h(r(0.75))
        .mt(r(0.125))
        .center()
        .role("separator")
        .label("Resize branches list")
        .cursor(rune::Cursor::ResizeRow)
        .hover_group()
        .child(el().size(r(2.0), r(0.125)).radius(r(0.0625)).fill(colors().edge.alpha(0.8)).group_fill(colors().muted.alpha(0.8)))
        .on_drag(|s: &mut S, d: &mut rune::Drag, _tx: &mut Tx| match d.phase {
            rune::Phase::Down => d.data = list_height(s),
            rune::Phase::Move => {
                let h = height_from_delta(d.data, d.dy, max_height());
                set(s, DRAG_H, json!(h));
            }
            rune::Phase::Up => {
                let h = if d.cancelled() { d.data } else { height_from_delta(d.data, d.dy, max_height()) };
                set(s, &format!("{STORAGE_PREFIX}{HEIGHT_KEY}"), json!(h.round() as i64));
                set(s, DRAG_H, Value::Null);
            }
        });
    Some(
        col().key("branches").w_full().mt(r(0.5)).child(line(colors().edge.alpha(0.25))).child(
            col().w_full().pt(r(1.25) + r(0.125)).px(r(0.5)).child(head).children(empty).child(box_).child(grip),
        ),
    )
}

/// One branch row: `w-full h-7 rounded px-2 mb-0.5 gap-2 text-ui-12`, the active row
/// `bg-accent2/40 text-txt font-semibold`, the others `hover:bg-panel2/60 text-muted`.
fn branch_row<S: ShellHost>(b: Branch, swapping: Option<&str>) -> El {
    let (weight, ink) = if b.current { (600.0, colors().txt) } else { (400.0, muted()) };
    let lead = if swapping == Some(b.name.as_str()) {
        icon(&LOADER, crate::ICON_SMALL).color(ink).looping(rune::LoopSpec::rotation(1.0))
    } else if b.worktree.is_some() {
        icon(&FOLDER_GIT, crate::ICON_SMALL).color(ink).opacity(0.8)
    } else {
        icon(&GIT_BRANCH, crate::ICON_SMALL).color(ink)
    };
    let kind = link_kind(&b);
    let mut r0 = row()
        .key(format!("branch:{}", b.name))
        .w_full()
        .h(r(1.75))
        .px(r(0.5))
        .gap(r(0.5))
        .center_y()
        .radius(r(0.25))
        .child(lead)
        .child(text(b.name.clone()).font(folder_font(weight)).color(ink).truncate().grow(1.0).shrink().min_w(0.0));
    if let Some(k) = kind {
        // `text-ui-9 uppercase tracking-wider text-muted/80`.
        r0 = r0.child(text(k.to_uppercase()).font(tokens::ui(9.0, 400.0).lh(13.5).tracking(0.45)).color(muted().alpha(0.8)).single_line());
    }
    if b.dirty {
        // `w-1.5 h-1.5 rounded-full bg-warn`, title "uncommitted changes".
        r0 = r0.child(el().size(r(0.375), r(0.375)).radius(r(0.1875)).fill(colors().warn).help("uncommitted changes"));
    }
    if b.current {
        r0 = r0.child(icon(&CHECK, crate::ICON_SMALL).color(check_ink()));
    }
    let r0 = if let Some(k) = kind.filter(|_| b.worktree.is_some()) {
        r0.help(format!("Open {k} worktree (separate folder)"))
    } else if b.worktree.is_some() {
        r0.help("Open linked worktree (separate folder)")
    } else {
        r0
    };
    let r0 = if b.current { r0.fill(colors().accent2.alpha(0.4)) } else { r0.hover(colors().panel2.alpha(0.6)).hover_motion(fade(), fade()) };
    focus(r0).role("button").label(b.name.clone()).cursor(rune::Cursor::Pointer).on_press(move |s: &mut S, _tx: &mut Tx| switch(s, &b))
}

/// The New branch prompt over the window, while it is open (React `prompt("New workspace name
/// (creates a git branch):")`).
pub fn dialog<S: ShellHost>(s: &S) -> Option<El> {
    if !modal::is_open_id(s.shell(), NEW_MODAL) {
        return None;
    }
    let c = colors();
    let ask = "New workspace name (creates a git branch):";
    let font = tokens::ui(rem(0.875), 400.0).lh(rem(1.25));
    let edit = s.field(NEW_FIELD).cloned().unwrap_or_default();
    let field = rune::text_input(&edit, font)
        .key(NEW_INPUT)
        .label(ask)
        .color(c.txt)
        .caret(c.txt, c.accent.alpha(0.3))
        .single_line()
        .w_full()
        .min_w(0.0)
        .px(rem(0.5))
        .py(rem(0.375))
        .radius(rem(0.25))
        .fill(c.bg)
        .border(1.0, c.edge)
        .border_layout()
        .on_edit(|s: &mut S| s.field_mut(NEW_FIELD))
        .on_submit(|s: &mut S, tx: &mut Tx| submit_new(s, tx));
    let button = |key: &'static str, label: &'static str, strong: bool, on: fn(&mut S, &mut Tx)| {
        let t = text(label).font(tokens::ui(rem(0.875), if strong { 600.0 } else { 400.0 }).lh(rem(1.25))).color(if strong { c.panel } else { c.txt }).single_line();
        let b = row().key(key).min_h(rem(2.0)).px(rem(0.75)).center_y().radius(rem(0.25)).child(t);
        let b = if strong { b.fill(c.accent) } else { b.border(1.0, c.edge).border_layout().hover(c.panel2) };
        b.role("button").label(label).focusable(true).press_on_return().cursor(rune::Cursor::Pointer).focus_ring(2.0, -2.0, c.accent).on_press(on)
    };
    let actions = row()
        .key("rail-new-branch-actions")
        .w_full()
        .justify_end()
        .gap(rem(0.5))
        .child(button("rail-new-branch-cancel", "Cancel", false, |s, tx| modal::close(s, tx.focus_visible() || tx.by_keys())))
        .child(button("rail-new-branch-ok", "OK", true, submit_new));
    let (window_w, _) = tokens::viewport();
    let (edge, fill) = modal::panel_colors();
    let popup = col()
        .key("rail-new-branch-popup")
        .w(420.0_f32.min(window_w - 32.0))
        .gap(rem(0.75))
        .padding(rem(1.0))
        .radius(rem(0.75))
        .fill(fill)
        .border(1.0, edge)
        .border_layout()
        .child(text(ask).font(font).color(c.txt).wrap())
        .child(field)
        .child(actions);
    let layer = modal::view::<S>(&Spec::new(NEW_MODAL, "New branch"), popup).paint_order(1000);
    Some(el().key("rail-branch-host").size(0.0, 0.0).absolute(0.0, 0.0).portal(DIALOG, layer))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_workspaces_and_hides_stale_release_rows() {
        let v = json!([
            {"name": "main", "branch": "main", "active": true, "dirty": true},
            {"name": "pmedit-1", "branch": "pmedit-1", "active": false, "worktree_path": "/Users/dev/work-edit"},
            {"name": "release/v0.9.1", "active": false},
            {"name": "dest", "active": false},
            {"name": "absorb/x", "active": false},
            {"name": "feature", "active": false, "worktree_path": ""},
        ]);
        let list = branch_list(Some(&v));
        assert_eq!(list.iter().map(|b| b.name.as_str()).collect::<Vec<_>>(), ["main", "pmedit-1", "feature"]);
        assert!(list[0].current && list[0].dirty);
        assert_eq!(list[1].worktree.as_deref(), Some("/Users/dev/work-edit"));
        assert_eq!(link_kind(&list[1]), Some("edit"));
        assert_eq!(link_kind(&list[2]), None);
        // The checkout itself is never hidden.
        assert_eq!(branch_list(Some(&json!([{"name": "dest", "active": true}]))).len(), 1);
        let old = json!({"branches": ["main", "dev"], "current": "dev"});
        assert!(branch_list(Some(&old))[1].current);
        assert!(branch_list(None).is_empty());
    }

    #[test]
    fn switch_reply_steps_follow_switch_ws() {
        assert_eq!(switch_step(&json!({"ok": true}), "dev", false), SwitchStep::Done);
        let paths: Vec<String> = (0..10).map(|i| format!("f{i}")).collect();
        let dirty = json!({"ok": false, "dirty": true, "dirty_paths": paths});
        let SwitchStep::AskDirty(ask) = switch_step(&dirty, "dev", false) else { panic!("asks") };
        assert!(ask.contains("\n\nTracked changes:\nf0\n"));
        assert!(ask.contains("f7\n(+2 more)") && !ask.contains("f8"));
        // A second refusal after the confirm is an error, not a second question.
        assert_eq!(switch_step(&json!({"ok": false, "dirty": true, "error": "x"}), "dev", true), SwitchStep::Fail("x".into()));
        let busy = json!({"ok": false, "worktree_busy": true, "worktree_path": "/Users/dev/wt"});
        assert_eq!(switch_step(&busy, "dev", false), SwitchStep::OpenWorktree("/Users/dev/wt".into()));
        assert_eq!(switch_step(&json!({"ok": false}), "dev", false), SwitchStep::Fail("Could not switch to dev".into()));
        assert_eq!(open_kind("pmworker-3"), "worker");
        assert_eq!(open_kind("topic"), "linked");
    }

    #[test]
    fn a_new_branch_waits_for_the_running_operation() {
        let mut s = crate::tests::Rec::default();
        modal::open(&mut s, NEW_MODAL, None);
        set(&mut s, OP, json!({"kind": "switch", "name": "dev"}));
        submit_new(&mut s, &mut Tx::default());
        assert!(modal::is_open_id(s.shell(), NEW_MODAL), "the dialog keeps the typed name");
    }

    #[test]
    fn prune_message_counts_and_lists_kept_rows() {
        assert_eq!(prune_message(&json!({"count": 0})), "No unused edit or leftover release branches to prune");
        assert_eq!(prune_message(&json!({"count": 1})), "Pruned 1 unused branch");
        let v = json!({"count": 3, "skipped": [{"path": "/w/a", "reason": "dirty"}, {"path": "", "branch": "b", "reason": "locked"}]});
        assert_eq!(prune_message(&v), "Pruned 3 unused branches; kept 2: /w/a (dirty); b (locked)");
    }

    #[test]
    fn branch_height_clamps_like_react() {
        assert_eq!(saved_height(None, 800.0), DEFAULT_H);
        assert_eq!(saved_height(Some(&json!(0)), 800.0), DEFAULT_H);
        assert_eq!(saved_height(Some(&json!("200")), 800.0), 200.0);
        assert_eq!(saved_height(Some(&json!(10)), 800.0), MIN_H);
        assert_eq!(saved_height(Some(&json!(900)), 800.0), 320.0);
        assert_eq!(height_from_delta(140.0, 30.0, 400.0), 170.0);
        assert_eq!(height_from_delta(140.0, -200.0, 400.0), MIN_H);
        assert_eq!(height_from_delta(140.0, 500.0, 400.0), 400.0);
    }
}
