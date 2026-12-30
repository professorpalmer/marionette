//! The chat header: session title, folder switcher and branch. Also the empty-session view
//! ("Marionette", the tag line and the composer in the middle).
//! React sources: `ConversationHeader.tsx`, `WorkspaceChip.tsx`, `TranscriptEmptyState.tsx`,
//! and the empty layout of `ConversationChatColumn.tsx`.
//! Text sizes are px in React (`text-ui-N`). Spacing is Tailwind rem, so it uses `rem`.

use marionette_ui::tokens::{DURATION_FAST, EASE, SANS, colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::tok::TextStyle;
use rune::{
    Align, Anim, Color, Curve, Easing, El, EscapeBand, FileDialogOptions, Icon, OverlayTarget, Side, Tx, col, el,
    icon, row, text,
};
use serde_json::{Value, json};

/// `GET /api/workspace` gives `repo`, `branch`, `is_git`, `recents` and `home`.
const WORKSPACE: &str = "/api/workspace";

/// `api.config(activeSessionId)`: `pilot_ready` and `driver` decide whether Retry shows.
const CONFIG: &str = "/api/config?session_id={session}";

/// `api.config()` with no session: the empty view reads `pilot_ready` from it then.
const CONFIG_ANY: &str = "/api/config";

pub const WANTS: &[&str] = &[WORKSPACE, CONFIG, CONFIG_ANY];

/// `shell.local` key of the open header menu (`"folder"` or nothing).
const MENU: &str = "header.menu";
/// The same-window layer of the header menus. With no host for it, Rune puts the portal on the
/// root layer of the window, above the timeline.
const MENUS: OverlayTarget = OverlayTarget::new("marionette.header.menus");

/// `paddingBottom: 7` and the 1 px bottom border.
const PAD_BOTTOM: f32 = 7.0;
/// `paddingTop: 8`, `paddingLeft/Right: 24` (`TITLEBAR_CHROME_PAD_X_PX`). These are px in React.
const PAD_TOP: f32 = 8.0;
const PAD_X: f32 = 24.0;
/// `TITLEBAR_TRAFFIC_PAD_PX` (`lib/titlebarSafe.ts`). React pads a top strip by
/// `max(24, 120 - left)`, so its content clears the macOS window buttons. The header starts at
/// x = 0 when the rail is closed, and right of the rail (wider than 96 px) when it is open.
const TRAFFIC_PAD: f32 = 120.0;
/// The line box of the title (`lineHeight: 18px`).
const LINE: f32 = 18.0;
/// `gap-2` between the title, the folder and the branch. The folder button has `-mx-1`
/// (`px-1` padding), so the visible gap on each side of it is `0.5rem - 0.25rem`.
fn gap_beside_button() -> f32 {
    rem(0.5) - rem(0.25)
}

/// The body letter spacing, `0.005em`, in px for a font size.
const fn tracking(size: f32) -> f32 {
    size * 0.005
}

/// Session title: `text-ui-12 font-semibold tracking-tight text-txt/90`, `lineHeight: 18px`.
const TITLE: TextStyle = TextStyle::new(12.0, 600.0).family(SANS).lh(18.0).tracking(-0.3);
/// Folder name and branch: `text-ui-11`, body line height 1.5.
const META: TextStyle = TextStyle::new(11.0, 400.0).family(SANS).lh(16.5).tracking(tracking(11.0));
/// A row of the folder menu: `text-ui-11`.
const MENU_ROW: TextStyle = TextStyle::new(11.0, 400.0).family(SANS).lh(16.5).tracking(tracking(11.0));
/// The active row of the folder menu: `font-medium`.
const MENU_ROW_ACTIVE: TextStyle = TextStyle::new(11.0, 500.0).family(SANS).lh(16.5).tracking(tracking(11.0));
/// The path line of a recent folder: `text-ui-9 font-mono`.
const MENU_PATH: TextStyle = TextStyle::new(9.0, 400.0).family(marionette_ui::tokens::MONO).lh(13.5);
/// The "Recents" caption: `text-ui-9 uppercase tracking-wider` (0.05em).
const MENU_CAPTION: TextStyle = TextStyle::new(9.0, 400.0).family(SANS).lh(13.5).tracking(0.45);
/// Empty session heading: `text-ui-15 font-semibold text-txt`.
const EMPTY_TITLE: TextStyle = TextStyle::new(15.0, 600.0).family(SANS).lh(22.5).tracking(tracking(15.0));
/// Tag line: `text-ui-12.5 text-muted`.
const EMPTY_TAG: TextStyle = TextStyle::new(12.5, 400.0).family(SANS).lh(18.75).tracking(tracking(12.5));
/// Lucide icons in the header are 10 x 10.
const ICON: f32 = 10.0;
/// Icons in the folder menu are 12 x 12.
const ROW_ICON: f32 = 12.0;

/// `lucide chevron-down` (spec SVG source).
static CHEVRON_DOWN: Icon = Icon {
    name: "mn-header-chevron-down",
    view: 24.0,
    body: r#"<path d="m6 9 6 6 6-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// `lucide git-branch` (spec SVG source).
static GIT_BRANCH: Icon = Icon {
    name: "mn-header-git-branch",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 6a9 9 0 0 0-9 9V3"/><circle cx="18" cy="6" r="3"/><circle cx="6" cy="18" r="3"/></g>"#,
};

/// `lucide home` (`house.mjs` of the installed lucide-react).
static HOME: Icon = Icon {
    name: "mn-header-home",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 21v-8a1 1 0 0 0-1-1h-4a1 1 0 0 0-1 1v8"/><path d="M3 10a2 2 0 0 1 .709-1.528l7-6a2 2 0 0 1 2.582 0l7 6A2 2 0 0 1 21 10v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></g>"#,
};

/// `lucide folder`.
static FOLDER: Icon = Icon {
    name: "mn-header-folder",
    view: 24.0,
    body: r#"<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// The color change of a hover: `transition-colors duration-fast` with the app easing.
fn hover_anim() -> Anim {
    Anim::new(Curve::tween(DURATION_FAST, Easing::cubic(EASE[0], EASE[1], EASE[2], EASE[3])))
}

/// The last part of a folder path (`/a/b/work` gives `work`).
fn folder_name(path: &str) -> &str {
    path.trim_end_matches(['/', '\\']).rsplit(['/', '\\']).next().filter(|n| !n.is_empty()).unwrap_or(path)
}

/// `workspaceLeafName`: the Home folder shows as "Home", other folders by their last part.
fn leaf_name<'a>(path: &'a str, home: Option<&str>) -> &'a str {
    if home.is_some_and(|h| same_path(h, path)) { "Home" } else { folder_name(path) }
}

/// `normalizeRepoPath`: `/` for `\`, no double or end slash.
fn normalize_path(p: &str) -> String {
    let mut p = p.trim().replace('\\', "/");
    while p.contains("//") {
        p = p.replace("//", "/");
    }
    if p.len() > 3 && p.ends_with('/') {
        p.pop();
    }
    p
}

/// `repoPathsEqual`: the same folder. The case counts on Linux, except in a Windows path.
/// `features/rail/src/lib.rs` has the same rule: change both together.
fn same_path(a: &str, b: &str) -> bool {
    if a.is_empty() || b.is_empty() {
        return false;
    }
    let (a, b) = (normalize_path(a), normalize_path(b));
    let has_drive = |p: &str| matches!(p.as_bytes(), [d, b':', ..] if d.is_ascii_alphabetic());
    let fold = !cfg!(target_os = "linux") || (has_drive(&a) && has_drive(&b));
    a == b || (fold && a.to_lowercase() == b.to_lowercase())
}

fn str_at<'a>(v: Option<&'a Value>, key: &str) -> Option<&'a str> {
    v.and_then(|v| v.get(key)).and_then(Value::as_str).filter(|s| !s.is_empty())
}

