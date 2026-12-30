//! Mono: one agent on a blank screen. The message box is in the center, and work opens floating
//! panels that go to each place and size. The panels are the panels of the board: each way that
//! opens a card there opens a panel here.

pub mod room;

use marionette_ui::tokens::{colors, hex};
use marionette_ui::{Action, BoardOp, ShellHost};
use room::{Room, Thing};
use rune::{Color, Cursor, Drag, El, LineCap, Phase, Shadow, Shape, Spring, Tx, canvas, col, el, row, text};

/// The app that holds the room. No room: the normal window.
pub trait MonoHost: ShellHost {
    fn room(&self) -> Option<&Room>;
    fn room_mut(&mut self) -> Option<&mut Room>;
}

/// The size that a panel wants when it opens.
fn want(tab: &str) -> (f32, f32) {
    match tab {
        "browser" => (900.0, 600.0),
        "terminal" => (720.0, 420.0),
        "review" | "git" | "files" => (680.0, 480.0),
        "economics" | "processes" => (420.0, 360.0),
        _ => (560.0, 420.0),
    }
}

/// The color of a panel: its edge, its glow and its string.
fn tint(tab: &str) -> Color {
    match tab {
        "swarm" => hex("#e0a45a"),
        "review" | "git" | "economics" => hex("#4ec08a"),
        "browser" => hex("#8b96c4"),
        _ => hex("#63c9da"),
    }
}

/// Before each frame: the room follows the window and the open cards. A swarm that starts opens its panel.
pub fn sync<S: MonoHost>(s: &mut S, size: (f32, f32), talks: bool, swarm_starts: bool) -> bool {
    if s.room().is_none() {
        return false;
    }
    if swarm_starts && !s.shell().board.shows("swarm") {
        s.act(Action::Board(BoardOp::Open("swarm".into())));
    }
    let b = &s.shell().board;
    let open: Vec<_> = if b.open { b.stacks().into_iter().flatten().map(|t| (t.clone(), want(t))).collect() } else { Vec::new() };
    s.room_mut().is_some_and(|r| r.follow(size, talks, &open))
}

/// A drag of a whole thing, or of its edges: `(left, top, right, bottom)` say which edges move.
fn drag<S: MonoHost>(e: El, id: &str, edges: Option<[f32; 4]>) -> El {
    let id = id.to_owned();
    e.on_drag(move |s: &mut S, d: &mut Drag, _tx: &mut Tx| {
        let Some(r) = s.room_mut() else { return };
        let Some(t) = r.panels.iter().find(|p| p.id == id).or((id == "input").then_some(&r.input)) else { return };
        if d.phase == Phase::Down {
            d.data_rect = [t.x, t.y, t.w, t.h];
            return;
        }
        let ([x, y, w, h], [l, t, r_, b]) = (d.data_rect, edges.unwrap_or([0.0; 4]));
        let (w1, h1) = ((w + d.dx * (r_ - l)).max(room::LEAST.0), (h + d.dy * (b - t)).max(room::LEAST.1));
        let place = if edges.is_none() { (x + d.dx, y + d.dy, w, h) } else { (x + (w - w1) * l, y + (h - h1) * t, w1, h1) };
        r.drag(&id, place);
        if d.phase == Phase::Up {
            r.held = None;
        }
    })
}

/// The eight grips of a panel.
fn grips<S: MonoHost>(id: &str) -> impl Iterator<Item = El> {
    const EDGE: f32 = 6.0;
    const CORNER: f32 = 20.0;
    let far = |on: f32| (on > 0.0).then_some(-EDGE);
    [
        ("n", [0.0, 1.0, 0.0, 0.0], Cursor::ResizeNs), ("s", [0.0, 0.0, 0.0, 1.0], Cursor::ResizeNs),
        ("w", [1.0, 0.0, 0.0, 0.0], Cursor::ResizeEw), ("e", [0.0, 0.0, 1.0, 0.0], Cursor::ResizeEw),
        ("nw", [1.0, 1.0, 0.0, 0.0], Cursor::ResizeNwse), ("se", [0.0, 0.0, 1.0, 1.0], Cursor::ResizeNwse),
        ("ne", [0.0, 1.0, 1.0, 0.0], Cursor::ResizeNesw), ("sw", [1.0, 0.0, 0.0, 1.0], Cursor::ResizeNesw),
    ]
    .map(|(key, on, cursor)| {
        let [l, t, r, b] = on;
        let g = el().key(key).cursor(cursor);
        let g = match (l + r > 0.0, t + b > 0.0) {
            (true, true) => g.pin(far(l), far(t), far(r), far(b)).w(CORNER).h(CORNER),
            (true, false) => g.pin(far(l), Some(CORNER), far(r), Some(CORNER)).w(2.0 * EDGE),
            _ => g.pin(Some(CORNER), far(t), Some(CORNER), far(b)).h(2.0 * EDGE),
        };
        drag::<S>(g, id, Some(on))
    })
    .into_iter()
}

