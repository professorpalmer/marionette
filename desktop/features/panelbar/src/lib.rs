//! The floating panel shortcuts on the right of the chat (Jobs, Economics, Review, Browser,
//! Terminal, CodeGraph/Wiki/MCP, Settings). React source: `RightDock.tsx`,
//! `aria-label="Floating panel shortcuts"`.
//!
//! Sizes come from the computed styles of the React app. React gives them in rem, so
//! they follow the window width through `tokens::rem`. The app puts this element in the main
//! area, and the pill is pinned out of flow to the top right of that area.

use marionette_ui::tokens::{self, colors};
use marionette_ui::{Action, BoardOp, ShellHost};
use rune::{Align, Anim, Color, Curve, Easing, El, Icon, Side, Tx, col, el, icon, row, text};
use serde_json::Value;
use std::collections::HashMap;
use std::sync::{Mutex, OnceLock};

/// The pending review list (`PendingReview[]`, React `api.getReviews()`), for the count badge
/// on "Pending review / apply".
const REVIEWS: &str = "/api/reviews";
/// The feature-local key of the open state of the Add panel menu.
const ADD_MENU: &str = "panelbar.add_menu";
/// The key of the Add panel button. The menu is anchored to it.
const ADD_PANEL: &str = "add-panel";

/// The backend data that this area reads: the review count.
pub const WANTS: &[&str] = &[REVIEWS];

/// The pill places (React `RightDock.tsx`, in rem):
/// `top-[3.75rem] right-4`, so 3.75 rem under the main area top and 1 rem from the window
/// right edge. The main area ends at the window right edge, so a right pin of 1 rem puts the
/// pill on the React pixels at each width.
fn pill_top() -> f32 {
    tokens::rem(3.75)
}
fn pill_right() -> f32 {
    tokens::rem(1.0)
}
/// The pill: `rounded-2xl` (1 rem), `px-1 py-1.5` (0.25 x 0.375 rem), `gap-0.5` (0.125 rem),
/// 1 px border.
fn pill_radius() -> f32 {
    tokens::rem(1.0)
}
fn pad_y() -> f32 {
    tokens::rem(0.375)
}
fn pad_x() -> f32 {
    tokens::rem(0.25)
}
fn gap() -> f32 {
    tokens::rem(0.125)
}
const BORDER: f32 = 1.0;
/// A button: `size-7` (1.75 rem), `rounded-xl` (0.75 rem). The icon: 15 px (a px size).
fn button_size() -> f32 {
    tokens::rem(1.75)
}
fn button_radius() -> f32 {
    tokens::rem(0.75)
}
const ICON: f32 = 15.0;
/// The pill width: the button, the padding and the border on the two sides.
fn pill_w() -> f32 {
    button_size() + 2.0 * pad_x() + 2.0 * BORDER
}
/// The review count badge: `h-3.5 min-w-3.5`, `px-0.5`, `-top-0.5 -right-0.5` in app rem.
fn badge_size() -> f32 {
    tokens::rem(0.875)
}
fn badge_pad() -> f32 {
    tokens::rem(0.125)
}
fn corner_offset() -> f32 {
    tokens::rem(0.125)
}
/// The live dot on Jobs: `.right-pane-live` (`index.css`) is 6 x 6 px, a px size.
fn dot_size() -> f32 {
    6.0
}
/// The divider under "Show panels": 1 rem x 1 px, `edge` at 50 percent, one gap above and
/// below it in addition to the pill gap (spec at 1280: y 93.1 between buttons at 63 and 97.8).
fn divider_w() -> f32 {
    tokens::rem(1.0)
}

/// One shortcut: the panel id that a press sends (the React tab id), the accessible name,
/// the tooltip (the name and the keyboard shortcut, when React shows one) and the lucide icon.
struct Shortcut {
    id: &'static str,
    label: &'static str,
    help: &'static str,
    icon: &'static Icon,
}

// Lucide icons. The SVG body is copied from the spec: stroke width 1.75 on a 24 view box.