fn menu_open<S: ShellHost>(s: &S) -> bool {
    s.shell().local(MENU).and_then(Value::as_str) == Some("folder")
}

fn close_menu<S: ShellHost>(s: &mut S) {
    s.act(Action::Local(MENU.into(), Value::Null));
}

/// `SessionHeading`: the title, the project and the branch of the header.
#[derive(Debug, Default, PartialEq)]
struct Heading {
    title: String,
    project: String,
    branch: String,
}

/// `useSessionHeading` for the active row and the workspace read. The title is
/// `displaySessionListTitle` of the row, empty with no row. A nested session shows its parent
/// project (`workspace_root`), and its branch comes from `session_repo` / `session_branch`. The
/// workspace branch counts only when the workspace folder is the folder of the session.
fn heading(row: Option<&Value>, ws: Option<&Value>) -> Heading {
    let title = row.map(list_title).unwrap_or_default();
    let repo = str_at(row, "repo").or_else(|| str_at(row, "workspace_root")).or_else(|| str_at(ws, "repo")).unwrap_or("");
    let nested = row.and_then(|r| r["nest"]["parent_id"].as_str()).is_some_and(|p| !p.is_empty());
    let root = if nested { str_at(row, "workspace_root").unwrap_or(repo) } else { repo };
    let ws_repo = str_at(ws, "repo").unwrap_or("");
    let branch = match str_at(ws, "session_repo") {
        Some(tree) if same_path(tree, repo) => str_at(ws, "session_branch").unwrap_or(""),
        _ if repo.is_empty() || same_path(ws_repo, repo) => {
            if ws.is_some_and(|w| w["is_git"].as_bool() == Some(true)) { str_at(ws, "branch").unwrap_or("") } else { "" }
        }
        _ => "",
    };
    Heading { title, project: folder_name(root).to_owned(), branch: branch.to_owned() }
}

