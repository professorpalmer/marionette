//! The session's accounting from the usage ledger (React `components/LedgerBreakdown.tsx` and
//! `lib/ledgerDisplay.ts`).

use crate::fmt::{field, plural, round_percent, str_of, tokens, usd};
use crate::style::{line, para, sans, snug, spread, stat, stat_box, stat_grid, tnum};
use marionette_ui::tokens::{colors, rem};
use rune::{El, col, el};
use serde_json::Value;

/// `PURPOSE_LABELS`.
fn purpose_label(purpose: &str) -> &str {
    match purpose {
        "pilot" => "Pilot",
        "swarm" => "Swarm workers",
        "compaction" => "Compaction",
        "vision" => "Image reading",
        "cache_keep_warm" => "Cache keep-warm",
        "advisor" => "Advisor",
        "inline_edit" => "Inline edits",
        "wiki_synthesis" => "Wiki answers",
        "wiki_ingest" => "Wiki ingest",
        "skill_distill" => "Skill distilling",
        "doctor" => "Doctor",
        "repair" => "Repair",
        "unattributed" => "Other",
        other => other,
    }
}

/// `BILLING_LABELS`.
fn billing_label(billing: &str) -> &str {
    match billing {
        "metered" => "pay-as-you-go",
        "plan" => "plan",
        "local" => "local",
        other => other,
    }
}

fn n(b: &Value, k: &str) -> f64 {
    field(b, k).unwrap_or(0.0)
}

/// `hasLedger`: a session with ledger rows is shown from the ledger.
pub fn has_ledger(view: Option<&Value>) -> bool {
    view.is_some_and(|v| n(v, "calls") > 0.0)
}

/// `money(bucket, billing)`.
fn money(b: &Value, billing: &str) -> String {
    match billing {
        "plan" => {
            let list = n(b, "list_usd");
            if list > 0.0 { format!("$0 \u{b7} {} list", usd(list)) } else { "$0".into() }
        }
        "local" => "$0".into(),
        _ => {
            let known = usd(n(b, "cash_usd"));
            let unpriced = n(b, "unpriced_calls") as i64;
            if unpriced > 0 { format!("{known} + {unpriced} unpriced") } else { known }
        }
    }
}

/// `Object.entries` of an object field, in its JSON order.
fn entries(v: &Value) -> Vec<(&String, &Value)> {
    v.as_object().map(|m| m.iter().collect()).unwrap_or_default()
}

/// The tooltip delay of the panel, as the native `title` of Chromium.
const HELP_DELAY_S: f64 = 2.0;

/// `spendTitle` of `ledgerDisplay.ts`.
fn spend_title(v: &Value) -> &'static str {
    if str_of(v, "spent_confidence") == "none" {
        "No pay-as-you-go spend recorded for this session."
    } else if v.get("spent_exact").and_then(Value::as_bool) == Some(true) {
        "Cash spent this session, from the providers' reported costs."
    } else {
        "Cash spent this session: provider-reported costs where given, otherwise the provider's published rates."
    }
}

/// `planTitle`, or the words for a session with no plan call.
fn plan_title(calls: f64) -> &'static str {
    if calls > 0.0 {
        "Included in your subscription: $0 extra cash. List price is what the same usage would cost pay-as-you-go."
    } else {
        "No subscription usage this session."
    }
}

/// A `flex justify-between mb-0.5` row of a purpose or a job. The margin of the last row
/// collapses into the `mb-3` of its block in React, so the last row gets none.
fn money_row(label: String, value: String, truncate: bool, last: bool) -> El {
    let c = colors();
    let left = line(label, sans(11.0, 400.0), c.muted);
    let left = if truncate { left.truncate().min_w(0.0) } else { left };
    spread(left, line(value, tnum(sans(11.0, 400.0)), c.txt), 0.0).mb(if last { 0.0 } else { rem(0.125) })
}

/// A `text-ui-10 text-faint mb-1` caption.
fn caption(words: &str) -> El {
    line(words, sans(10.0, 400.0), colors().faint).mb(rem(0.25))
}

