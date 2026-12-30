//! Where a long dictation is cut, and which sound is speech.

/// Samples in one second.
pub const RATE: usize = 16_000;
/// The longest open piece, and the longest one of a very slow computer. A longer piece has fewer
/// faults, and a shorter one gives its text sooner.
pub const LONG: usize = 15 * RATE;
const LEAST: usize = 6 * RATE;
/// The length of sound that is measured at a time.
const WINDOW: usize = RATE / 5;
/// A shorter piece has no word.
const SHORT: usize = RATE * 3 / 10;
/// Softer than this is silence (full scale is 1). Quiet speech has about 0.007.
const SOFT: f32 = 0.0015;

/// The mean height of the wave. With squares, one loud click counts as much as speech.
fn loudness(sound: &[f32]) -> f32 {
    sound.iter().map(|s| s.abs()).sum::<f32>() / sound.len().max(1) as f32
}

/// True when a piece can hold a word: a part of a second gives only an invented one.
pub fn has_sound(piece: &[f32]) -> bool {
    // Whole windows only, and the last one again from the end: one click in a short rest is no sound.
    piece.len() >= SHORT && piece.chunks_exact(WINDOW).chain([&piece[piece.len() - WINDOW..]]).any(|w| loudness(w) > SOFT)
}

/// How long a piece can stay open when `sound` samples took `work` seconds: its text comes after about one second.
pub fn limit(sound: usize, work: f32) -> usize {
    ((sound as f32 / work.max(0.001)) as usize).clamp(LEAST, LONG)
}

/// The middle of the quietest moment of a piece over `limit`: between two words, best between two sentences.
pub fn cut_at(piece: &[f32], limit: usize) -> Option<usize> {
    if piece.len() <= limit {
        return None;
    }
    // A cut leaves this much sound on each side.
    let side = (limit / 3).min(3 * RATE);
    let last = limit - side - WINDOW;
    (side..last).step_by(WINDOW / 4).min_by(|a, b| loudness(&piece[*a..a + WINDOW]).total_cmp(&loudness(&piece[*b..b + WINDOW]))).map(|at| at + WINDOW / 2)
}

/// Two texts with one space between them. Chinese and Japanese put no space between sentences.
pub fn join(a: &str, b: &str) -> String {
    let wide = |c: char| ('\u{2e80}'..='\u{9fff}').contains(&c) || ('\u{ff00}'..='\u{ffef}').contains(&c);
    let space = !a.is_empty() && !b.is_empty() && !a.ends_with(wide) && !b.starts_with(wide);
    format!("{a}{}{b}", if space { " " } else { "" })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_long_piece_is_cut_in_its_pause() {
        let mut piece = vec![0.1; LONG + RATE];
        assert!(cut_at(&piece[..LONG], LONG).is_none());
        piece[7 * RATE..7 * RATE + RATE / 2].fill(0.0);
        let cut = cut_at(&piece, LONG).unwrap();
        assert!((7 * RATE..7 * RATE + RATE / 2).contains(&cut), "{cut}");
        assert!(has_sound(&piece) && !has_sound(&[0.0005; RATE]) && !has_sound(&[0.1; SHORT - 1]));
        assert_eq!(join("One.", "Two."), "One. Two.");
        assert_eq!(join("", "Two."), "Two.");
        assert_eq!(join("一。", "二。"), "一。二。");
        assert_eq!(join("我用iPhone", "拍照。"), "我用iPhone拍照。");
        let mut click = vec![0.0; RATE + 1];
        click[RATE] = 1.0;
        assert!(!has_sound(&click));
        piece[7 * RATE..8 * RATE].fill(0.1);
        piece[12 * RATE - RATE / 10..12 * RATE + RATE / 2].fill(0.0);
        assert!(cut_at(&piece, LONG).unwrap() <= 12 * RATE);
        assert_eq!((limit(10 * RATE, 0.1), limit(10 * RATE, 1.0), limit(10 * RATE, 9.0)), (LONG, 10 * RATE, LEAST));
        assert!((2 * RATE..=4 * RATE).contains(&cut_at(&piece, LEAST).unwrap()));
    }
}