/// `projectRepeatsTitle`: the title is the project name (case and outer spaces aside).
fn project_repeats_title(title: &str, project: &str) -> bool {
    let t = title.trim().to_lowercase();
    !t.is_empty() && t == project.trim().to_lowercase()
}

/// `isActivityHeadlineText` (`lib/sessionTitleLock.ts`). `features/rail/src/lib.rs` and
/// `features/palette/src/rank.rs` have the same port: a feature crate cannot use another, so
/// change all three together.
fn is_activity_headline(text: &str) -> bool {
    const HEADS: &[&str] = &["investigating", "explored", "diagnosing", "inspecting", "planning", "assessing", "still working", "looking", "thinking", "thought", "worked for"];
    let raw = text.trim();
    if raw.is_empty() {
        return false;
    }
    let low = raw.to_lowercase();
    if low == "stopped" || low == "stopped." {
        return true;
    }
    let word_end = |rest: &str| !rest.chars().next().is_some_and(|c| c.is_alphanumeric() || c == '_');
    let hit = |line: &str| {
        let l = line.to_lowercase();
        if HEADS.iter().any(|h| l.strip_prefix(h).is_some_and(word_end)) {
            return true;
        }
        if let Some(rest) = l.strip_prefix("working..") {
            return !word_end(rest) || rest.strip_prefix('.').is_some_and(|r| !word_end(r));
        }
        let mut it = l.split_whitespace();
        it.next() == Some("ran")
            && it.next().is_some_and(|n| !n.is_empty() && n.chars().all(|c| c.is_ascii_digit()))
            && it.next().is_some_and(|w| w.strip_prefix("command").is_some_and(|r| r.is_empty() || r == "s" || word_end(r.strip_prefix('s').unwrap_or(r))))
    };
    let lines: Vec<&str> = raw.lines().map(str::trim).filter(|l| !l.is_empty()).collect();
    match lines.as_slice() {
        [] => false,
        [one] => hit(one),
        all => {
            let n = all.iter().filter(|l| hit(l)).count();
            n >= 2 || (n == 1 && n == all.len())
        }
    }
}

/// `displaySessionListTitle`: an empty title or an activity headline that the user did not type
/// is "Untitled".
fn list_title(raw: &Value) -> String {
    let user_titled = raw.get("title_user").and_then(Value::as_bool).unwrap_or(false);
    let title = raw.get("title").and_then(Value::as_str).unwrap_or("").trim();
    if title.is_empty() || (!user_titled && is_activity_headline(title)) {
        return "Untitled".into();
    }
    title.to_owned()
}

/// The header bar across the top of the main area.
pub fn view<S: ShellHost>(s: &S) -> El {
    let shell = s.shell();
    let session = shell.active_session();
    let workspace = shell.get(WORKSPACE);
    let c = colors();

    // The diagnostic chrome on the right (`Conversation.tsx`): its height sets the header height,
    // because the header centers its items (`items-center`).
    let chrome = diagnostic_chrome(s);
    let content_h = chrome.as_ref().map_or(LINE, |(_, h)| h.max(LINE));
    let height = PAD_TOP + content_h + PAD_BOTTOM + 1.0;

    // `border-b border-edge/60` across the full width, under the padded content row.
    let frame = |content: El| {
        col()
            .key("header")
            .role("banner")
            .w_full()
            .h(height)
            .child(content)
            .child(el().key("header-border").w_full().h(1.0).fill(c.edge.alpha(0.6)))
    };
    let pad_left = if shell.board.left_open { PAD_X } else { TRAFFIC_PAD };
    let mut bar = row().key("header-content").w_full().h(height - 1.0).pt(PAD_TOP).pb(PAD_BOTTOM).pl(pad_left).pr(PAD_X).center_y().gap(rem(0.5));

    // React shows `heading.title || "Marionette"`. `SessionInfo` maps an empty title to
    // "New session" for the rail, so read the raw row here. With no row for the session (a
    // session that the list does not hold yet), the heading is empty and the project and branch
    // come from the workspace read.
    let new_chat = shell.new_chat_in().map(|path| serde_json::json!({"title": "New session", "repo": path}));
    let heading = heading(session.map(|r| &r.raw).or(new_chat.as_ref()), workspace);
    let title = if heading.title.is_empty() { "Marionette".to_owned() } else { heading.title.clone() };
    // Another chat has another line, which fades in at its place: with one key, the folder and the
    // branch slide through each other to their new places.
    let mut line = row().key(format!("header-line:{title}")).h(LINE).min_w(0.0).shrink().center_y().gap(gap_beside_button());
    let title_el = text(title.clone()).key("title").font(TITLE).color(c.txt.alpha(0.9)).single_line().truncate().min_w(0.0).shrink();
    // `title={heading.title || undefined}`.
    line = line.child(if heading.title.is_empty() { title_el } else { title_el.help(heading.title.clone()) });

    // React `useSessionHeading` names the project and the branch with no session too: the
    // project from the config repo, the branch from the workspace read.
    {
        let project = Some(heading.project.clone()).filter(|p| !p.is_empty());
        let branch = Some(heading.branch.clone()).filter(|b| !b.is_empty());
        let cap = slot_cap(&title, project.as_deref(), branch.as_deref());
        if let Some(name) = project {
            // `-mx-1`: the button is 0.5rem wider than its `max-w-[30%]` slot.
            let label = !project_repeats_title(&heading.title, &name);
            line = line.child(folder_button(s, name, label).max_w(cap + 2.0 * rem(0.25)));
        }
        if let Some(branch) = branch {
            line = line.child(branch_label(branch).max_w(cap));
        }
    }
    bar = bar.child(line).child(el().key("header-drag-space").grow(1.0).h(1.0));
    if let Some((chrome, _)) = chrome {
        bar = bar.child(chrome);
    }
    frame(bar)
}

