//! Local wall time for the row times, as the React `formatTime` gives them:
//! `toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", second: "2-digit"})` and
//! `toLocaleDateString()` in the en-US locale, for example `09:00:00 AM 12/12/2026`.

use rune::time::LocalTime;

/// React `formatTime(timestamp)` for a time in seconds since the epoch.
pub fn format_time(ts: f64) -> String {
    format(LocalTime::at((ts.floor() as i64).saturating_mul(1000)))
}

fn format(t: LocalTime) -> String {
    let h12 = if t.hour % 12 == 0 { 12 } else { t.hour % 12 };
    let ampm = if t.hour < 12 { "AM" } else { "PM" };
    format!("{h12:02}:{:02}:{:02} {ampm} {}/{}/{}", t.minute, t.second, t.month, t.day, t.year)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn formats_as_react() {
        assert_eq!(format(LocalTime::at_offset(20_799 * 86_400_000, 0)), "12:00:00 AM 12/12/2026");
        assert_eq!(format(LocalTime::at_offset(20_799 * 86_400_000, -5 * 3600)), "07:00:00 PM 12/11/2026");
    }
}
