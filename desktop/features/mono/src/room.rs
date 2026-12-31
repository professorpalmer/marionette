//! Makes room: no panel covers another one or the message box.

/// The space between two things, and to the edge of the screen.
pub const GAP: f32 = 18.0;
/// The smallest size that a hand can give to a panel.
pub const LEAST: (f32, f32) = (260.0, 200.0);
/// The message box alone, and with the talk above it.
pub const BOX: (f32, f32) = (640.0, 130.0);
pub const TALK: (f32, f32) = (640.0, 340.0);

/// A panel, or the message box.
#[derive(Clone, Debug, PartialEq)]
pub struct Thing {
    pub id: String,
    pub x: f32,
    pub y: f32,
    pub w: f32,
    pub h: f32,
    /// The size that it wants. It gets smaller when there is no room, and comes back.
    pub want: (f32, f32),
    /// The order: the last touched is the highest.
    pub z: u32,
    /// The user put it here.
    pub placed: bool,
}

impl Thing {
    fn near(&self, o: &Thing) -> bool {
        const G: f32 = GAP - 1.0;
        self.x < o.x + o.w + G && o.x < self.x + self.w + G && self.y < o.y + o.h + G && o.y < self.y + self.h + G
    }

    fn keep_in(&mut self, screen: (f32, f32)) {
        self.w = self.w.min(screen.0 - 2.0 * GAP);
        self.h = self.h.min(screen.1 - 2.0 * GAP);
        self.x = self.x.min(screen.0 - self.w - GAP).max(GAP);
        self.y = self.y.min(screen.1 - self.h - GAP).max(GAP);
    }
}

/// The screen: the message box and its panels.
#[derive(Clone, Debug, PartialEq)]
pub struct Room {
    pub size: (f32, f32),
    pub input: Thing,
    pub panels: Vec<Thing>,
    /// The thing in the hand.
    pub held: Option<String>,
}

impl Room {
    pub fn new(size: (f32, f32)) -> Room {
        let input = Thing { id: "input".into(), x: 0.0, y: 0.0, w: BOX.0, h: BOX.1, want: BOX, z: 0, placed: false };
        let mut room = Room { size, input, panels: Vec::new(), held: None };
        room.arrange();
        room
    }

    fn top(&self) -> u32 {
        self.panels.iter().map(|p| p.z).max().unwrap_or(0) + 1
    }

    fn by_hand(&self) -> bool {
        self.input.placed || self.panels.iter().any(|p| p.placed)
    }

    /// Opens a panel, or brings the open one to the front.
    pub fn open(&mut self, id: &str, want: (f32, f32)) {
        let z = self.top();
        match self.panels.iter_mut().find(|p| p.id == id) {
            Some(p) => p.z = z,
            None => self.panels.push(Thing { id: id.into(), x: (self.size.0 - want.0) / 2.0, y: GAP, w: want.0, h: want.1, want, z, placed: false }),
        }
        if self.by_hand() { self.settle(Some(id)) } else { self.arrange() }
    }

    fn again(&mut self) {
        if self.by_hand() { self.settle(None) } else { self.arrange() }
    }

    pub fn close(&mut self, id: &str) {
        self.panels.retain(|p| p.id != id);
        self.held.take_if(|held| held == id);
        self.again();
    }

    /// Follows the window, the talk, and the panels that are open. True when something changed.
    pub fn follow(&mut self, size: (f32, f32), talks: bool, open: &[(String, (f32, f32))]) -> bool {
        let before = self.clone();
        let want = if talks { TALK } else { BOX };
        if (size, want) != (self.size, self.input.want) {
            (self.size, self.input.want) = (size, want);
            self.again();
        }
        for id in self.panels.iter().map(|p| p.id.clone()).filter(|id| !open.iter().any(|(o, _)| o == id)).collect::<Vec<_>>() {
            self.close(&id);
        }
        for (id, want) in open {
            if !self.panels.iter().any(|p| p.id == *id) {
                self.open(id, *want);
            }
        }
        *self != before
    }

