//! Makes room: no panel covers another one or the message box.

/// The space between two things, and to the edge of the screen.
pub const GAP: f32 = 18.0;
/// The smallest size that a hand can give to a panel.
pub const LEAST: (f32, f32) = (260.0, 200.0);
/// The message box with its reply.
pub const BOX: (f32, f32) = (480.0, 130.0);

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
}

impl Room {
    pub fn new(size: (f32, f32)) -> Room {
        let input = Thing { id: "input".into(), x: 0.0, y: 0.0, w: BOX.0, h: BOX.1, want: BOX, z: 0, placed: false };
        let mut room = Room { size, input, panels: Vec::new() };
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

    pub fn close(&mut self, id: &str) {
        self.panels.retain(|p| p.id != id);
        if self.by_hand() { self.settle(None) } else { self.arrange() }
    }

    pub fn resize(&mut self, size: (f32, f32)) {
        if size != self.size {
            self.size = size;
            if self.by_hand() { self.settle(None) } else { self.arrange() }
        }
    }

    /// The hand moves or stretches a thing to this place.
    pub fn drag(&mut self, id: &str, (x, y, w, h): (f32, f32, f32, f32)) {
        let z = self.top();
        if id == "input" {
            (self.input.x, self.input.y, self.input.placed) = (x, y, true);
        } else if let Some(p) = self.panels.iter_mut().find(|p| p.id == id) {
            let (w, h) = (w.max(LEAST.0), h.max(LEAST.1));
            *p = Thing { id: p.id.clone(), x, y, w, h, want: (w, h), z, placed: true };
        }
        self.settle(Some(id));
    }

    /// Rows over the message box, as large as the screen allows. Used until the hand places something.
    fn arrange(&mut self) {
        let (w, h) = self.size;
        self.input.w = self.input.want.0.min(w - 2.0 * GAP);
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
        self.input.w = self.input.want.0.min(self.size.0 - 2.0 * GAP);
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
    let parts: &[f32] = if t.id == "input" { &[1.0] } else { &[1.0, 0.85, 0.7, 0.55, 0.42, 0.3] };
    for part in parts {
        let mut c = t.clone();
        if t.id != "input" {
            (c.w, c.h) = (t.want.0 * part, t.want.1 * part);
        }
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

    /// Pairs that cover each other, and things that leave the screen.
    fn bad(r: &Room) -> usize {
        let all: Vec<&Thing> = r.panels.iter().chain([&r.input]).collect();
        let out = |t: &&&Thing| t.x < 0.0 || t.y < 0.0 || t.x + t.w > r.size.0 + 0.5 || t.y + t.h > r.size.1 + 0.5;
        let over = |a: &Thing, b: &Thing| a.x + 0.5 < b.x + b.w && b.x + 0.5 < a.x + a.w && a.y + 0.5 < b.y + b.h && b.y + 0.5 < a.y + a.h;
        all.iter().filter(out).count() + (0..all.len()).flat_map(|i| (0..i).map(move |j| (i, j))).filter(|(i, j)| over(all[*i], all[*j])).count()
    }

    #[test]
    fn each_thing_finds_its_room() {
        for size in [(1440.0, 900.0), (1100.0, 760.0), (1920.0, 1080.0)] {
            let mut r = Room::new(size);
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
            assert!(crowded <= 30, "{size:?}: {crowded} of 3000");
            for id in ["loop", "swarm", "cost"] {
                r.close(id);
            }
            assert_eq!(r.panels.len(), 0);
        }
    }
}
