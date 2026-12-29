//! The right board: the panels that the user opens beside the chat, in columns of stacked
//! cards, with column and row handles, a header on each card and drag to move a card.
//! React source: `components/RightPane.tsx` and the `.right-pane-*` rules of `index.css`.
//!
//! The model is `marionette_ui::board`. This crate draws it and turns input into
//! `Action::Board` changes. The panel inside each card comes from the app (`body`).

use marionette_ui::board::{self, Board, BoardOp};
use marionette_ui::tokens::{self, colors};
use marionette_ui::{Action, ShellHost};
use rune::{Anim, Color, Curve, Drag, DragPayload, Easing, El, Icon, Key, KeyEvent, Phase, Shadow, Tx, col, el, icon, row, text};
use serde_json::{Value, json};

/// The pending review list, for the count badge on the Review card.
const REVIEWS: &str = "/api/reviews";

pub const WANTS: &[&str] = &[REVIEWS];

/// The local key that holds the start values of a handle drag.
const DRAG_START: &str = "board.drag_start";

/// `.right-pane-card-header`: `min-height: 20px`, `padding: 0 4px 0 5px`, a 1 px bottom border.
const HEADER_H: f32 = 20.0;
const HEADER_PAD_L: f32 = 5.0;
const HEADER_PAD_R: f32 = 4.0;
/// `.right-pane-icon-btn`, `.right-pane-drag-handle`: 18 x 18 at least, 2 px padding, radius 4.
const BUTTON: f32 = 18.0;
const BUTTON_RADIUS: f32 = 4.0;
/// `<GripVertical size={13} />`, `<X size={12} />`.
const GRIP_ICON: f32 = 13.0;
const CLOSE_ICON: f32 = 12.0;
/// `.right-pane-card-resize-handle`, `.right-pane-card-row-resize-handle`: 7 px.
const HANDLE: f32 = 7.0;
/// `.right-pane-badge`: 15 px tall, 15 px wide at least, 3 px side padding.
const BADGE: f32 = 15.0;
const BADGE_PAD: f32 = 3.0;
/// `.right-pane-live`: a 6 px dot.
const DOT: f32 = 6.0;
/// `.right-pane-new-column-drop`: 72 px wide, 8 px from the top and the bottom, 4 px from the
/// left, padding 8 x 6, radius 7.
const DROP_W: f32 = 72.0;
const DROP_INSET_Y: f32 = 8.0;
const DROP_LEFT: f32 = 4.0;
const DROP_PAD_Y: f32 = 8.0;
const DROP_PAD_X: f32 = 6.0;
const DROP_RADIUS: f32 = 7.0;

