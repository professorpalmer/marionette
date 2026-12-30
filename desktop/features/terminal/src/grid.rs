//! The screen of the card: the Ghostty snapshot drawn as xterm.js draws it in React
//! (`TerminalPane.tsx`): 12 px `MONO_STACK`, rows of 14 px, the xterm default ANSI colors, bold
//! text in the bright color (`drawBoldTextInBrightColors`), and a block cursor only while the
//! terminal has the keyboard.

use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;

use rune::text::Span;
use rune::tok::Family;
use rune::{Color, GridRow, TextDecoration, TextStyle};
use terminal::{CellFlags, Rgb, TerminalRow, TerminalSnapshot, TerminalTheme};

/// xterm `fontSize: 12`.
pub const FONT_PX: f32 = 12.0;
/// The xterm row height of SF Mono at 12 px: 14 px (`.xterm-rows > div` in the React reference).
pub const CELL_H: f32 = 14.0;

/// `theme.background`, `foreground`, `cursor`, `selectionBackground` (`TerminalPane.tsx`).
pub const BG: Rgb = Rgb::new(0x0a, 0x0a, 0x0c);
pub const FG: Rgb = Rgb::new(0xd4, 0xd4, 0xd8);
pub const CURSOR: Rgb = Rgb::new(0x7c, 0x8c, 0xff);
pub const SELECTION: Rgb = Rgb::new(0x2a, 0x2a, 0x3a);

/// The xterm.js default ANSI 16 (`DEFAULT_ANSI_COLORS`, the Tango set). The React theme sets no
/// ANSI color, so xterm uses these.
pub const ANSI: [Rgb; 16] = [
    Rgb::new(0x2e, 0x34, 0x36),
    Rgb::new(0xcc, 0x00, 0x00),
    Rgb::new(0x4e, 0x9a, 0x06),
    Rgb::new(0xc4, 0xa0, 0x00),
    Rgb::new(0x34, 0x65, 0xa4),
    Rgb::new(0x75, 0x50, 0x7b),
    Rgb::new(0x06, 0x98, 0x9a),
    Rgb::new(0xd3, 0xd7, 0xcf),
    Rgb::new(0x55, 0x57, 0x53),
    Rgb::new(0xef, 0x29, 0x29),
    Rgb::new(0x8a, 0xe2, 0x34),
    Rgb::new(0xfc, 0xe9, 0x4f),
    Rgb::new(0x72, 0x9f, 0xcf),
    Rgb::new(0xad, 0x7f, 0xa8),
    Rgb::new(0x34, 0xe2, 0xe2),
    Rgb::new(0xee, 0xee, 0xec),
];

/// The Ghostty theme of the React xterm.
pub fn theme() -> TerminalTheme {
    TerminalTheme { dark: true, fg: FG, bg: BG, cursor: CURSOR, selection_alpha: 1.0, ansi_base: ANSI }
}

/// `MONO_FONTS` after the names that Chromium skips: it ignores `ui-monospace`, and
/// `SFMono-Regular` is not an installed name, so the React xterm draws in Menlo on a Mac
/// (cell 7.23 px at 12 px, Rune measures Menlo at 7.22 px and the system mono face at 7.42 px).
const FAMILY: Family = Family::Named("Menlo, Cascadia Mono, Consolas, Liberation Mono");

/// The step of the React xterm text: 14.33 device px at 2x for each character (probed
/// 2026-12-11 on the 1280 and 1680 `colors` references). The xterm DOM renderer sets a row as
/// one text run, so Chromium's advance spaces it, a little narrower than the 7.23 pt cell.
const TEXT_STEP: f32 = 7.167;

/// The face at 12 px on a 14 px line, with no tracking.
fn face() -> TextStyle {
    TextStyle::new(FONT_PX, 400.0).family(FAMILY).lh(CELL_H).tracking(0.0)
}

/// The text style of a row: the face, spaced as React spaces it.
pub fn style() -> TextStyle {
    face().tracking(TEXT_STEP - cell_w())
}

/// The cell width: the advance of the face, as xterm measures it (`W` repeated, not rounded).
pub fn cell_w() -> f32 {
    thread_local! {
        static W: std::cell::Cell<(u64, f32)> = const { std::cell::Cell::new((u64::MAX, 0.0)) };
    }
    let epoch = rune::text::font_epoch();
    W.with(|c| {
        let (e, w) = c.get();
        if e == epoch && w > 0.0 {
            return w;
        }
        let a = rune::text::advance("WWWWWWWWWW", face()) / 10.0;
        let w = if a > 1.0 { a } else { FONT_PX * 0.6 };
        c.set((epoch, w));
        w
    })
}

/// The color that a cell draws its text in. xterm draws bold text of the first 8 ANSI colors
/// in the bright one, and faint text at half opacity.
fn cell_fg(rgb: Rgb, flags: CellFlags) -> Color {
    let rgb = if flags.contains(CellFlags::BOLD) {
        ANSI[..8].iter().position(|c| *c == rgb).map_or(rgb, |i| ANSI[i + 8])
    } else {
        rgb
    };
    let c = rgb.to_rune();
    if flags.contains(CellFlags::FAINT) { c.alpha(0.5) } else { c }
}

/// A cell that is not in the text of its row: a wide glyph, or one of another script.
struct Pinned {
    col: u16,
    width: u16,
    text: String,
    style: TextStyle,
    fg: Color,
    underline: Option<Color>,
    struck: bool,
}

