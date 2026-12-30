//! Local wall time for the advice receipts, as `toLocaleString()` gives it in the en-US locale.

use rune::time::LocalTime;

/// `new Date(ts * 1000).toLocaleString()` in en-US, for example `12/21/2026, 3:04:05 PM`.
pub fn locale_string(ts: f64) -> String {
    format(LocalTime::at((ts * 1000.0).floor() as i64))
}

fn format(t: LocalTime) -> String {
    let h12 = if t.hour % 12 == 0 { 12 } else { t.hour % 12 };
    let ampm = if t.hour < 12 { "AM" } else { "PM" };
    format!("{}/{}/{}, {h12}:{:02}:{:02} {ampm}", t.month, t.day, t.year, t.minute, t.second)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_time_shows_in_the_zone_of_the_system() {
        let at = 1_797_822_245_000;
        assert_eq!(format(LocalTime::at_offset(at, 0)), "12/21/2026, 3:04:05 AM");
        assert_eq!(format(LocalTime::at_offset(at, 9 * 3600)), "12/21/2026, 12:04:05 PM");
        assert_eq!(locale_string(at as f64 / 1000.0), format(LocalTime::at(at)));
    }
}