const PANEL_RIGHT: Icon = Icon {
    name: "lucide-panel-right",
    view: 24.0,
    body: r#"<rect width="18" height="18" x="3" y="3" rx="2" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="M15 3v18" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
const PANEL_RIGHT_CLOSE: Icon = Icon {
    name: "lucide-panel-right-close",
    view: 24.0,
    body: r#"<rect width="18" height="18" x="3" y="3" rx="2" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="M15 3v18" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="m8 9 3 3-3 3" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
const PLUS: Icon = Icon {
    name: "lucide-plus",
    view: 24.0,
    body: r#"<path d="M5 12h14" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="M12 5v14" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
const NETWORK: Icon = Icon {
    name: "lucide-network",
    view: 24.0,
    body: r#"<rect x="16" y="16" width="6" height="6" rx="1" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><rect x="2" y="16" width="6" height="6" rx="1" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><rect x="9" y="2" width="6" height="6" rx="1" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="M5 16v-3a1 1 0 0 1 1-1h12a1 1 0 0 1 1 1v3" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="M12 12V8" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
const COINS: Icon = Icon {
    name: "lucide-coins",
    view: 24.0,
    body: r#"<path d="M13.744 17.736a6 6 0 1 1-7.48-7.48" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="M15 6h1v4" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="m6.134 14.768.866-.5 2 3.464" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><circle cx="16" cy="8" r="6" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
const GIT_PULL_REQUEST: Icon = Icon {
    name: "lucide-git-pull-request",
    view: 24.0,
    body: r#"<circle cx="18" cy="18" r="3" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><circle cx="6" cy="6" r="3" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="M13 6h3a2 2 0 0 1 2 2v7" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><line x1="6" x2="6" y1="9" y2="21" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
const GLOBE: Icon = Icon {
    name: "lucide-globe",
    view: 24.0,
    body: r#"<circle cx="12" cy="12" r="10" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="M2 12h20" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
const SQUARE_TERMINAL: Icon = Icon {
    name: "lucide-square-terminal",
    view: 24.0,
    body: r#"<path d="m7 11 2-2-2-2" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="M11 13h4" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><rect width="18" height="18" x="3" y="3" rx="2" ry="2" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
const DATABASE: Icon = Icon {
    name: "lucide-database",
    view: 24.0,
    body: r#"<ellipse cx="12" cy="5" rx="9" ry="3" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="M3 5V19A9 3 0 0 0 21 19V5" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="M3 12A9 3 0 0 0 21 12" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
const SETTINGS: Icon = Icon {
    name: "lucide-settings",
    view: 24.0,
    body: r#"<path d="M9.671 4.136a2.34 2.34 0 0 1 4.659 0 2.34 2.34 0 0 0 3.319 1.915 2.34 2.34 0 0 1 2.33 4.033 2.34 2.34 0 0 0 0 3.831 2.34 2.34 0 0 1-2.33 4.033 2.34 2.34 0 0 0-3.319 1.915 2.34 2.34 0 0 1-4.659 0 2.34 2.34 0 0 0-3.32-1.915 2.34 2.34 0 0 1-2.33-4.033 2.34 2.34 0 0 0 0-3.831A2.34 2.34 0 0 1 6.35 6.051a2.34 2.34 0 0 0 3.319-1.915" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><circle cx="12" cy="12" r="3" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// The toggle above the divider, while the board is shut and while it shows.
const SHOW_PANELS: Shortcut =
    Shortcut { id: "toggle-panel", label: "Show panels", help: "Show panels (Ctrl/Cmd+J)", icon: &PANEL_RIGHT };
const HIDE_PANELS: Shortcut =
    Shortcut { id: "toggle-panel", label: "Hide panels", help: "Hide panels (Ctrl/Cmd+J)", icon: &PANEL_RIGHT_CLOSE };

/// The buttons under the divider, in the React order. The ids are the React tab ids
/// (`RightDock.tsx`: Jobs is `swarm`, CodeGraph/Wiki/MCP is `state`).
const SHORTCUTS: &[Shortcut] = &[
    Shortcut { id: ADD_PANEL, label: "Add panel", help: "Add panel", icon: &PLUS },
    Shortcut { id: "swarm", label: "Jobs", help: "Jobs", icon: &NETWORK },
    Shortcut { id: "economics", label: "Economics", help: "Economics", icon: &COINS },
    Shortcut { id: "review", label: "Pending review / apply", help: "Pending review / apply", icon: &GIT_PULL_REQUEST },
    Shortcut { id: "browser", label: "In-app browser", help: "In-app browser", icon: &GLOBE },
    Shortcut { id: "terminal", label: "Terminal (Ctrl/Cmd+`)", help: "Terminal (Ctrl/Cmd+`)", icon: &SQUARE_TERMINAL },
    Shortcut { id: "state", label: "CodeGraph, Wiki, MCP", help: "CodeGraph, Wiki, MCP", icon: &DATABASE },
    Shortcut { id: "settings", label: "Settings", help: "Settings (Ctrl/Cmd+Shift+J)", icon: &SETTINGS },
];

/// The color change on hover: `duration-fast` with the one easing curve.
fn fade() -> Anim {
    let [a, b, c, d] = tokens::EASE;
    Anim::new(Curve::tween(tokens::DURATION_FAST, Easing::cubic(a, b, c, d)))
}

/// The pill border: 1 px white at 8 percent (spec, depth 8).
fn pill_border() -> Color {
    Color::WHITE.alpha(0.08)
}

/// An element positioned over the main area (out of flow). The main area is the parent.
pub fn view<S: ShellHost>(s: &S) -> El {
    let divider = el()
        .key("divider-room")
        .w(divider_w())
        .h(1.0 + 2.0 * gap())
        .center()
        .child(el().key("divider").w(divider_w()).h(1.0).fill(colors().edge.alpha(0.5)));
    col()
        .key("panelbar")
        .role("toolbar")
        .label("Floating panel shortcuts")
        .pin(None, Some(pill_top()), Some(pill_right()), None)
        .w(pill_w())
        .px(pad_x())
        // CSS counts the 1 px border in the box height. Rune draws the border over the
        // padding, so the padding takes the border width too.
        .py(pad_y() + BORDER)
        .gap(gap())
        .center()
        .radius(pill_radius())
        // `--shell-sidebar`: rgb(19, 22, 26) in the spec.
        .fill(colors().shell_sidebar)
        .border(BORDER, pill_border())
        // `box-shadow: rgba(255,255,255,0.035) 0 1px 0 0 inset` (spec, depth 8).
        .box_shadow(rune::Shadow {
            x: 0.0,
            y: 1.0,
            blur: 0.0,
            spread: 0.0,
            color: Color::WHITE.alpha(0.035),
            inset: true,
        })
        .child(button::<S>(if s.shell().board.open { &HIDE_PANELS } else { &SHOW_PANELS }, None, false))
        .children(menu_open(s).then(|| add_menu::<S>(s)))
        .child(divider)
        .children(SHORTCUTS.iter().map(|sc| {
            let mark = match sc.id {
                "review" => {
                    let count = s.shell().get(REVIEWS).and_then(Value::as_array).map_or(0, Vec::len);
                    (count > 0).then(|| badge(count))
                }
                "swarm" => match marionette_ui::jobs::live(s.shell()) {
                    0 => None,
                    n => Some(live_dot(n)),
                },
                _ => None,
            };
            button::<S>(sc, mark, sc.id == ADD_PANEL && menu_open(s))
        }))
}

/// The review count badge (`bg-accent text-panel border border-panel`, `text-ui-8` bold):
/// `h-3.5 min-w-3.5 px-0.5`, at `-top-0.5 -right-0.5` of the button, "9+" over 9.
fn badge(count: usize) -> El {
    let words = if count > 9 { "9+".to_owned() } else { count.to_string() };
    let size = badge_size();
    row()
        .key("badge")
        .pin(None, Some(-corner_offset()), Some(-corner_offset()), None)
        .min_w(size)
        .h(size)
        .px(badge_pad())
        .center()
        .radius(size / 2.0)
        .fill(colors().accent)
        .border(1.0, colors().panel)
        .child(text(words).font(tokens::ui(8.0, 700.0)).color(colors().panel))
}

/// The live dot on Jobs (`right-pane-live`): an `accent` dot at the top-right corner of the
/// button, when a job runs. Its label is the React `activity.label`.
fn live_dot(count: usize) -> El {
    let size = dot_size();
    let words = format!("At least {count} active jobs; coverage incomplete");
    el().key("live")
        .label(words.clone())
        .help(words)
        .pin(None, Some(-corner_offset()), Some(-corner_offset()), None)
        .size(size, size)
        .radius(size / 2.0)
        .fill(colors().accent)
        .cycle(marionette_ui::jobs::LIVE_PULSE)
}

/// One icon button. At rest: the icon in `faint`. On hover (`hover:bg-panel2/50
/// hover:text-muted`): `panel2` at 50 percent under the icon in `muted`. Two copies of the
/// icon fade into each other, because the hover tints only the fill. Keyboard focus
/// (`focus-visible`) draws a 1 px `accent` outline only: `hover_group_pointer` makes the icon
/// swap follow the pointer (CSS `:hover`) and not keyboard focus.
///
/// `held`: the button keeps its hover look. The pointer stays on the Add panel button while its
/// menu is open, so React keeps `:hover`. In Rune the menu's scrim covers the button.
fn button<S: ShellHost>(sc: &Shortcut, badge: Option<El>, held: bool) -> El {
    let id = sc.id;
    let rest_ink = if held { colors().muted } else { colors().faint };
    let rest = icon(sc.icon, ICON).key("icon").color(rest_ink).group_opacity(1.0, 0.0);
    let size = button_size();
    let lit = icon(sc.icon, ICON)
        .key("icon-hover")
        .color(colors().muted)
        .absolute((size - ICON) / 2.0, (size - ICON) / 2.0)
        .group_opacity(0.0, 1.0);
    el().key(id)
        .role("button")
        .focusable(true)
        .label(sc.label)
        .help(sc.help)
        .size(size, size)
        .center()
        .radius(button_radius())
        .cursor(rune::Cursor::Pointer)
        .fill(if held { colors().panel2.alpha(0.5) } else { Color::TRANSPARENT })
        .hover(colors().panel2.alpha(0.5))
        .hover_group_pointer()
        // `focus-visible:outline-1 outline-accent` with the global `:focus-visible
        // { outline-offset: -2px }` (`index.css`): the ring is 2 px inside the button.
        .focus_ring(1.0, -2.0, colors().accent)
        .hover_motion(fade(), fade())
        // The tooltip shows left of the pill. There it does not cover the next button and
        // stays inside the window.
        .help_side(Side::Left)
        .on_press(move |s: &mut S, _tx: &mut Tx| {
            match id {
                ADD_PANEL => {
                    let open = menu_open(s);
                    s.act(Action::Local(ADD_MENU.to_owned(), Value::Bool(!open)));
                }
                // `panelsOpen ? onCollapse : onExpand`.
                "toggle-panel" => {
                    let op = if s.shell().board.open { BoardOp::Collapse } else { BoardOp::Expand };
                    s.act(Action::Board(op));
                }
                // The gear opens the Settings overlay (`openRightTo("settings")`).
                "settings" => marionette_ui::settings::open_by_pointer(s),
                tab => s.act(Action::Board(BoardOp::Open(tab.to_owned()))),
            }
        })
        .child(rest)
        .child(lit)
        .children(badge)
}

/// True when the Add panel menu is open.
fn menu_open<S: ShellHost>(s: &S) -> bool {
    s.shell().local(ADD_MENU).and_then(Value::as_bool).unwrap_or(false)
}

/// Closes the Add panel menu.
fn close_menu<S: ShellHost>(s: &mut S) {
    s.act(Action::Local(ADD_MENU.to_owned(), Value::Bool(false)));
}

// Lucide icons of the menu that the pill does not show (`RightDock.tsx` `PANEL_OPTIONS`).
// Bodies copied from `lucide-react/dist/esm/icons/*.mjs`.
const FOLDER_TREE: Icon = Icon {
    name: "lucide-folder-tree",
    view: 24.0,
    body: r#"<path d="M20 10a1 1 0 0 0 1-1V6a1 1 0 0 0-1-1h-2.5a1 1 0 0 1-.8-.4l-.9-1.2A1 1 0 0 0 15 3h-2a1 1 0 0 0-1 1v5a1 1 0 0 0 1 1Z" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="M20 21a1 1 0 0 0 1-1v-3a1 1 0 0 0-1-1h-2.9a1 1 0 0 1-.88-.55l-.42-.85a1 1 0 0 0-.92-.6H13a1 1 0 0 0-1 1v5a1 1 0 0 0 1 1Z" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="M3 5a2 2 0 0 0 2 2h3" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="M3 3v13a2 2 0 0 0 2 2h3" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
const GIT_BRANCH: Icon = Icon {
    name: "lucide-git-branch",
    view: 24.0,
    body: r#"<path d="M15 6a9 9 0 0 0-9 9V3" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><circle cx="18" cy="6" r="3" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><circle cx="6" cy="18" r="3" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
const GIT_FORK: Icon = Icon {
    name: "lucide-git-fork",
    view: 24.0,
    body: r#"<circle cx="12" cy="18" r="3" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><circle cx="6" cy="6" r="3" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><circle cx="18" cy="6" r="3" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="M18 9v2c0 .6-.4 1-1 1H7c-.6 0-1-.4-1-1V9" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="M12 12v3" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
const HISTORY: Icon = Icon {
    name: "lucide-history",
    view: 24.0,
    body: r#"<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="M3 3v5h5" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/><path d="M12 7v5l4 2" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// The menu items in the React order (`PANEL_OPTIONS`, then Settings): the tab id that a
/// choice opens, the label and the icon. [`addable`] gives the order that the menu shows.
const PANEL_OPTIONS: &[(&str, &str, &Icon)] = &[
    ("state", "State", &DATABASE),
    ("swarm", "Jobs", &NETWORK),
    ("economics", "Economics", &COINS),
    ("files", "Files", &FOLDER_TREE),
    ("git", "Git", &GIT_BRANCH),
    ("worktrees", "Worktrees", &GIT_FORK),
    ("terminal", "Terminal", &SQUARE_TERMINAL),
    ("review", "Review", &GIT_PULL_REQUEST),
    ("checkpoints", "History", &HISTORY),
    ("browser", "Browser", &GLOBE),
    ("settings", "Settings", &SETTINGS),
];

/// The menu items (`addablePanels`, then Settings): the stored tab order first, without the
/// cards that the board shows.
fn addable<S: ShellHost>(s: &S) -> Vec<(&'static str, &'static str, &'static Icon)> {
    let ids: Vec<&'static str> = PANEL_OPTIONS.iter().map(|o| o.0).collect();
    let find = |id: &str| PANEL_OPTIONS.iter().copied().find(|o| o.0 == id);
    s.shell().board.addable(&ids).into_iter().filter_map(find).chain(find("settings")).collect()
}

/// The icon at the lucide default stroke width 2, as the menu draws it (`<Database size={12} />`
/// has no `strokeWidth`). The pill icons use 1.75.
fn menu_icon(base: &'static Icon) -> &'static Icon {
    static CACHE: OnceLock<Mutex<HashMap<&'static str, &'static Icon>>> = OnceLock::new();
    let mut cache = CACHE.get_or_init(Default::default).lock().unwrap_or_else(|e| e.into_inner());
    cache.entry(base.name).or_insert_with(|| {
        let body = base.body.replace(r#"stroke-width="1.75""#, r#"stroke-width="2""#);
        Box::leak(Box::new(Icon { name: base.name, view: base.view, body: Box::leak(body.into_boxed_str()) }))
    })
}

/// `.right-pane-add-menu` (`index.css`): 150 px wide, 4 px padding, 1 px
/// `--shell-panel-border`, radius 7, `--shell-overlay` fill, `0 8px 24px rgba(0,0,0,0.28)`.
const MENU_W: f32 = 150.0;
const MENU_PAD: f32 = 4.0;
const MENU_RADIUS: f32 = 7.0;
/// `MenuPanel side="left" align="start" sideOffset={8}`.
const MENU_GAP: f32 = 8.0;
/// `.right-pane-add-item`: padding 6 x 8 px, gap 7 px, radius 5, `text-ui-10`, a 12 px icon.
const ITEM_PAD_Y: f32 = 6.0;
const ITEM_PAD_X: f32 = 8.0;
const ITEM_GAP: f32 = 7.0;
const ITEM_RADIUS: f32 = 5.0;
const ITEM_ICON: f32 = 12.0;
/// `text-ui-N` sets only the size. The line height (1.5) and the letter spacing (0.005 em)
/// come from the body (spec at 1280: 18.3251 px on 12.2168 px, 0.0610837 px).
const BODY_LINE: f32 = 1.5;
const BODY_TRACKING: f32 = 0.005;

/// The Add panel menu, left of the "+" button. A press outside or Escape closes it
/// (`modal(true, ..)`). A choice closes it and opens that panel, as `onOpenTab(tab)` does.
fn add_menu<S: ShellHost>(s: &S) -> El {
    // `Menu.GroupLabel`: `px-2 py-1 text-ui-9 uppercase tracking-wider text-faint`.
    let heading = el()
        .key("add-menu-label")
        .px(tokens::rem(0.5))
        .py(tokens::rem(0.25))
        .child(text("ADD PANEL").font(tokens::ui(9.0, 400.0).lh(9.0 * BODY_LINE).tracking(9.0 * 0.05)).color(colors().faint));
    col()
        .key("add-menu")
        .role("menu")
        .label("Add panel")
        .anchored(ADD_PANEL, Side::Left, Align::Start, MENU_GAP)
        .modal(true, |s: &mut S| close_menu(s))
        // Base UI gives focus back to the trigger when the menu closes. After Escape the
        // trigger shows its `focus-visible` ring.
        .focus_return(ADD_PANEL)
        // Escape is a key, so React shows the `focus-visible` ring on "+" after it. A press
        // outside goes through `modal` and gets no ring, as in React.
        .on_escape(|s: &mut S, tx: &mut Tx| {
            close_menu(s);
            tx.focus(ADD_PANEL, true);
        })
        .w(MENU_W)
        // Rune draws the border over the padding, so the padding takes the border width too.
        .padding(MENU_PAD + 1.0)
        .radius(MENU_RADIUS)
        .fill(colors().shell_overlay)
        .border(1.0, marionette_ui::tokens::panel_border())
        .box_shadow(rune::Shadow { x: 0.0, y: 8.0, blur: 24.0, spread: 0.0, color: Color::BLACK.alpha(0.28), inset: false })
        .child(heading)
        .children(addable(s).into_iter().map(|(tab, label, ic)| menu_item::<S>(tab, label, ic)))
}

/// One menu item. At rest the words and icon are `muted`. On hover they are `txt` over
/// `rgba(255,255,255,0.06)`. Two copies of the content fade into each other, as on the pill
/// buttons.
fn menu_item<S: ShellHost>(tab: &'static str, label: &'static str, ic: &'static Icon) -> El {
    let content = |key: &'static str, color: Color| {
        row()
            .key(key)
            .gap(ITEM_GAP)
            .items_center()
            .child(icon(menu_icon(ic), ITEM_ICON).color(color))
            .child(text(label).font(tokens::ui(10.0, 400.0).lh(10.0 * BODY_LINE).tracking(10.0 * BODY_TRACKING)).color(color))
    };
    el().key(format!("add-{tab}"))
        .role("menuitem")
        .focusable(true)
        .label(label)
        .w_full()
        .px(ITEM_PAD_X)
        .py(ITEM_PAD_Y)
        .radius(ITEM_RADIUS)
        .cursor(rune::Cursor::Pointer)
        .hover(Color::WHITE.alpha(0.06))
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .on_press(move |s: &mut S, _tx: &mut Tx| {
            close_menu(s);
            if tab == "settings" {
                marionette_ui::settings::open_by_pointer(s);
            } else {
                s.act(Action::Board(BoardOp::Open(tab.to_owned())));
            }
        })
        .child(content("rest", colors().muted).group_opacity(1.0, 0.0))
        .child(content("lit", colors().txt).absolute(ITEM_PAD_X, ITEM_PAD_Y).group_opacity(0.0, 1.0))
}