    /// The hand moves or stretches a thing to this place. A move keeps the size, also a small one.
    pub fn drag(&mut self, id: &str, (x, y, w, h): (f32, f32, f32, f32)) {
        let z = self.top();
        self.held = Some(id.to_owned());
        if id == "input" {
            (self.input.x, self.input.y, self.input.placed) = (x, y, true);
        } else if let Some(p) = self.panels.iter_mut().find(|p| p.id == id) {
            if (w, h) != (p.w, p.h) {
                (p.w, p.h) = (w.max(LEAST.0), h.max(LEAST.1));
                p.want = (p.w, p.h);
            }
            (p.x, p.y, p.z, p.placed) = (x, y, z, true);
        }
        self.settle(Some(id));
    }

    /// Rows over the message box, as large as the screen allows. Used until the hand places something.
    fn arrange(&mut self) {
        let (w, h) = self.size;
        (self.input.w, self.input.h) = (self.input.want.0.min(w - 2.0 * GAP), self.input.want.1);
        let n = self.panels.len();
        let above = h - self.input.h - 3.0 * GAP;
        let row = |line: &[Thing]| line.iter().map(|p| p.want.0).sum::<f32>();
        let tall = |line: &[Thing]| line.iter().map(|p| p.want.1).fold(0.0, f32::max);
        let (mut scale, mut per) = (0.0, n.max(1));
        for rows in 1..=n {
            let each = n.div_ceil(rows);
            let lines: Vec<_> = self.panels.chunks(each).collect();
            let across = lines.iter().map(|l| (w - 2.0 * GAP - GAP * (l.len() - 1) as f32) / row(l)).fold(1.0, f32::min);
            let down = (above - GAP * (lines.len() - 1) as f32) / lines.iter().map(|l| tall(l)).sum::<f32>();
            let fit = across.min(down);
            // Another row must win clearly: one row is calm.
            if fit > scale + 0.02 {
                (scale, per) = (fit, each);
            }
        }
        let all: f32 = self.panels.chunks(per).map(|l| tall(l) * scale + GAP).sum();
        let mut y = ((h - all - self.input.h) / 2.0).max(GAP);
        for line in self.panels.chunks_mut(per) {
            let mut x = (w - row(line) * scale - GAP * (line.len() - 1) as f32) / 2.0;
            let high = tall(line) * scale;
            for p in line {
                (p.x, p.y, p.w, p.h) = (x, y, p.want.0 * scale, p.want.1 * scale);
                x += p.w + GAP;
            }
            y += high + GAP;
        }
        (self.input.x, self.input.y) = ((w - self.input.w) / 2.0, y);
    }

    /// The thing in the hand stays. Each other one goes to the nearest free place, and gets
    /// smaller when there is none.
    fn settle(&mut self, held: Option<&str>) {
        // The size that it wants comes back when there is room, around the same lower edge.
        let low = self.input.y + self.input.h;
        (self.input.w, self.input.h) = self.input.want;
        if held != Some("input") {
            self.input.y = low - self.input.h;
        }
        let mut order: Vec<Thing> = std::iter::once(self.input.clone()).chain(self.panels.iter().cloned()).collect();
        order.sort_by_key(|t| (Some(t.id.as_str()) != held, t.id != "input", std::cmp::Reverse(t.z)));
        let mut done: Vec<Thing> = Vec::new();
        for mut t in order {
            t.keep_in(self.size);
            if Some(t.id.as_str()) != held {
                t = free_place(&t, &done, self.size).unwrap_or(t);
            }
            done.push(t);
        }
        for t in done {
            if t.id == "input" {
                self.input = t;
            } else if let Some(p) = self.panels.iter_mut().find(|p| p.id == t.id) {
                *p = t;
            }
        }
    }
}