/// `text-ui-10 font-mono` of the trace copy.
const TRACE_TEXT: TextStyle = TextStyle::new(10.0, 400.0).family(marionette_ui::tokens::MONO).lh(15.0);
/// `text-ui-10.5 font-normal` of the status pill.
const PILL_TEXT: TextStyle = TextStyle::new(10.5, 400.0).family(SANS).lh(15.75).tracking(tracking(10.5));

/// The right side of the header (`ConversationHeader.tsx`, `shrink-0 flex items-center gap-2
/// max-w-[55%]`): the trace id and the error pill, with its height. None when the active scope
/// has no error.
///
/// Rules of `Conversation.tsx`: the pill is `error` when the diagnostic is an error and the
/// composer is not busy. The React recovery button (Retry) is not here: the owner removed it.
fn diagnostic_chrome<S: ShellHost>(s: &S) -> Option<(El, f32)> {
    use marionette_ui::diagnostic::Severity;
    let shell = s.shell();
    let d = shell.active_diagnostic()?;
    let c = colors();
    let busy = shell.active_session().is_some_and(|r| r.busy);
    let error = d.severity == Severity::Error && !busy;
    let trace = d.correlation_id.clone().filter(|id| error && !id.trim().is_empty());
    if !error {
        return None;
    }
    let mut height: f32 = 0.0;
    let mut side = row().key("header-diagnostic").shrink_by(0.0).min_w(0.0).center_y().gap(rem(0.5));
    if let Some(id) = trace {
        // `TraceCopy`: `text-ui-10 font-mono text-faint/90 hover:text-muted truncate
        // max-w-[28ch]`. A press copies the id.
        height = height.max(15.0);
        let copy = id.clone();
        side = side.child(
            row()
                .key("header-trace")
                .role("button")
                .label("Copy trace id for support")
                .help("Copy trace id for support")
                .focusable(true)
                .press_on_return()
                .cursor(rune::Cursor::Pointer)
                .max_w(28.0 * 6.0)
                .min_w(0.0)
                .center_y()
                .hover_group_focus()
                .on_press(move |_s: &mut S, tx: &mut Tx| tx.copy(copy.clone()))
                .child(
                    text(format!("Trace: {id}"))
                        .key("header-trace-text")
                        .font(TRACE_TEXT)
                        .color(c.faint.alpha(0.9))
                        .group_color(c.muted)
                        .single_line()
                        .truncate()
                        .min_w(0.0)
                        .shrink(),
                ),
        );
    }
    if error {
        // `StatusPill` with status `error`: a `bg-risk` dot and "Error" in `text-risk`. The
        // hover text is the summary.
        height = height.max(15.75);
        let mut pill = row()
            .key("header-pill")
            .center_y()
            .gap(rem(0.375))
            .min_w(0.0)
            .child(el().key("header-pill-dot").size(rem(0.375), rem(0.375)).radius(rem(0.375)).fill(c.risk))
            .child(text("Error").key("header-pill-label").font(PILL_TEXT).color(c.risk).single_line());
        if !d.summary.is_empty() {
            pill = pill.help(d.summary.clone());
        }
        side = side.child(pill);
    }
    Some((side, height))
}

