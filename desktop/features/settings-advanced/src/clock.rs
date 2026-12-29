//! Local wall time for the schedule run history, as `toLocaleString()` gives it in the en-US locale.
//! A copy of `mn-composer` `clock.rs`: a feature crate does not depend on another one.
//!
//! The standard library has no time zones. The offset comes from the zone file of the system
//! (`$TZ` or `/etc/localtime`, TZif). Without a zone file the time is UTC.

use std::sync::OnceLock;

/// One zone: the transition times (seconds since the epoch) and the UTC offset after each.
struct Zone {
    times: Vec<i64>,
    offsets: Vec<i64>,
    /// The offset before the first transition, or of a zone with no transitions.
    first: i64,
}

fn zone() -> &'static Option<Zone> {
    static Z: OnceLock<Option<Zone>> = OnceLock::new();
    Z.get_or_init(|| {
        let path = match std::env::var("TZ") {
            Ok(tz) if !tz.is_empty() => {
                let name = tz.trim_start_matches(':');
                if name.starts_with('/') { name.to_owned() } else { format!("/usr/share/zoneinfo/{name}") }
            }
            _ => "/etc/localtime".to_owned(),
        };
        std::fs::read(path).ok().and_then(|b| parse_tzif(&b))
    })
}

fn be32(b: &[u8], at: usize) -> Option<i64> {
    Some(i32::from_be_bytes(b.get(at..at + 4)?.try_into().ok()?) as i64)
}

fn be64(b: &[u8], at: usize) -> Option<i64> {
    Some(i64::from_be_bytes(b.get(at..at + 8)?.try_into().ok()?))
}

/// Reads a TZif file (RFC 8536). It uses the 64-bit block of version 2 and later files.
fn parse_tzif(b: &[u8]) -> Option<Zone> {
    if b.get(0..4)? != b"TZif" {
        return None;
    }
    let counts = |base: usize| -> Option<[usize; 6]> {
        let mut c = [0usize; 6];
        for (i, v) in c.iter_mut().enumerate() {
            *v = be32(b, base + 20 + 4 * i)? as usize;
        }
        Some(c)
    };
    let [isut, isstd, leap, timecnt, typecnt, charcnt] = counts(0)?;
    let v1_len = 44 + timecnt * 5 + typecnt * 6 + charcnt + leap * 8 + isstd + isut;
    let (base, wide) = if b[4] >= b'2' && b.get(v1_len..v1_len + 4) == Some(b"TZif") { (v1_len, true) } else { (0, false) };
    let [_, _, _, timecnt, typecnt, _] = counts(base)?;
    let step = if wide { 8 } else { 4 };
    let mut at = base + 44;
    let mut times = Vec::with_capacity(timecnt);
    for i in 0..timecnt {
        times.push(if wide { be64(b, at + i * step)? } else { be32(b, at + i * step)? });
    }
    at += timecnt * step;
    let idx: Vec<usize> = b.get(at..at + timecnt)?.iter().map(|&i| i as usize).collect();
    at += timecnt;
    let mut types = Vec::with_capacity(typecnt);
    for i in 0..typecnt {
        types.push(be32(b, at + i * 6)?);
    }
    let offsets = idx.iter().map(|&i| types.get(i).copied()).collect::<Option<Vec<_>>>()?;
    Some(Zone { times, offsets, first: *types.first()? })
}

/// The UTC offset in seconds at `t`.
fn offset_at(t: i64) -> i64 {
    let Some(z) = zone() else { return 0 };
    match z.times.partition_point(|&x| x <= t) {
        0 => z.first,
        n => z.offsets[n - 1],
    }
}

/// Days since 1970-01-01 to (year, month, day), proleptic Gregorian.
fn civil(days: i64) -> (i64, i64, i64) {
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    (yoe + era * 400 + i64::from(m <= 2), m, d)
}

/// `new Date(ts * 1000).toLocaleString()` in en-US, for example `12/21/2026, 3:04:05 PM`.
pub fn locale_string(ts: f64) -> String {
    // JavaScript `Date` holds 8.64e15 ms at most each side of the epoch.
    if !ts.is_finite() || ts.abs() > 8.64e12 {
        return "Invalid Date".into();
    }
    let t = ts.floor() as i64;
    let local = t + offset_at(t);
    let (y, m, d) = civil(local.div_euclid(86_400));
    let secs = local.rem_euclid(86_400);
    let (h, min, s) = (secs / 3600, secs / 60 % 60, secs % 60);
    let h12 = if h % 12 == 0 { 12 } else { h % 12 };
    let ampm = if h < 12 { "AM" } else { "PM" };
    format!("{m}/{d}/{y}, {h12}:{min:02}:{s:02} {ampm}")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn civil_dates() {
        assert_eq!(civil(0), (1970, 1, 1));
        assert_eq!(civil(20_799), (2026, 12, 12));
        assert_eq!(civil(-1), (1969, 12, 31));
    }

    #[test]
    fn out_of_range_times_do_not_overflow() {
        assert_eq!(locale_string(f64::MAX), "Invalid Date");
        assert_eq!(locale_string(f64::NAN), "Invalid Date");
        assert!(locale_string(1_800_000_000.0).contains(", "));
    }
}
