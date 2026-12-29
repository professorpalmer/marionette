//! Local wall time for the schedule run history, as `toLocaleString()` gives it in the en-US locale.
//! A copy of `mn-composer` `clock.rs`: a feature crate does not depend on another one.

use rune::time::LocalTime;

/// `new Date(ts * 1000).toLocaleString()` in en-US, for example `12/21/2026, 3:04:05 PM`.
pub fn locale_string(ts: f64) -> String {
    // JavaScript `Date` holds 8.64e15 ms at most each side of the epoch.
    if !ts.is_finite() || ts.abs() > 8.64e12 {
        return "Invalid Date".into();
    }
    let t = LocalTime::at((ts * 1000.0) as i64);
    let h12 = if t.hour % 12 == 0 { 12 } else { t.hour % 12 };
    let ampm = if t.hour < 12 { "AM" } else { "PM" };
    format!("{}/{}/{}, {h12}:{:02}:{:02} {ampm}", t.month, t.day, t.year, t.minute, t.second)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn out_of_range_times_do_not_overflow() {
        assert_eq!(locale_string(f64::MAX), "Invalid Date");
        assert_eq!(locale_string(f64::NAN), "Invalid Date");
        assert!(locale_string(1_800_000_000.0).contains(", "));
    }
}