/// One row: the narrow cells in one styled line, wide and other cells pinned to their columns,
/// and the background and selection runs.
fn grid_row(row: &TerminalRow, style: TextStyle) -> GridRow {
    let mut line = String::with_capacity(row.cells.len());
    let mut spans: Vec<Span> = Vec::new();
    let mut pinned: Vec<Pinned> = Vec::new();
    // The struck byte ranges of the line, one for each run of a color.
    let mut struck: Vec<(usize, usize, Color)> = Vec::new();
    for (i, cell) in row.cells.iter().enumerate() {
        if cell.flags.contains(CellFlags::WIDE_SPACER_TAIL) || cell.flags.contains(CellFlags::INVISIBLE) {
            line.push(' ');
            continue;
        }
        let fg = cell_fg(cell.fg, cell.flags);
        let bold = cell.flags.contains(CellFlags::BOLD);
        let italic = cell.flags.contains(CellFlags::ITALIC);
        let strike = cell.flags.contains(CellFlags::STRIKETHROUGH);
        let underline = (cell.underline != terminal::UnderlineKind::None).then(|| cell.underline_color.map_or(fg, Rgb::to_rune));
        let single = cell.grapheme.single_char();
        let narrow = single.is_some_and(|c| c.is_ascii_graphic() || c == ' ' || ('\u{00A0}'..='\u{024F}').contains(&c));
        if cell.width != 1 || !narrow {
            line.push(' ');
            if !cell.grapheme.is_empty() && single != Some(' ') {
                let mut st = style.tracking(0.0);
                if bold {
                    st.weight = 700.0;
                }
                st.italic = italic;
                pinned.push(Pinned { col: i as u16, width: u16::from(cell.width.max(1)), text: row.cell_string(cell), style: st, fg, underline, struck: strike });
            }
            continue;
        }
        let start = line.len();
        line.push(single.unwrap_or(' '));
        let end = line.len();
        if strike {
            match struck.last_mut() {
                Some(last) if last.1 == start && last.2 == fg => last.1 = end,
                _ => struck.push((start, end, fg)),
            }
        }
        let weight = bold.then_some(700.0);
        if let Some(last) = spans.last_mut()
            && last.end as usize == start
            && last.color == Some(fg)
            && last.weight == weight
            && last.italic == italic
            && last.underline == underline
        {
            last.end = end as u32;
        } else {
            let mut sp = Span::new(start, end).color(fg);
            sp.weight = weight;
            sp.italic = italic;
            sp.underline = underline;
            spans.push(sp);
        }
    }
    let keep = line.trim_end_matches(' ').len();
    line.truncate(keep);
    spans.retain_mut(|sp| {
        sp.end = sp.end.min(keep as u32);
        sp.end > sp.start
    });
    let mut out = GridRow::new(line, spans, style).wraps(row.wrapped);
    for (start, end, fg) in struck {
        // The spaces at the end of the row are cut off. Rune ignores an empty decoration.
        out = out.text_decoration(TextDecoration::strikethrough(start..end.min(keep)).color(fg));
    }
    for span in &row.bg_spans {
        if let Some(bg) = span.color {
            out = out.fill(span.start_col, span.end_col, bg.to_rune());
        }
        if span.selected {
            out = out.fill(span.start_col, span.end_col, SELECTION.to_rune());
        }
    }
    for p in pinned {
        let len = p.text.len();
        out = out.cell(p.col, p.width, p.text, p.style, p.fg);
        if let Some(c) = p.underline {
            out = out.cell_decoration(p.col, TextDecoration::underline(0..len).color(c));
        }
        if p.struck {
            out = out.cell_decoration(p.col, TextDecoration::strikethrough(0..len).color(p.fg));
        }
    }
    out
}

thread_local! {
    /// The rows of the last frame by (row id, content hash), so an unchanged row keeps its
    /// shaped layout.
    static ROWS: RefCell<HashMap<(u128, u64), Rc<GridRow>>> = RefCell::new(HashMap::new());
}

/// The rows of `snap`, `slots` of them (blank rows after the screen).
pub fn rows(snap: &TerminalSnapshot, slots: usize) -> Vec<Rc<GridRow>> {
    let style = style();
    ROWS.with_borrow_mut(|cache| {
        let mut next = HashMap::with_capacity(snap.screen_rows.len());
        let mut out = Vec::with_capacity(slots);
        for i in 0..slots.max(snap.screen_rows.len()) {
            let Some(r) = snap.screen_rows.get(i) else {
                out.push(Rc::new(GridRow::new(String::new(), Vec::new(), style)));
                continue;
            };
            let key = (r.id, r.content_hash);
            let row = cache.get(&key).cloned().unwrap_or_else(|| Rc::new(grid_row(r, style)));
            next.insert(key, row.clone());
            out.push(row);
        }
        *cache = next;
        out
    })
}

/// The text under the cursor, drawn in the background color over the block (xterm
/// `cursorAccent` is the background).
pub fn cursor_text(snap: &TerminalSnapshot) -> Option<String> {
    let row = snap.screen_rows.get(usize::from(snap.cursor.row))?;
    let cell = row.cells.get(usize::from(snap.cursor.col))?;
    let s = row.cell_string(cell);
    (!s.trim().is_empty()).then_some(s)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bold_takes_the_bright_color() {
        let red = cell_fg(ANSI[1], CellFlags::BOLD);
        assert_eq!(red, ANSI[9].to_rune());
        assert_eq!(cell_fg(ANSI[1], CellFlags::default()), ANSI[1].to_rune());
        let other = Rgb::new(1, 2, 3);
        assert_eq!(cell_fg(other, CellFlags::BOLD), other.to_rune());
    }
}
