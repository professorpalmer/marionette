//! Number words of the Economics panel. Each function names its React source.

use serde_json::Value;

/// A finite number, or none (`isFiniteNumber`).
pub fn num(v: Option<&Value>) -> Option<f64> {
    v.and_then(Value::as_f64).filter(|n| n.is_finite())
}

/// `v[k]` as a finite number.
pub fn field(v: &Value, k: &str) -> Option<f64> {
    num(v.get(k))
}

/// `v[k]` as text, empty when absent.
pub fn str_of<'a>(v: &'a Value, k: &str) -> &'a str {
    v.get(k).and_then(Value::as_str).unwrap_or_default()
}

/// JavaScript `toFixed(digits)`.
pub fn fixed(n: f64, digits: usize) -> String {
    format!("{n:.digits$}")
}

/// `EconomicsDurable.fmtUnknownMoney`: unknown stays an em dash, never a measured $0.
pub fn unknown_money(v: Option<f64>) -> String {
    match v {
        None => "\u{2014}".into(),
        Some(n) if n < 0.001 && n != 0.0 => format!("${}", fixed(n, 4)),
        Some(n) if n < 0.01 && n != 0.0 => format!("${}", fixed(n, 3)),
        Some(n) => format!("${}", fixed(n, 2)),
    }
}

/// `ledgerDisplay.formatUsd`.
pub fn usd(n: f64) -> String {
    if n == 0.0 {
        "$0.00".into()
    } else if n < 0.001 {
        format!("${}", fixed(n, 4))
    } else if n < 0.01 {
        format!("${}", fixed(n, 3))
    } else {
        format!("${}", fixed(n, 2))
    }
}

/// `CostBreakdown.fmtCost`: zero, negative and unknown give "$0.00".
pub fn cost(n: f64) -> String {
    if !n.is_finite() || n <= 0.0 { "$0.00".into() } else { usd(n) }
}

/// `toFixed(1).replace(/\.0$/, "")`.
fn one_place(n: f64) -> String {
    let s = fixed(n, 1);
    s.strip_suffix(".0").map(str::to_owned).unwrap_or(s)
}

/// `ledgerDisplay.formatTokenCount` (and `CostBreakdown.fmtTokens` for a positive count).
pub fn tokens(n: f64) -> String {
    if !n.is_finite() || n <= 0.0 {
        return "0".into();
    }
    if n >= 999_950.0 {
        format!("{}M", one_place(n / 1_000_000.0))
    } else if n >= 1_000.0 {
        format!("{}k", one_place(n / 1_000.0))
    } else {
        format!("{}", n as i64)
    }
}

/// JavaScript `Math.round(x * 100)` as a percent word.
pub fn round_percent(ratio: f64) -> String {
    format!("{}%", (ratio * 100.0 + 0.5).floor() as i64)
}

/// `CostBreakdown.formatCacheHitPercent`.
pub fn cache_hit_percent(ratio: Option<f64>) -> Option<String> {
    let r = ratio?;
    if r <= 0.0 || r > 1.0 {
        return None;
    }
    let pct = r * 100.0;
    Some(if pct >= 10.0 {
        format!("{}%", (pct + 0.5).floor() as i64)
    } else if pct >= 1.0 {
        format!("{}%", fixed(pct, 1))
    } else {
        "<1%".into()
    })
}

/// `n word` or `n words`.
pub fn plural(n: i64, word: &str) -> String {
    format!("{n} {word}{}", if n == 1 { "" } else { "s" })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn money_words_match_react() {
        assert_eq!(unknown_money(None), "\u{2014}");
        assert_eq!(unknown_money(Some(0.0)), "$0.00");
        assert_eq!(unknown_money(Some(0.00042)), "$0.0004");
        assert_eq!(unknown_money(Some(0.0062)), "$0.006");
        assert_eq!(unknown_money(Some(1.8718)), "$1.87");
        assert_eq!(usd(0.0), "$0.00");
        assert_eq!(cost(-1.0), "$0.00");
    }

    #[test]
    fn token_words_match_react() {
        assert_eq!(tokens(4_812_340.0), "4.8M");
        assert_eq!(tokens(3_000_000.0), "3M");
        assert_eq!(tokens(24_000.0), "24k");
        assert_eq!(tokens(950.0), "950");
        assert_eq!(cache_hit_percent(Some(0.655)).as_deref(), Some("66%"));
        assert_eq!(cache_hit_percent(Some(0.0)), None);
        assert_eq!(cache_hit_percent(Some(0.05)).as_deref(), Some("5.0%"));
    }
}