/// The folder switcher: `rounded px-1 -mx-1 gap-0.5 text-muted/80 hover:text-txt
/// hover:bg-panel2/60`, chevron `text-faint`. A press opens the folder menu.
fn folder_button<S: ShellHost>(s: &S, name: String, show_label: bool) -> El {
    let c = colors();
    let open = menu_open(s);
    // `showLabel` false (the title repeats the project): a faint folder icon of 11 px, and the
    // name goes into the tooltip and the label.
    let label = if show_label { "Switch folder".to_owned() } else { format!("Switch folder ({name})") };
    let face = if show_label {
        text(name)
            .key("folder-name")
            .font(META)
            .color(c.muted.alpha(0.8))
            .group_color(c.txt)
            .single_line()
            .truncate()
            .min_w(0.0)
            .shrink()
    } else {
        icon(&FOLDER, 11.0).key("folder-icon").color(c.faint)
    };
    let mut button = row()
        .key("folder")
        .role("button")
        .help(label.clone())
        .label(label)
        .focusable(true)
        .press_on_return()
        .cursor(rune::Cursor::Pointer)
        .h(16.5)
        .px(rem(0.25))
        .gap(rem(0.125))
        .radius(rem(0.25))
        .center_y()
        .shrink()
        .min_w(0.0)
        .hover(c.panel2.alpha(0.6))
        .hover_group_focus()
        .hover_motion(hover_anim(), hover_anim())
        .on_press(move |s: &mut S, _tx: &mut Tx| {
            let next = if menu_open(s) { Value::Null } else { json!("folder") };
            s.act(Action::Local(MENU.into(), next));
        })
        .child(face)
        // The chevron has its own `text-faint`, so it stays faint on hover.
        .child(icon(&CHEVRON_DOWN, ICON).key("folder-chevron").color(c.faint));
    if open {
        // A press outside the menu closes it (Base UI light dismiss). The scrim also covers
        // the trigger, so a second press on the trigger closes the menu as in React.
        let scrim = el()
            .key("folder-menu-scrim")
            .anchored_backdrop("folder")
            .w_full()
            .h_full()
            .focusable(false)
            .hover_passes_below()
            .press_focuses_below()
            .a11y_hidden()
            .on_press(|s: &mut S, tx: &mut Tx| {
                tx.instant();
                close_menu(s);
            });
        let menu = folder_menu(s)
            .escape_band(EscapeBand::POPOVER)
            .on_escape(|s: &mut S, tx: &mut Tx| {
                tx.instant();
                close_menu(s);
            })
            // `side="bottom" align="start" sideOffset={4}`.
            .anchored_fit("folder", Side::Bottom, Align::Start, 4.0)
            .anchored_round();
        button = button.portal(MENUS, scrim).portal(MENUS, menu);
    }
    button
}

/// The folder menu: `w-64 bg-panel border border-edge rounded-lg shadow-xl shadow-black/40
/// py-1`, with Home, the recent folders and Open Folder. Data from `GET /api/workspace`.
fn folder_menu<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let ws = s.shell().get(WORKSPACE);
    let repo = str_at(ws, "repo");
    let home = str_at(ws, "home");
    let mut menu = col()
        .key("folder-menu")
        .role("menu")
        .label("Workspace folders")
        .w(rem(16.0))
        .py(rem(0.25))
        .fill(c.panel)
        .border(1.0, c.edge)
        // A CSS border takes layout space. Rune paints it over the content unless told so.
        .border_layout()
        .radius(marionette_ui::tokens::RADIUS_LG)
        // `shadow-xl` (0 20px 25px -5px and 0 8px 10px -6px) in `black/40`.
        .shadow(20.0, 25.0, Color::BLACK.alpha(0.2))
        .shadow(8.0, 10.0, Color::BLACK.alpha(0.2))
        .clip_x()
        .on_press(|_: &mut S| {});

    let separator = |key: &str| el().key(key.to_owned()).w_full().h(1.0).min_h(1.0).shrink_by(0.0).my(rem(0.25)).fill(c.edge.alpha(0.5));

    if let Some(home) = home {
        // `isWorkspaceHomeActive`: Home is active when it is the open repo or no repo is open.
        let active = repo.is_none_or(|r| same_path(r, home));
        let path = home.to_owned();
        menu = menu
            .child(
                menu_row::<S>("folder-menu-home", move |s: &mut S, _tx: &mut Tx| open_path(s, path.clone()))
                    .gap(rem(0.5))
                    .fill(if active { c.panel2.alpha(0.7) } else { Color::TRANSPARENT })
                    .child(icon(&HOME, ROW_ICON).color(if active { c.accent } else { c.faint }))
                    .child(
                        text("Home")
                            .font(if active { MENU_ROW_ACTIVE } else { MENU_ROW })
                            .color(c.txt)
                            .single_line()
                            .truncate()
                            .min_w(0.0)
                            .shrink(),
                    ),
            )
            .child(separator("folder-menu-sep-home"));
    }

    // `workspaceChipRecents`: drop the open repo and Home.
    let recents: Vec<&str> = ws
        .and_then(|w| w.get("recents"))
        .and_then(Value::as_array)
        .map(|a| a.iter().filter_map(Value::as_str).collect::<Vec<_>>())
        .unwrap_or_default()
        .into_iter()
        .filter(|r| !r.is_empty() && !repo.is_some_and(|x| same_path(x, r)) && !home.is_some_and(|h| same_path(h, r)))
        .collect();
    if !recents.is_empty() {
        menu = menu.child(
            text("RECENTS")
                .key("folder-menu-recents")
                .font(MENU_CAPTION)
                .color(c.faint)
                .px(rem(0.75))
                .py(rem(0.25)),
        );
        for (i, r) in recents.iter().enumerate() {
            let path = (*r).to_owned();
            menu = menu.child(
                menu_row::<S>(&format!("folder-menu-recent-{i}"), move |s: &mut S, _tx: &mut Tx| open_path(s, path.clone()))
                    .child(
                        col()
                            .min_w(0.0)
                            .shrink()
                            .grow(1.0)
                            .child(text(leaf_name(r, home).to_owned()).font(MENU_ROW_ACTIVE).color(c.txt).single_line().truncate().min_w(0.0))
                            .child(text((*r).to_owned()).font(MENU_PATH).color(c.faint).single_line().truncate().min_w(0.0)),
                    ),
            );
        }
        menu = menu.child(separator("folder-menu-sep-recents"));
    }

    menu.child(
        menu_row::<S>("folder-menu-open", |s: &mut S, tx: &mut Tx| {
            close_menu(s);
            // `pickFolder()` then `openPath`: the system folder dialog, then the same POST.
            tx.open_folder(FileDialogOptions::new(), |s: &mut S, picked, _tx: &mut Tx| {
                match picked {
                    Ok(Some(path)) => open_path(s, path.to_string_lossy().into_owned()),
                    Ok(None) => {}
                    Err(e) => s.act(Action::Notice(format!("The folder dialog did not open: {e}"))),
                }
            });
        })
        .gap(rem(0.5))
        .child(icon(&FOLDER, ROW_ICON).color(c.accent))
        .child(text("Open Folder...").font(MENU_ROW).color(c.txt).single_line()),
    )
}

