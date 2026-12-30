//! The place of the main window (Electron `loadWindowState`, `saveWindowState`,
//! `trackWindowState`): its size, position and maximized state come back at the next start.
//!
//! The file is `~/.marionette-rune/window.json`. Numbers are physical pixels with the scale of
//! the display, as `rune::WindowPlacement` gives them.

use std::cell::{Cell, RefCell};
use std::path::PathBuf;

use serde_json::{Value, json};

/// Electron `MIN_WINDOW_WIDTH`, `MIN_WINDOW_HEIGHT`, and the first size of its window.
pub const MIN: (f32, f32) = (900.0, 600.0);
pub const DEFAULT: (f32, f32) = (1440.0, 900.0);
/// The pause after a move or a resize before the save.
const PAUSE: f64 = 0.4;

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Saved {
    /// The top-left of the frame, physical.
    pub at: (i32, i32),
    /// The size of the content, in points.
    pub size: (f32, f32),
    pub scale: f64,
    pub maximized: bool,
}

thread_local! {
    static HANDLE: RefCell<Option<rune::WindowHandle>> = const { RefCell::new(None) };
    static LAST: Cell<Option<Saved>> = const { Cell::new(None) };
    static DUE: Cell<Option<f64>> = const { Cell::new(None) };
}

fn file() -> PathBuf {
    crate::state_dir().join("window.json")
}

/// The saved place, or none.
pub fn load() -> Option<Saved> {
    let saved = parse(&std::fs::read_to_string(file()).ok()?);
    LAST.set(saved);
    saved
}

fn parse(text: &str) -> Option<Saved> {
    let v: Value = serde_json::from_str(text).ok()?;
    let num = |k: &str| v[k].as_f64().filter(|n| n.is_finite());
    let (w, h) = (num("width")?, num("height")?);
    let int = |k: &str| num(k).map(|n| n.round() as i32);
    Some(Saved {
        at: (int("x")?, int("y")?),
        size: ((w as f32).max(MIN.0), (h as f32).max(MIN.1)),
        scale: num("scale").filter(|s| *s > 0.0).unwrap_or(1.0),
        maximized: v["maximized"] == true,
    })
}

/// Is the window still (mostly) on a display? `displays`: the position and size of each one, in
/// physical pixels. A place on a display that is gone must not hide the window.
fn on_screen(s: &Saved, displays: &[((i32, i32), (u32, u32))]) -> bool {
    let (x, y) = (f64::from(s.at.0), f64::from(s.at.1));
    let w = f64::from(s.size.0) * s.scale;
    displays.iter().any(|((dx, dy), (dw, dh))| {
        let (dx, dy, dw, dh) = (f64::from(*dx), f64::from(*dy), f64::from(*dw), f64::from(*dh));
        x + w > dx + 40.0 && x < dx + dw - 40.0 && y >= dy - 8.0 && y < dy + dh - 40.0
    })
}

/// The place `before` that the maximized window `now` returns to. When the window went to another
/// display (`display`) in the meantime, the place is on that display, so the next start opens there.
fn on_display_of(before: Saved, now: &Saved, display: Option<((i32, i32), (u32, u32))>) -> Saved {
    let Some(((x, y), (w, h))) = display else { return before };
    // The middle of its title bar. The displays of a Mac with two scales overlap in pixels.
    let mid = f64::from(before.at.0) + f64::from(before.size.0) * before.scale / 2.0;
    let there = mid >= f64::from(x) && mid < f64::from(x) + f64::from(w) && before.at.1 >= y - 8 && i64::from(before.at.1) < i64::from(y) + i64::from(h);
    if there && before.scale == now.scale { before } else { Saved { at: now.at, scale: now.scale, ..before } }
}

/// The place of a new window that opens maximized. It fills the display that it is on, so it gets
/// its place before it opens. Rune drops a place on a display that is gone.
pub fn placement(saved: Option<Saved>) -> Option<rune::WindowPlacement> {
    let s = saved.filter(|s| s.maximized)?;
    let px = |n: f32| (f64::from(n) * s.scale).round() as u32;
    Some(rune::WindowPlacement { position: s.at, content_size: (px(s.size.0), px(s.size.1)), scale: s.scale, maximized: true, ..Default::default() })
}

fn displays() -> Vec<((i32, i32), (u32, u32))> {
    rune::displays().iter().map(|d| (d.position, d.size)).collect()
}

/// The window opened: keep its handle, and put it back when its display is there.
pub fn ready(window: &rune::WindowHandle) {
    HANDLE.with(|h| *h.borrow_mut() = Some(window.clone()));
    match LAST.get() {
        // The first start. Rune keeps the size that it is asked for inside the usable area of the screen.
        None => window.resize_instant(DEFAULT),
        Some(s) if !s.maximized && on_screen(&s, &displays()) => window.set_position(s.at),
        _ => {}
    }
}

/// The window moved or changed its size: a save is due after the pause.
pub fn changed(now: f64) {
    DUE.set(Some(now + PAUSE));
}