fn free_place(t: &Thing, done: &[Thing], screen: (f32, f32)) -> Option<Thing> {
    // The message box gives up its talk first, then its width. It stays a message box.
    let sizes: Vec<(f32, f32)> = if t.id == "input" {
        [1.0, 0.8, 0.62].iter().flat_map(|w| [1.0, 0.75, 0.5, 0.0].map(|h| (t.want.0 * w, (t.want.1 * h).max(BOX.1)))).collect()
    } else {
        [1.0, 0.85, 0.7, 0.55, 0.42, 0.3].iter().map(|part| (t.want.0 * part, t.want.1 * part)).collect()
    };
    for size in sizes {
        let mut c = t.clone();
        (c.w, c.h) = size;
        c.keep_in(screen);
        let (mut xs, mut ys) = (vec![t.x, GAP, screen.0], vec![t.y, GAP, screen.1]);
        for d in done {
            xs.extend([d.x - c.w - GAP, d.x + d.w + GAP]);
            ys.extend([d.y - c.h - GAP, d.y + d.h + GAP]);
        }
        let far = |c: &Thing| (c.x + c.w / 2.0 - t.x - t.w / 2.0).hypot(c.y + c.h / 2.0 - t.y - t.h / 2.0);
        let best = xs.iter().flat_map(|x| ys.iter().map(move |y| (*x, *y)))
            .map(|(x, y)| {
                let mut c = Thing { x, y, ..c.clone() };
                c.keep_in(screen);
                c
            })
            .filter(|c| !done.iter().any(|d| d.near(c)))
            .min_by(|a, b| far(a).total_cmp(&far(b)));
        if best.is_some() {
            return best;
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_placed_box_keeps_its_lower_edge_and_a_move_keeps_the_size() {
        let size = (1440.0, 900.0);
        let mut r = Room::new(size);
        r.drag("input", (300.0, 500.0, 0.0, 0.0));
        for talks in [true, false] {
            r.follow(size, talks, &[]);
            assert_eq!(r.input.y + r.input.h, 630.0, "talks: {talks}");
        }
        r.open("loop", (560.0, 380.0));
        let p = &mut r.panels[0];
        (p.w, p.h) = (168.0, 114.0);
        r.drag("loop", (20.0, 20.0, 168.0, 114.0));
        let p = &r.panels[0];
        assert_eq!((p.w, p.h, p.want), (168.0, 114.0, (560.0, 380.0)));
        r.close("loop");
        assert_eq!(r.held, None);
    }

    /// Pairs that cover each other, and things that leave the screen.
    fn bad(r: &Room) -> usize {
        let all: Vec<&Thing> = r.panels.iter().chain([&r.input]).collect();
        let out = |t: &&&Thing| t.x < 0.0 || t.y < 0.0 || t.x + t.w > r.size.0 + 0.5 || t.y + t.h > r.size.1 + 0.5;
        let over = |a: &Thing, b: &Thing| a.x + 0.5 < b.x + b.w && b.x + 0.5 < a.x + a.w && a.y + 0.5 < b.y + b.h && b.y + 0.5 < a.y + a.h;
        all.iter().filter(out).count() + (0..all.len()).flat_map(|i| (0..i).map(move |j| (i, j))).filter(|(i, j)| over(all[*i], all[*j])).count()
    }

    #[test]
    fn each_thing_finds_its_room() {
        for (size, talks) in [((1440.0, 900.0), false), ((1100.0, 760.0), false), ((1920.0, 1080.0), true), ((1440.0, 900.0), true), ((1280.0, 820.0), true)] {
            let mut r = Room::new(size);
            r.follow(size, talks, &[]);
            assert_eq!((r.input.x + r.input.w / 2.0, r.input.y + r.input.h / 2.0), (size.0 / 2.0, size.1 / 2.0));
            for (id, want) in [("loop", (560.0, 380.0)), ("swarm", (640.0, 440.0)), ("cost", (360.0, 260.0))] {
                r.open(id, want);
                assert_eq!(bad(&r), 0, "{size:?} {id} {r:?}");
            }
            let mut seed = 7u64;
            let mut next = |n: u64| {
                seed = seed * 16807 % 2_147_483_647;
                seed % n
            };
            let mut crowded = 0;
            for _ in 0..3000 {
                let id = ["loop", "swarm", "cost", "input"][next(4) as usize];
                let (x, y) = (next(size.0 as u64) as f32 - 200.0, next(size.1 as u64) as f32 - 100.0);
                r.drag(id, (x, y, 200.0 + next(500) as f32, 150.0 + next(350) as f32));
                crowded += usize::from(bad(&r) > 0);
            }
            assert!(crowded <= 15, "{size:?} {talks}: {crowded} of 3000");
            for id in ["loop", "swarm", "cost"] {
                r.close(id);
            }
            assert_eq!(r.panels.len(), 0);
        }
    }
}
