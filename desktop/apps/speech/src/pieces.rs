//! Where a long dictation is cut, and which sound is speech.

/// Samples in one second.
pub const RATE: usize = 16_000;
/// A piece up to this length stays open.
const LONG: usize = 15 * RATE;
/// A cut leaves this much sound on each side.
const SIDE: usize = 3 * RATE;
/// The length of sound that is measured at a time.
const WINDOW: usize = RATE / 5;
/// A shorter piece has no word.
const SHORT: usize = RATE * 3 / 10;
/// Softer than this is silence (full scale is 1). Quiet speech has about 0.01.
const SOFT: f32 = 0.002;

fn loudness(sound: &[f32]) -> f32 {
    (sound.iter().map(|s| s * s).sum::<f32>() / sound.len().max(1) as f32).sqrt()
}

/// True when a piece can hold a word: a part of a second gives only an invented one.
pub fn has_sound(piece: &[f32]) -> bool {
    // Whole windows only, and the last one again from the end: one click in a short rest is no sound.
    piece.len() >= SHORT && piece.chunks_exact(WINDOW).chain([&piece[piece.len() - WINDOW..]]).any(|w| loudness(w) > SOFT)
}

/// The middle of the quietest moment of a long piece: between two words, best between two sentences.
pub fn cut_at(piece: &[f32]) -> Option<usize> {
    if piece.len() <= LONG {
        return None;
    }
    let last = LONG - SIDE - WINDOW;
    (SIDE..last).step_by(WINDOW / 4).min_by(|a, b| loudness(&piece[*a..a + WINDOW]).total_cmp(&loudness(&piece[*b..b + WINDOW]))).map(|at| at + WINDOW / 2)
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
        assert!(cut_at(&piece[..LONG]).is_none());
        piece[7 * RATE..7 * RATE + RATE / 2].fill(0.0);
        let cut = cut_at(&piece).unwrap();
        assert!((7 * RATE..7 * RATE + RATE / 2).contains(&cut), "{cut}");
        assert!(has_sound(&piece) && !has_sound(&[0.0005; RATE]) && !has_sound(&[0.1; SHORT - 1]));
        assert_eq!(join("One.", "Two."), "One. Two.");
        assert_eq!(join("", "Two."), "Two.");
        assert_eq!(join("一。", "二。"), "一。二。");
        assert_eq!(join("我用iPhone", "拍照。"), "我用iPhone拍照。");
        let mut click = vec![0.0; RATE + 1];
        click[RATE] = 0.1;
        assert!(!has_sound(&click));
        piece[7 * RATE..8 * RATE].fill(0.1);
        piece[LONG - SIDE - RATE / 10..LONG - SIDE + RATE / 2].fill(0.0);
        assert!(cut_at(&piece).unwrap() <= LONG - SIDE);
    }
}