/// Each poll of the app: the save that is due.
pub fn sync(now: f64, tx: &mut rune::Tx) {
    let Some(due) = DUE.get() else { return };
    if now < due {
        tx.wake_at(due);
        return;
    }
    DUE.set(None);
    save();
}

/// Writes the place now (the window closes, the app quits). A maximized window keeps the size
/// and the place that it returns to.
pub fn save() {
    let Some(p) = HANDLE.with(|h| h.borrow().as_ref().and_then(rune::WindowHandle::placement)) else { return };
    let before = LAST.get();
    let next = if p.maximized || p.full_screen {
        let kept = p.restore.map(|(at, size)| (at, size, p.scale)).map(|(at, (w, h), scale)| Saved { at, size: points((w, h), scale), scale, maximized: true });
        let now = Saved { at: p.position, size: points(p.content_size, p.scale), scale: p.scale, maximized: true };
        // Only Windows gives `restore`.
        kept.or_else(|| before.map(|b| on_display_of(b, &now, p.display))).unwrap_or(Saved { size: DEFAULT, ..now })
    } else if p.minimized {
        return;
    } else {
        Saved { at: p.position, size: points(p.content_size, p.scale), scale: p.scale, maximized: false }
    };
    let next = Saved { maximized: p.maximized, ..next };
    if before == Some(next) {
        return;
    }
    LAST.set(Some(next));
    // `options` cannot see the displays: a window that returns to a display that is gone moves to the first one.
    if before.is_some_and(|b| b.maximized) && !next.maximized && !p.full_screen {
        let displays = displays();
        if let Some(((x, y), _)) = displays.first().filter(|_| !on_screen(&next, &displays)) {
            HANDLE.with(|h| {
                if let Some(w) = h.borrow().as_ref() {
                    w.set_position((x + 40, y + 40));
                }
            });
        }
    }
    let body = json!({"x": next.at.0, "y": next.at.1, "width": next.size.0, "height": next.size.1, "scale": next.scale, "maximized": next.maximized});
    let path = file();
    let _ = path.parent().map(std::fs::create_dir_all);
    if let Err(e) = std::fs::write(&path, body.to_string()) {
        eprintln!("marionette: {}: {e}", path.display());
    }
}

fn points((w, h): (u32, u32), scale: f64) -> (f32, f32) {
    let s = if scale > 0.0 { scale } else { 1.0 };
    ((f64::from(w) / s) as f32, (f64::from(h) / s) as f32)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_saved_place_has_the_minimum_size() {
        let s = parse(r#"{"x": 10, "y": 20.4, "width": 100, "height": 700, "scale": 2, "maximized": false}"#).unwrap();
        assert_eq!((s.at, s.size, s.scale), ((10, 20), (900.0, 700.0), 2.0));
        assert_eq!(parse(r#"{"x": 1, "y": 1, "width": null}"#), None);
        assert_eq!(parse("not json"), None);
    }

    #[test]
    fn a_maximized_window_opens_at_its_place() {
        let s = |maximized| Some(Saved { at: (3000, 60), size: (900.0, 600.0), scale: 2.0, maximized });
        let p = placement(s(true)).unwrap();
        assert_eq!((p.position, p.content_size, p.maximized), ((3000, 60), (1800, 1200), true));
        assert_eq!(placement(s(false)), None, "`ready` puts it back after a check of the displays");
    }

    /// Super+Shift+Right on X11 moves a maximized window to the next display.
    #[test]
    fn a_maximized_window_returns_on_the_display_that_it_is_on() {
        let displays = [((0, 0), (1920u32, 1080u32)), ((1920, 0), (1920, 1080))];
        let s = |at, size| Saved { at, size, scale: 1.0, maximized: true };
        let before = s((100, 60), (900.0, 600.0));
        assert_eq!(on_display_of(before, &s((0, 0), (1920.0, 1040.0)), Some(displays[0])), before);
        let now = s((1920, 0), (1920.0, 1040.0));
        // The second place starts on the first display and ends on the second one.
        for before in [before, s((1200, 60), (900.0, 600.0))] {
            assert_eq!(on_display_of(before, &now, Some(displays[1])), s((1920, 0), (900.0, 600.0)));
        }
        // A Mac: the display at the right starts at 1512 points, and the first one ends at pixel 3024.
        let before = Saved { scale: 2.0, ..before };
        assert_eq!(on_display_of(before, &s((1512, 25), (1920.0, 1000.0)), Some(((1512, 0), (1920, 1080)))).at, (1512, 25));
    }

    #[test]
    fn a_window_on_a_missing_display_is_not_put_back() {
        let main = [((0, 0), (2880u32, 1800u32))];
        let s = |at| Saved { at, size: (900.0, 600.0), scale: 2.0, maximized: false };
        assert!(on_screen(&s((100, 60)), &main));
        assert!(on_screen(&s((-1700, 60)), &main));
        assert!(!on_screen(&s((-1770, 60)), &main));
        assert!(!on_screen(&s((3000, 60)), &main));
        assert!(on_screen(&s((3000, 60)), &[main[0], ((2880, 0), (1920, 1080))]));
        assert!(!on_screen(&s((100, -900)), &main));
    }
}