/// One row of the folder menu: `w-full px-3 py-1.5 hover:bg-panel2 transition`.
fn menu_row<S: ShellHost>(key: &str, press: impl Fn(&mut S, &mut Tx) + 'static) -> El {
    let c = colors();
    row()
        .key(key.to_owned())
        .role("menuitem")
        .focusable(true)
        .press_on_return()
        .cursor(rune::Cursor::Pointer)
        .w_full()
        .min_w(0.0)
        .px(rem(0.75))
        .py(rem(0.375))
        // `py-1.5` around a `text-ui-11` line (16.5 px). Rune gives the row the line box only
        // when it is set here.
        .min_h(rem(0.75) + 16.5)
        .shrink_by(0.0)
        .center_y()
        .hover(c.panel2)
        .hover_motion(hover_anim(), hover_anim())
        .on_press(press)
}

/// `openPath` of `WorkspaceChip.tsx`: close the menu and `POST /api/workspace/open {path}`.
fn open_path<S: ShellHost>(s: &mut S, path: String) {
    close_menu(s);
    s.act(Action::Post { path: "/api/workspace/open".into(), body: json!({ "path": path }) });
}

/// The `max-w-[30%]` of the project slot and the branch. Their flex parent takes the width of its
/// content (the percentage does not size it), so 30% is of the title, the project slot, the
/// branch and the two `gap-2`. A short title can then cut the branch ("Marionette work mast...").
fn slot_cap(title: &str, project: Option<&str>, branch: Option<&str>) -> f32 {
    let w = |t: &str, f: TextStyle| rune::text::measure(t, &[], f, None).0;
    let mut total = w(title, TITLE);
    if let Some(p) = project {
        // The slot: `px-1` and `-mx-1` cancel, then the name, `gap-0.5` and the chevron.
        total += rem(0.5) + w(p, META) + rem(0.125) + ICON;
    }
    if let Some(b) = branch {
        total += rem(0.5) + ICON + rem(0.25) + w(b, META);
    }
    0.3 * total
}

/// The branch: `text-faint text-ui-11 inline-flex items-center gap-1`, the git-branch icon and
/// the branch name. React draws it as a plain `span` with no hover and no press.
fn branch_label(name: String) -> El {
    let c = colors();
    row()
        .key("branch")
        .label(format!("Branch: {name}"))
        .h(16.5)
        .gap(rem(0.25))
        .center_y()
        .shrink()
        .min_w(0.0)
        .child(icon(&GIT_BRANCH, ICON).key("branch-icon").color(c.faint))
        .child(text(name).key("branch-name").font(META).color(c.faint).single_line().truncate().min_w(0.0).shrink())
}

