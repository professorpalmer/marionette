//! The pure rules of the pointer: which cell it is on, what the mouse report of a program gets,
//! and how fast a selection drag scrolls past the edge (xterm `SelectionService.ts`).

use rune::PointerButton;
use terminal::MouseBtn;

/// The time between two scroll steps of a drag past the edge (`DRAG_SCROLL_INTERVAL`).
pub const EDGE_STEP_S: f64 = 0.05;
/// The distance past the edge that gives the full speed (`DRAG_SCROLL_MAX_THRESHOLD`).
const EDGE_FAR: f32 = 50.0;
/// The most rows of one step (`DRAG_SCROLL_MAX_SPEED`).
const EDGE_ROWS: f32 = 15.0;

/// The rows that one step scrolls while the pointer is at `y` of a screen of height `h`
/// (`_getMouseEventScrollAmount`): negative above it, positive below it, 0 in it.
pub fn edge_rows(y: f32, h: f32) -> isize {
    let past = if y < 0.0 {
        y
    } else if y > h {
        y - h
    } else {
        return 0;
    };
    let part = past.clamp(-EDGE_FAR, EDGE_FAR) / EDGE_FAR;
    (part.signum() + (part * (EDGE_ROWS - 1.0)).round()) as isize
}

/// The size of the screen.
#[derive(Clone, Copy, Debug)]
pub struct Screen {
    /// The size of a cell in points.
    pub cell: (f32, f32),
    /// The size of a cell in the pixels that Ghostty knows.
    pub px: (u32, u32),
    pub cols: u16,
    pub rows: u16,
}

impl Screen {
    /// The cell under the point, or the nearest one.
    pub fn cell_at(&self, x: f32, y: f32) -> (u16, u16) {
        // The cast gives 0 for a negative number.
        let at = |p: f32, size: f32, n: u16| ((p / size).floor() as u16).min(n.saturating_sub(1));
        (at(x, self.cell.0, self.cols), at(y, self.cell.1, self.rows))
    }

    /// The point for a mouse report, in Ghostty pixels: the middle of the cell, or the place in
    /// it when the program asked for pixels (`exact`).
    pub fn report_point(&self, x: f32, y: f32, exact: bool) -> (f32, f32) {
        let (col, row) = self.cell_at(x, y);
        let at = |p: f32, size: f32, px: u32, cell: u16, n: u16| {
            let px = px as f32;
            if exact { (p * px / size).clamp(0.0, (f32::from(n) * px - 1.0).max(0.0)) } else { (f32::from(cell) + 0.5) * px }
        };
        (at(x, self.cell.0, self.px.0, col, self.cols), at(y, self.cell.1, self.px.1, row, self.rows))
    }
}

/// The report button of a pointer button.
pub fn button(b: PointerButton) -> MouseBtn {
    match b {
        PointerButton::Primary => MouseBtn::Left,
        PointerButton::Middle => MouseBtn::Middle,
        PointerButton::Secondary => MouseBtn::Right,
        _ => MouseBtn::None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_drag_scrolls_only_past_the_edges_and_faster_far_away() {
        assert_eq!([0.0, 50.0, 100.0].map(|y| edge_rows(y, 100.0)), [0, 0, 0]);
        assert_eq!([-1.0, -25.0, -50.0, -900.0].map(|y| edge_rows(y, 100.0)), [-1, -8, -15, -15]);
        assert_eq!([101.0, 125.0, 900.0].map(|y| edge_rows(y, 100.0)), [1, 8, 15]);
    }

    #[test]
    fn a_report_names_the_cell_or_the_pixel() {
        let s = Screen { cell: (7.0, 14.0), px: (14, 28), cols: 80, rows: 24 };
        assert_eq!(s.cell_at(8.0, 29.0), (1, 2));
        assert_eq!(s.cell_at(-5.0, 9000.0), (0, 23));
        assert_eq!(s.report_point(8.0, 29.0, false), (21.0, 70.0));
        assert_eq!(s.report_point(8.0, 29.0, true), (16.0, 58.0));
        assert_eq!(s.report_point(-5.0, 9000.0, true), (0.0, 671.0));
    }
}