pub fn view(v: &Value) -> El {
    let c = colors();
    let plan = &v["plan"];
    let approx = matches!(str_of(v, "spent_confidence"), "computed" | "mixed");
    let spend = format!("{}{}", if approx { "~" } else { "" }, usd(n(v, "spent_usd")));
    let unpriced = n(v, "unpriced_calls") as i64;
    let cache_hit = field(v, "cache_hit");
    let grid = stat_grid(
        vec![
            stat("Spent", &spend, c.txt).help_delay(HELP_DELAY_S).help(spend_title(v)),
            stat("On plans (list price)", &if n(plan, "calls") > 0.0 { usd(n(plan, "list_usd")) } else { "\u{2014}".into() }, c.txt).help_delay(HELP_DELAY_S).help(plan_title(n(plan, "calls"))),
            stat("Tokens", &tokens(n(v, "tokens")), c.txt),
            stat("Prompt cache", &cache_hit.map(round_percent).unwrap_or_else(|| "\u{2014}".into()), c.txt),
        ],
        rem(0.75),
        rem(0.625),
    );
    let mut stats = stat_box(rem(0.625), rem(0.625)).key("ledger-stats").mb(rem(0.75)).child(grid);
    if unpriced > 0 {
        let words = format!(
            "+ {}: no reported cost and no published rate for that model, so they are not in the total.",
            plural(unpriced, "unpriced call")
        );
        stats = stats.child(para(words, snug(10.0), c.warn.alpha(0.8)).mt(rem(0.5)));
    }
    let mut out = col()
        .key("ledger")
        .w_full()
        .px(rem(0.75))
        .py(rem(0.75))
        .child(para("Every model call this session, recorded once and priced when it was made.", snug(10.0), c.muted).mb(rem(0.5)))
        .child(stats)
        .child(caption("By model"));
    let mut routes = col().key("routes").w_full().mb(rem(0.75));
    for (i, r) in v.get("by_route").and_then(Value::as_array).map_or(&[][..], Vec::as_slice).iter().enumerate() {
        let billing = str_of(r, "billing");
        let mut sub = format!("{} \u{b7} {} \u{b7} {} calls", str_of(r, "provider"), billing_label(billing), n(r, "calls") as i64);
        if let Some(h) = field(r, "cache_hit") {
            sub.push_str(&format!(" \u{b7} {} cache", round_percent(h)));
        }
        let left = col()
            .w(0.0)
            .grow(1.0)
            .min_w(0.0)
            .pr(rem(0.5))
            .child(line(str_of(r, "model"), sans(11.0, 400.0), c.txt.alpha(0.9)).truncate().min_w(0.0).w_full().help_delay(HELP_DELAY_S).help(format!("{} \u{b7} {}", str_of(r, "provider"), str_of(r, "model"))))
            .child(para(sub, sans(10.0, 400.0), c.faint));
        routes = routes.child(
            rune::row()
                .key(format!("route-{i}"))
                .w_full()
                .py(rem(0.125))
                .child(left)
                .child(line(money(r, billing), tnum(sans(11.0, 400.0)), c.txt)),
        );
    }
    out = out.child(routes);
    let purposes = entries(&v["by_purpose"]);
    if purposes.len() > 1 {
        let mut list = col().key("purposes").w_full().mb(rem(0.75));
        let count = purposes.len();
        for (i, (p, b)) in purposes.into_iter().enumerate() {
            list = list.child(money_row(format!("{} \u{b7} {} calls", purpose_label(p), n(b, "calls") as i64), money(b, ""), false, i + 1 == count));
        }
        out = out.child(caption("By purpose")).child(list);
    }
    let jobs = entries(&v["by_job"]);
    if !jobs.is_empty() {
        let mut list = col().key("ledger-jobs").w_full().mb(rem(0.75));
        let count = jobs.len();
        for (i, (id, b)) in jobs.into_iter().enumerate() {
            let short: String = id.chars().take(12).collect();
            list = list.child(money_row(format!("{short} \u{b7} {} workers", n(b, "calls") as i64), money(b, ""), true, i + 1 == count).help_delay(HELP_DELAY_S).help(id.clone()));
        }
        out = out.child(caption("Swarm jobs")).child(list);
    }
    if let Some(day) = v.get("reconcile").and_then(|r| r.get("openrouter")).and_then(|o| o.get("day")) {
        let unrecorded = n(day, "unrecorded_usd");
        let extra = if unrecorded > 0.005 { format!(" ({} from other apps or unrecorded calls)", usd(unrecorded)) } else { String::new() };
        let words = format!(
            "OpenRouter today: {} recorded here, {} on the key{extra}.",
            usd(n(day, "ledger_usd")),
            usd(n(day, "account_usd"))
        );
        out = out.child(para(words, snug(10.0), c.muted));
    }
    el().w_full().child(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_titles_say_where_the_spend_comes_from() {
        let of = |confidence: &str, exact: bool| spend_title(&serde_json::json!({"spent_confidence": confidence, "spent_exact": exact}));
        assert!(of("none", true).starts_with("No pay-as-you-go"));
        assert!(of("exact", true).contains("reported costs."));
        assert!(of("mixed", false).contains("published rates"));
        assert!(plan_title(0.0).starts_with("No subscription"));
        assert!(plan_title(2.0).starts_with("Included"));
    }
}