/// The view of a session with no messages yet. React splits the column in two equal parts
/// around the composer: the heading sits at the bottom of the upper part (`mt-auto pb-5`), the
/// lower part is empty. `Err` gives the composer back when the app
/// must keep the normal layout.
pub fn empty_view<S: ShellHost>(s: &S, composer: El) -> Result<El, El> {
    let c = colors();
    let heading = if needs_model(s) { connect_hero(s) } else { col()
        .key("empty-heading")
        .role("group")
        .label("Marionette")
        .w_full()
        .items_center()
        // `pb-5`, then the feed's `gap-1` and its `paddingBottom` of
        // `FEED_COMPOSER_CLEARANCE_PX` (64 px) under the heading.
        .pb(rem(1.25) + rem(0.25) + 64.0)
        // The heading is in the scrolled feed: the 7 px scrollbar gutter (`index.css`
        // `::-webkit-scrollbar { width: 7px }`) moves its center 3.5 px to the left.
        .pr(7.0)
        .child(text("Marionette").key("empty-title").font(EMPTY_TITLE).color(c.txt).single_line())
        .child(
            text("Any model drives. Puppetmaster does the work.")
                .key("empty-tag")
                .font(EMPTY_TAG)
                .color(c.muted)
                .single_line()
                .mt(rem(0.375)),
        ) };
    let upper = col().key("empty-feed").w_full().h(0.0).grow(1.0).min_h(0.0).justify_end().child(heading);
    // The owner took the recent sessions (`EmptySessionStarters`) out of this view on 2026-12-15.
    // The lower half stays empty, so the composer keeps its place in the middle.
    let lower = col().key("empty-lower").w_full().h(0.0).grow(1.0).min_h(0.0);
    Ok(col().key("empty-session").grow(1.0).w_full().min_h(0.0).child(upper).child(composer).child(lower))
}

/// `emptySessionContext(config).needsModel`: no pilot can run (`pilot_ready` false) and the
/// driver is not a local model. The config of the active session, else the plain config.
fn needs_model<S: ShellHost>(s: &S) -> bool {
    let sh = s.shell();
    let scoped = sh.active.as_ref().and_then(|_| sh.get(CONFIG)).filter(|v| v.is_object());
    let Some(config) = scoped.or_else(|| sh.get(CONFIG_ANY)).filter(|v| v.is_object()) else { return false };
    config["pilot_ready"] == false && !config["driver"].as_str().unwrap_or("").starts_with("local:")
}

/// `text-ui-12.5 leading-relaxed` of the needs-model line.
const HERO_LINE: TextStyle = TextStyle::new(12.5, 400.0).family(SANS).lh(20.3125).tracking(tracking(12.5));
/// The hero buttons: `text-ui-12.5`, the first `font-semibold`.
const HERO_BUTTON: TextStyle = TextStyle::new(12.5, 400.0).family(SANS).lh(18.75).tracking(tracking(12.5));
const HERO_BUTTON_STRONG: TextStyle = TextStyle::new(12.5, 600.0).family(SANS).lh(18.75).tracking(tracking(12.5));

static KEY_ROUND: Icon = Icon {
    name: "lucide-key-round",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2.586 17.414A2 2 0 0 0 2 18.828V21a1 1 0 0 0 1 1h3a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h1a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h.172a2 2 0 0 0 1.414-.586l.814-.814a6.5 6.5 0 1 0-4-4z"/><circle cx="16.5" cy="7.5" r=".5" fill="currentColor"/></g>"#,
};
static HARD_DRIVE: Icon = Icon {
    name: "lucide-hard-drive",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10 16h.01"/><path d="M2.212 11.577a2 2 0 0 0-.212.896V18a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-5.527a2 2 0 0 0-.212-.896L18.55 5.11A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/><path d="M21.946 12.013H2.054"/><path d="M6 16h.01"/></g>"#,
};