const GRIP_VERTICAL: Icon = Icon {
    name: "lucide-grip-vertical",
    view: 24.0,
    body: r#"<circle cx="9" cy="12" r="1" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><circle cx="9" cy="5" r="1" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><circle cx="9" cy="19" r="1" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><circle cx="15" cy="12" r="1" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><circle cx="15" cy="5" r="1" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><circle cx="15" cy="19" r="1" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};
const X: Icon = Icon {
    name: "lucide-x",
    view: 24.0,
    body: r#"<path d="M18 6 6 18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><path d="m6 6 12 12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// The payload of a card drag: the tab id of the card.
#[derive(Clone, Debug)]
struct CardDrag(String);

/// `transitionDuration.fast` with `transitionTimingFunction.base`.
fn fade() -> Anim {
    let [a, b, c, d] = tokens::EASE;
    Anim::new(Curve::tween(tokens::DURATION_FAST, Easing::cubic(a, b, c, d)))
}

fn board_op<S: ShellHost>(s: &mut S, op: BoardOp) {
    s.act(Action::Board(op));
}

/// The board, `width` x `height` px. `body` draws the panel of a card. A tab that it does not
/// know yet gives an empty card.
pub fn view<S: ShellHost>(s: &S, width: f32, height: f32, body: &dyn Fn(&str) -> Option<El>) -> El {
    let b = &s.shell().board;
    let stacks = b.stacks();
    let narrow = width <= board::NARROW_PX;
    let widths = b.column_widths(width);
    let spans = b.group_spans();
    let count = stacks.len();
    let stack_els: Vec<(usize, El)> = stacks
        .iter()
        .enumerate()
        .map(|(gi, tabs)| (gi, stack::<S>(s, b, gi, count, tabs, spans[gi], width, height, narrow, body)))
        .collect();
    let grid = if narrow {
        // `@container (max-width: 279px)`: one column, the stacks in their list order, each
        // an equal row.
        let mut g = col().key("board-grid").w_full().h_full();
        for (gi, st) in stack_els {
            let st = st.w_full().grow(1.0).min_h(0.0);
            let st = if gi > 0 { st.border_sides([0.0, 0.0, 1.0, 0.0], marionette_ui::tokens::panel_border()).pb(1.0) } else { st };
            g = g.child(st);
        }
        g
    } else {
        // Visual order is right to left in the list: the last column is the leftmost.
        let mut g = row().key("board-grid").w_full().h_full();
        for (gi, st) in stack_els.into_iter().rev() {
            let w = widths[gi];
            let st = st.w(w).h_full().min_w(0.0);
            // `.right-pane-card-stack-join-end`: every column but the rightmost has a 1 px right
            // border, inside its width.
            let st = if gi > 0 { st.border_sides([0.0, 1.0, 0.0, 0.0], marionette_ui::tokens::panel_border()).pr(1.0) } else { st };
            g = g.child(st);
        }
        g
    };
    let drop_zone = b
        .dragged
        .as_deref()
        .filter(|t| board::can_open_left_column(&b.columns, t))
        .map(|_| new_column_drop::<S>(height));
    el().key("board")
        .role("region")
        .label("Tool board")
        .w(width)
        .h(height)
        .min_w(0.0)
        .clip_x()
        .clip_y()
        .child(grid)
        .children(drop_zone)
}

/// One column: its cards stacked, with heights from the stored row fractions.
#[allow(clippy::too_many_arguments)]
fn stack<S: ShellHost>(
    s: &S,
    b: &Board,
    gi: usize,
    count: usize,
    tabs: &[String],
    span: f64,
    board_w: f32,
    board_h: f32,
    narrow: bool,
    body: &dyn Fn(&str) -> Option<El>,
) -> El {
    let fractions = b.stack_fractions(tabs);
    let weights = board::row_weights(&fractions);
    let key = board::stack_key(tabs);
    // The stack height that a row drag divides: the board height, or a share of it when the
    // stacks are in one column.
    let stack_h = if narrow { board_h / count.max(1) as f32 } else { board_h };
    // Keyed by the column position, not by its cards: a card that opens or closes then leaves
    // the other cards of the column as they are (with their tab names in the key, each open or
    // close built the whole column again, and the board blinked).
    let mut st = col().key(format!("stack-{gi}"));
    for (ci, tab) in tabs.iter().enumerate() {
        let weight = if tabs.len() == 1 { 1.0 } else { weights[ci] };
        let column_handle = (!narrow && board::show_column_handle(gi, count)).then(|| column_handle::<S>(gi, span, board_w));
        let row_handle = (tabs.len() > 1 && ci + 1 < tabs.len()).then(|| row_handle::<S>(&key, ci, &fractions, stack_h));
        st = st.child(card::<S>(s, b, tab, ci > 0, body).grow(weight).min_h(0.0).children(column_handle).children(row_handle));
    }
    st
}

/// One card: the header, then the panel.
fn card<S: ShellHost>(s: &S, b: &Board, tab: &str, join_top: bool, body: &dyn Fn(&str) -> Option<El>) -> El {
    let label = board::label(tab);
    let target = tab.to_owned();
    let mut c = col()
        .key(format!("card-{tab}"))
        .role("region")
        .label(format!("{label} panel"))
        .w_full()
        .min_w(0.0)
        .fill(colors().shell_panel)
        .box_shadow(Shadow { x: 0.0, y: 1.0, blur: 0.0, spread: 0.0, color: Color::WHITE.alpha(0.035), inset: true })
        .clip_x()
        .clip_y()
        .on_payload_drop_as::<S, CardDrag>(move |s: &mut S, d: &CardDrag, _, _tx: &mut Tx| {
            board_op(s, BoardOp::DropOn { source: d.0.clone(), target: target.clone() });
        });
    if join_top {
        // `.right-pane-card-join-top`: a 1 px top border inside the card height.
        c = c.border_sides([1.0, 0.0, 0.0, 0.0], marionette_ui::tokens::panel_border()).pt(1.0);
    }
    if b.dragged.as_deref() == Some(tab) {
        c = c.opacity(0.4);
    }
    let panel = el().key("body").w_full().grow(1.0).min_h(0.0).clip_x().clip_y().children(body(tab));
    c.child(header::<S>(s, tab, label)).child(panel)
}

/// `.right-pane-card-header`: the badges and the two buttons at the right end.
fn header<S: ShellHost>(s: &S, tab: &str, label: &'static str) -> El {
    let mut tools = row().key("tools").gap(tokens::rem(0.125)).items_center();
    if tab == "review" {
        let count = s.shell().get(REVIEWS).and_then(Value::as_array).map_or(0, Vec::len);
        if count > 0 {
            tools = tools.child(badge(count));
        }
    }
    if tab == "swarm" {
        let n = marionette_ui::jobs::live(s.shell());
        if n > 0 {
            tools = tools.child(live_dot(n));
        }
    }
    tools = tools.child(grip::<S>(tab, label)).child(close::<S>(tab, label));
    row()
        .key("header")
        .w_full()
        .h(HEADER_H)
        // The 1 px bottom border is inside the header height. Rune draws a border over the
        // padding, so the padding takes it.
        .pb(1.0)
        .pl(HEADER_PAD_L)
        .pr(HEADER_PAD_R)
        .items_center()
        .justify_end()
        .fill(Color::WHITE.alpha(0.018))
        .border_sides([0.0, 0.0, 1.0, 0.0], marionette_ui::tokens::panel_border())
        .child(tools)
}

/// An icon button of the header. At rest the icon is `faint`. On hover it is `muted` over
/// white at 6 percent. Two copies of the icon fade into each other.
fn icon_button(key: &str, glyph: &'static Icon, size: f32) -> El {
    let inset = (BUTTON - size) / 2.0;
    let rest = icon(glyph, size).key("icon").color(colors().faint).group_opacity(1.0, 0.0);
    let lit = icon(glyph, size).key("icon-hover").color(colors().muted).absolute(inset, inset).group_opacity(0.0, 1.0);
    el().key(key.to_owned())
        .role("button")
        .focusable(true)
        .size(BUTTON, BUTTON)
        .center()
        .radius(BUTTON_RADIUS)
        .hover(Color::WHITE.alpha(0.06))
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .focus_ring(1.0, -2.0, colors().accent)
        .child(rest)
        .child(lit)
}

/// The drag handle. A drag carries the card. Alt+ArrowUp and Alt+ArrowDown move it in its
/// column.
fn grip<S: ShellHost>(tab: &str, label: &str) -> El {
    let (start, keyed) = (tab.to_owned(), tab.to_owned());
    icon_button("grip", &GRIP_VERTICAL, GRIP_ICON)
        .label(format!("Drag {label} panel"))
        .help("Drag to reorder (Alt+Arrow Up/Down also works)")
        .cursor(rune::Cursor::Grab)
        .drag_payload(CardDrag(tab.to_owned()))
        .on_payload_drag_start(move |s: &mut S, _: &DragPayload, _tx: &mut Tx| {
            board_op(s, BoardOp::Dragged(Some(start.clone())));
        })
        .on_payload_drag_end(|s: &mut S, _, _tx: &mut Tx| board_op(s, BoardOp::Dragged(None)))
        .on_key(move |s: &mut S, k: &KeyEvent, _tx: &mut Tx| {
            if !k.mods.alt {
                return false;
            }
            let up = match k.key {
                Key::Up => true,
                Key::Down => false,
                _ => return false,
            };
            board_op(s, BoardOp::Reorder { tab: keyed.clone(), up });
            true
        })
}

/// The close button.
fn close<S: ShellHost>(tab: &str, label: &str) -> El {
    let id = tab.to_owned();
    icon_button("close", &X, CLOSE_ICON)
        .label(format!("Close {label} panel"))
        .help(format!("Close {label}"))
        .cursor(rune::Cursor::Pointer)
        .on_press(move |s: &mut S, _tx: &mut Tx| board_op(s, BoardOp::Remove(id.clone())))
}

/// `.right-pane-badge`: the review count.
fn badge(count: usize) -> El {
    row()
        .key("badge")
        .min_w(BADGE)
        .h(BADGE)
        .px(BADGE_PAD)
        .center()
        .radius(BADGE / 2.0)
        .fill(colors().accent)
        .child(text(count.to_string()).font(tokens::ui(8.0, 700.0)).color(colors().shell_panel))
}

/// `.right-pane-live`: the live dot of the Jobs card.
fn live_dot(count: usize) -> El {
    let words = format!("At least {count} active jobs; coverage incomplete");
    el().key("live").label(words.clone()).help(words).size(DOT, DOT).radius(DOT / 2.0).fill(colors().accent).cycle(marionette_ui::jobs::LIVE_PULSE)
}

/// The fill of a handle with keyboard focus: accent at 28 percent, at full opacity.
fn handle_fill() -> Color {
    colors().accent.alpha(HANDLE_FILL)
}

/// The fill of a handle under the pointer. The pointer is then also over the card, and
/// `.right-pane-card:hover .right-pane-card-resize-handle` (opacity 0.28) is more specific than
/// `.right-pane-card-resize-handle:hover` (opacity 1). So React draws the accent fill at 0.28
/// opacity (probed in Electron: `:hover` true, opacity 0.28).
fn handle_hover_fill() -> Color {
    colors().accent.alpha(HANDLE_FILL * HANDLE_CARD_HOVER_OPACITY)
}

/// `color-mix(in srgb, accent 28%, transparent)`.
const HANDLE_FILL: f32 = 0.28;
/// `.right-pane-card:hover .right-pane-card-resize-handle { opacity: 0.28 }`.
const HANDLE_CARD_HOVER_OPACITY: f32 = 0.28;

/// The left-edge handle of a column: a drag or ArrowLeft / ArrowRight moves the boundary with
/// the column to the left.
fn column_handle<S: ShellHost>(group: usize, span: f64, board_w: f32) -> El {
    el().key("column-handle")
        .role("separator")
        .label("Resize tool columns")
        .focusable(true)
        .no_focus_ring()
        .pin(Some(0.0), Some(0.0), None, Some(0.0))
        .w(HANDLE)
        .cursor(rune::Cursor::ResizeColumn)
        .hover(handle_hover_fill())
        .hover_motion(fade(), fade())
        .focus_fill(handle_fill())
        .on_drag(move |s: &mut S, d: &mut Drag, _tx: &mut Tx| {
            match d.phase {
                Phase::Down => d.data = span as f32,
                Phase::Move | Phase::Up => {
                    let next = board::span_from_pointer(f64::from(d.data), f64::from(d.dx), f64::from(board_w));
                    board_op(s, BoardOp::Span { group, span: next, durable: d.phase == Phase::Up });
                }
            }
        })
        .on_key(move |s: &mut S, k: &KeyEvent, _tx: &mut Tx| {
            let step = match k.key {
                Key::Left => 1.0,
                Key::Right => -1.0,
                _ => return false,
            };
            board_op(s, BoardOp::Span { group, span: span + step, durable: true });
            true
        })
}

/// The bottom-edge handle of a stacked card: a drag or ArrowUp / ArrowDown moves the boundary
/// with the card below.
fn row_handle<S: ShellHost>(key: &str, boundary: usize, fractions: &[f64], stack_h: f32) -> El {
    let (drag_key, key_key) = (key.to_owned(), key.to_owned());
    let start = fractions.to_vec();
    let keyed = fractions.to_vec();
    el().key("row-handle")
        .role("separator")
        .label("Resize stacked panel height")
        .focusable(true)
        .no_focus_ring()
        .pin(Some(0.0), None, Some(0.0), Some(0.0))
        .h(HANDLE)
        .cursor(rune::Cursor::ResizeRow)
        .hover(handle_hover_fill())
        .hover_motion(fade(), fade())
        .focus_fill(handle_fill())
        .on_drag(move |s: &mut S, d: &mut Drag, _tx: &mut Tx| {
            if d.phase == Phase::Down {
                s.act(Action::Local(DRAG_START.into(), json!(start)));
                return;
            }
            let from: Vec<f64> = s
                .shell()
                .local(DRAG_START)
                .and_then(Value::as_array)
                .map(|a| a.iter().filter_map(Value::as_f64).collect())
                .unwrap_or_else(|| start.clone());
            let next = board::fractions_from_drag(&from, boundary, f64::from(d.dy), f64::from(stack_h));
            board_op(s, BoardOp::Fractions { key: drag_key.clone(), fractions: next, durable: d.phase == Phase::Up });
        })
        .on_key(move |s: &mut S, k: &KeyEvent, _tx: &mut Tx| {
            let down = match k.key {
                Key::Up => false,
                Key::Down => true,
                _ => return false,
            };
            let next = board::fractions_from_key(&keyed, boundary, down);
            board_op(s, BoardOp::Fractions { key: key_key.clone(), fractions: next, durable: true });
            true
        })
}

/// "Drop to open a column": a drop zone at the left edge of the board while a card that can
/// leave its column is dragged.
fn new_column_drop<S: ShellHost>(board_h: f32) -> El {
    col().key("new-column-drop")
        .role("region")
        .label(board::NEW_COLUMN_LABEL)
        .pin(Some(DROP_LEFT), Some(DROP_INSET_Y), None, None)
        .w(DROP_W)
        .h((board_h - 2.0 * DROP_INSET_Y).max(0.0))
        .px(DROP_PAD_X + 1.0)
        .py(DROP_PAD_Y + 1.0)
        .center()
        .radius(DROP_RADIUS)
        .fill(colors().accent.alpha(0.08))
        .border(1.0, colors().accent.alpha(0.45))
        .border_dash(3.0, 3.0)
        .on_payload_drop_as::<S, CardDrag>(|s: &mut S, d: &CardDrag, _, _tx: &mut Tx| {
            board_op(s, BoardOp::DropNewColumn(d.0.clone()));
        })
        .child(
            text(board::NEW_COLUMN_LABEL)
                .font(tokens::ui(10.0, 400.0).lh(10.0 * 1.3))
                .color(colors().muted)
                .align(rune::Align::Center)
                // The label wraps inside the zone, as in React ("Drop to / open a / column").
                .wrap()
                .w_full(),
        )
}