/// The strings: a dotted line from the message box to each panel.
fn strings(r: &Room) -> Shape {
    let i = &r.input;
    r.panels.iter().fold(Shape::new(), |shape, p| {
        let up = p.y + p.h / 2.0 < i.y + i.h / 2.0;
        let x2 = p.x + p.w / 2.0;
        let x1 = x2.clamp(i.x + 24.0, i.x + i.w - 24.0);
        let (y1, y2) = if up { (i.y, p.y + p.h) } else { (i.y + i.h, p.y) };
        let long = (x2 - x1).hypot(y2 - y1);
        let n = (long / 11.0) as usize;
        (1..n).fold(shape, |shape, k| {
            let t = k as f32 / n as f32;
            // The curve of a string that hangs between two hands.
            let ease = t * t * (3.0 - 2.0 * t);
            let at = [x1 + (x2 - x1) * ease, y1 + (y2 - y1) * t];
            shape.line(at, at, 2.2, LineCap::Round, tint(&p.id).alpha(0.75))
        })
    })
}

fn panel<S: MonoHost>(p: &Thing, held: bool, body: Option<El>) -> El {
    let (label, color, id) = (marionette_ui::board::label(&p.id), tint(&p.id), p.id.clone());
    let head = row()
        .key("head").w_full().h(40.0).pl(16.0).pr(6.0).gap(8.0).items_center().cursor(Cursor::Grab)
        .child(el().key("dot").w(6.0).h(6.0).radius(3.0).fill(color))
        .child(text(label).key("name").font(marionette_ui::tokens::ui(13.0, 600.0)).color(colors().txt))
        .child(el().key("space").grow(1.0));
    let close = el().key("close").role("button").label(format!("Close {label}")).w(28.0).h(28.0).radius(8.0).center().hover(Color::WHITE.alpha(0.08)).cursor(Cursor::Pointer)
        .child(text("\u{00d7}").font(marionette_ui::tokens::ui(17.0, 400.0)).color(colors().muted))
        .on_press(move |s: &mut S| s.act(Action::Board(BoardOp::Remove(id.clone()))));
    // The card name is the one of the board, so the keys of a card (close, terminal letters) work here.
    let card = col()
        .key(format!("card-{}", p.id)).role("region").label(format!("{label} panel"))
        .w_full().h_full().radius(18.0).fill(hex("#0d1317").alpha(0.94)).border(1.0, color.alpha(0.4)).clip_x().clip_y()
        .child(drag::<S>(head, &p.id, None).child(close))
        .pb(8.0)
        .child(el().key("body").w_full().grow(1.0).min_h(0.0).clip_x().clip_y().children(body));
    let e = el().key(format!("panel-{}", p.id)).pin(Some(p.x), Some(p.y), None, None).w(p.w).h(p.h).radius(18.0)
        .box_shadow(Shadow { blur: 44.0, color: color.alpha(0.14), ..Shadow::default() })
        .box_shadow(Shadow { y: 24.0, blur: 60.0, color: Color::BLACK.alpha(0.55), ..Shadow::default() })
        .child(card).children(grips::<S>(&p.id));
    if held { e } else { e.motion(Spring::new(0.45, 0.12)) }
}

/// The whole window. `talk` is the chat, and `composer` is the message box.
pub fn view<S: MonoHost>(r: &Room, talk: Option<El>, composer: El, body: &dyn Fn(&str) -> Option<El>) -> El {
    let i = &r.input;
    let held = |id: &str| r.held.as_deref() == Some(id);
    // The hand takes the message box at its top edge.
    let grip = drag::<S>(
        el().key("grip").role("separator").label("Move the message box").w_full().h(14.0).center().cursor(Cursor::Grab)
            .child(el().key("bar").w(36.0).h(3.0).radius(1.5).fill(Color::WHITE.alpha(0.14))),
        "input",
        None,
    );
    let mut input = col().key("mono-input").pin(Some(i.x), Some(i.y), None, None).w(i.w).h(i.h).justify_end();
    input = match talk {
        Some(talk) => input.child(grip).child(el().key("talk").w_full().grow(1.0).min_h(0.0).clip_x().clip_y().child(talk)),
        None => input.child(grip),
    };
    let input = input.child(composer);
    let mut order: Vec<&Thing> = r.panels.iter().collect();
    order.sort_by_key(|p| p.z);
    el().key("mono").w_full().h_full().fill(hex("#06080a")).clip_x().clip_y()
        .child(canvas(strings(r)).key("strings").pin(Some(0.0), Some(0.0), Some(0.0), Some(0.0)))
        .children(order.into_iter().map(|p| panel::<S>(p, held(&p.id), body(&p.id))))
        .child(if held("input") { input } else { input.motion(Spring::new(0.45, 0.12)) })
}