/// `TranscriptEmptyState` with `needsModel`: "Connect a model to start", the line, and the
/// buttons "Connect a model" (`openOnboarding`) and "Use a local model" (Settings, Local Models).
fn connect_hero<S: ShellHost>(s: &S) -> El {
    let _ = s;
    let c = colors();
    let button = |key: &'static str, label: &'static str| {
        row()
            .key(key)
            .role("button")
            .label(label)
            .focusable(true)
            .cursor(rune::Cursor::Pointer)
            .h(rem(2.0))
            .gap(rem(0.375))
            .radius(rem(0.5))
            .center_y()
            .hover_motion(hover_anim(), hover_anim())
    };
    // `bg-accent text-panel font-semibold hover:brightness-110`.
    let connect = button("hero-connect", "Connect a model")
        .px(rem(0.875))
        .fill(c.accent)
        .hover(c.accent.brightness(1.1))
        .child(icon(&KEY_ROUND, 13.0).color(c.panel))
        .child(text("Connect a model").font(HERO_BUTTON_STRONG).color(c.panel).single_line())
        .on_key(|s: &mut S, key: &rune::KeyEvent, tx: &mut Tx| press_key(key, tx) && { marionette_ui::modal::open_from(s, tx, marionette_ui::modal::ONBOARDING); true })
        .on_press(|s: &mut S, tx: &mut Tx| marionette_ui::modal::open_from(s, tx, marionette_ui::modal::ONBOARDING));
    // `border border-edge text-txt hover:bg-panel2/70`, the icon `text-muted`.
    // The 1 px border is outside the `px-3` padding (CSS `border-box` with `h-8`).
    let local = button("hero-local", "Use a local model")
        .px(rem(0.75) + 1.0)
        .border(1.0, c.edge)
        .hover(c.panel2.alpha(0.7))
        .child(icon(&HARD_DRIVE, 13.0).color(c.muted))
        .child(text("Use a local model").font(HERO_BUTTON).color(c.txt).single_line())
        .on_key(|s: &mut S, key: &rune::KeyEvent, tx: &mut Tx| press_key(key, tx) && { open_local_models(s); true })
        .on_press(|s: &mut S, _tx: &mut Tx| open_local_models(s));
    col()
        .key("empty-heading")
        .role("group")
        .label("Connect a model to start")
        .w_full()
        .items_center()
        .pb(rem(1.25) + rem(0.25) + 64.0)
        .pr(7.0)
        .child(text("Connect a model to start").key("empty-title").font(EMPTY_TITLE).color(c.txt).single_line())
        .child(
            text(marionette_ui::tokens::this_machine("Marionette runs on your own models. Add an API key, sign in with a plan, or run a model on this Mac."))
                .key("empty-tag")
                .font(HERO_LINE)
                .color(c.muted)
                .wrap()
                .align(Align::Center)
                .mt(rem(0.375)),
        )
        .child(row().key("hero-buttons").mt(rem(1.0)).gap(rem(0.5)).center_y().child(connect).child(local))
}

/// Return on a focused button presses it, as on an HTML button. Rune presses a focused button on
/// Space itself and gives Return to `on_key` (the AppKit rule).
fn press_key(key: &rune::KeyEvent, tx: &Tx) -> bool {
    key.key == rune::Key::Enter && key.mods == rune::Mods::default() && !tx.key_repeat()
}

/// `openLocalModels`: Settings on the Local Models page.
fn open_local_models<S: ShellHost>(s: &mut S) {
    marionette_ui::settings::focus_page(s, "local-models");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn heading_follows_use_session_heading() {
        let ws = json!({"repo": "/Users/dev/work", "branch": "main", "is_git": true});
        let row = json!({"title": "Fix login", "repo": "/Users/dev/work"});
        assert_eq!(heading(Some(&row), Some(&ws)), Heading { title: "Fix login".into(), project: "work".into(), branch: "main".into() });
        // No row: no title (the view shows "Marionette"), the project and branch of the workspace.
        assert_eq!(heading(None, Some(&ws)), Heading { title: "".into(), project: "work".into(), branch: "main".into() });
        // An activity headline is "Untitled".
        assert_eq!(heading(Some(&json!({"title": "Thinking", "repo": "/Users/dev/work"})), Some(&ws)).title, "Untitled");
        // Not a git folder: no branch.
        let plain = json!({"repo": "/Users/dev/work", "branch": "main", "is_git": false});
        assert_eq!(heading(Some(&row), Some(&plain)).branch, "");
        // The workspace read is still on another folder: no branch.
        let other = json!({"title": "x", "repo": "/Users/dev/other"});
        assert_eq!(heading(Some(&other), Some(&ws)), Heading { title: "x".into(), project: "other".into(), branch: "".into() });
        // A nested session: the parent project, and the branch of its own worktree.
        let child = json!({"title": "c", "repo": "/Users/dev/trees/c1", "workspace_root": "/Users/dev/work", "nest": {"parent_id": "p"}});
        let ws2 = json!({"repo": "/Users/dev/work", "branch": "main", "is_git": true, "session_repo": "/Users/dev/trees/c1", "session_branch": "nest/c1"});
        assert_eq!(heading(Some(&child), Some(&ws2)), Heading { title: "c".into(), project: "work".into(), branch: "nest/c1".into() });
    }

    #[test]
    fn project_repeats_title_ignores_case_and_spaces() {
        assert!(project_repeats_title(" Work ", "work"));
        assert!(!project_repeats_title("", ""));
        assert!(!project_repeats_title("Fix work", "work"));
    }

    #[test]
    fn home_is_found_in_another_case() {
        assert_eq!(leaf_name("c:/users/DEV/", Some("C:\\Users\\dev")), "Home");
        assert_eq!(leaf_name("/a//b", Some("/a/b/")), "Home");
        assert_eq!(leaf_name("/a/Dev", Some("/a/dev")), if cfg!(target_os = "linux") { "Dev" } else { "Home" });
    }

    #[test]
    fn folder_name_is_the_last_part() {
        assert_eq!(folder_name("/Users/dev/work"), "work");
        assert_eq!(folder_name("/a/b/"), "b");
        assert_eq!(folder_name("C:\\x\\repo"), "repo");
    }
}
