//! The session meters when the session has no ledger rows (React `components/CostBreakdown.tsx`,
//! fed by `activeSessionUsage` of `lib/processUsage.ts`).

use crate::fmt::{cache_hit_percent, cost, field, str_of, tokens};
use crate::style::{edge, good, line, para, sans, snug, spread, stat, stat_box, stat_grid, tnum};
use marionette_ui::tokens::{colors, rem};
use rune::{El, col};
use serde_json::Value;

fn positive(v: Option<f64>) -> f64 {
    v.filter(|n| *n > 0.0).unwrap_or(0.0)
}

/// `routingSavingsCredited`.
fn routing_credited(basis: &str, usd: Option<f64>) -> f64 {
    let v = positive(usd);
    if v <= 0.0 {
        return 0.0;
    }
    match basis {
        "actual_usage" | "estimated" | "" => v,
        _ => 0.0,
    }
}

/// `delegationSavingsCredited`.
fn delegation_credited(basis: &str, usd: Option<f64>) -> f64 {
    let v = positive(usd);
    if v > 0.0 && (basis == "actual_usage" || basis.is_empty()) { v } else { 0.0 }
}

/// The pilot prompt-cache value: the gross value when it is known, else the capped value.
fn pilot_cache(d: &Value) -> f64 {
    match field(d, "cache_savings_gross_usd") {
        Some(g) => positive(Some(g)),
        None => positive(field(d, "cache_savings_usd")),
    }
}

/// Model selection value: measured delegation, else delegation, else routing.
fn model_selection(d: &Value) -> (f64, f64, f64) {
    let delegation = delegation_credited(str_of(d, "delegation_savings_basis"), field(d, "delegation_saved_usd"));
    let routing = routing_credited(str_of(d, "routing_savings_basis"), field(d, "routing_saved_usd"));
    let measured = str_of(d, "delegation_savings_basis") == "actual_usage";
    let pick = if measured { delegation } else if delegation > 0.0 { delegation } else { routing };
    (pick, delegation, routing)
}

/// `listPriceValueTotal`.
pub fn list_value_total(d: &Value) -> f64 {
    pilot_cache(d) + positive(field(d, "cache_saved_usd_swarm")) + model_selection(d).0 + positive(field(d, "tool_output_savings_usd"))
}

/// The evidence rank of `listPriceValueWeakestBasis`: measured 0, estimated 1, partial 2,
/// unknown 3.
fn weakest_basis(d: &Value) -> Option<u8> {
    let mut weakest: Option<u8> = (d.get("list_price_complete").and_then(Value::as_bool) == Some(false)).then_some(2);
    let mut weaker = |next: u8| weakest = Some(weakest.map_or(next, |w| w.max(next)));
    if pilot_cache(d) > 0.0 {
        weaker(match str_of(d, "cache_savings_basis") {
            "unknown" => 3,
            "capped" => 1,
            _ => 0,
        });
    }
    if positive(field(d, "cache_saved_usd_swarm")) > 0.0 {
        let unpriced = positive(field(d, "swarm_cache_unpriced_tokens")) > 0.0;
        weaker(match str_of(d, "swarm_cache_savings_basis") {
            "unknown" => 2,
            _ if unpriced => 2,
            "estimated" => 1,
            _ => 0,
        });
    }
    let (pick, delegation, _) = model_selection(d);
    if pick > 0.0 {
        let dbasis = str_of(d, "delegation_savings_basis");
        let rbasis = str_of(d, "routing_savings_basis");
        weaker(if dbasis == "actual_usage" || (delegation > 0.0 && dbasis != "estimated") {
            0
        } else if rbasis == "estimated" || rbasis.is_empty() {
            1
        } else {
            0
        });
    }
    if positive(field(d, "tool_output_savings_usd")) > 0.0 {
        weaker(1);
    }
    weakest
}

/// `listPriceValueHeading`.
fn value_heading(basis: Option<u8>) -> &'static str {
    match basis {
        Some(3) => "List-price value (unknown basis)",
        Some(2) => "List-price value (partial)",
        Some(1) => "List-price value (est.)",
        _ => "List-price value",
    }
}

/// `spendIsEstimated`.
fn spend_estimated(d: &Value) -> bool {
    match d.get("estimated").and_then(Value::as_bool) {
        Some(b) => b,
        None => str_of(d, "cost_source") != "provider",
    }
}

/// `cacheHitDisplay(data).percent`.
fn cache_percent(d: &Value) -> Option<String> {
    let reads = [
        field(d, "prompt_cache_read_tokens"),
        field(d, "tokens_cached"),
        Some(field(d, "pilot_cache_read_tokens").unwrap_or(0.0) + field(d, "swarm_cache_read_tokens").unwrap_or(0.0)),
    ]
    .into_iter()
    .flatten()
    .find(|v| *v > 0.0);
    reads?;
    ["prompt_cache_hit_ratio", "pilot_cache_hit_ratio", "swarm_cache_hit_ratio"]
        .into_iter()
        .find_map(|k| cache_hit_percent(field(d, k)))
}

/// `activeSessionUsage`: the persisted session total as meters, or none.
pub fn session_meters(usage: Option<&Value>) -> Option<Value> {
    let total = usage?.get("session_total")?;
    if str_of(total, "session_id").is_empty() || str_of(total, "read_status") == "unavailable" {
        return None;
    }
    let mut m = total.clone();
    let o = m.as_object_mut()?;
    if field(total, "tokens_used").is_none() {
        let sum = field(total, "input_tokens").unwrap_or(0.0) + field(total, "output_tokens").unwrap_or(0.0);
        o.insert("tokens_used".into(), sum.into());
    }
    o.insert("accounting_scope".into(), "conversation".into());
    o.entry("estimated").or_insert(true.into());
    o.entry("cost_source").or_insert("estimated".into());
    o.entry("list_price_complete").or_insert(false.into());
    Some(m)
}

/// `showProcessMeters`.
pub fn worth_showing(d: &Value) -> bool {
    str_of(d, "read_status") == "unavailable"
        || field(d, "tokens_used").unwrap_or(0.0) > 0.0
        || field(d, "est_cost_usd").unwrap_or(0.0) > 0.0
        || list_value_total(d) > 0.0
}

/// One `flex justify-between mb-1` value line, with the React `title` as its tooltip.
fn value_line(label: String, value: String, faint: bool, title: Option<&str>) -> El {
    let c = colors();
    let (lc, vc) = if faint { (c.faint, c.faint) } else { (c.muted, good()) };
    let out = spread(line(label, sans(11.0, 400.0), lc), line(value, tnum(sans(11.0, 400.0)), vc), 0.0).mb(rem(0.25));
    match title {
        Some(t) => out.help(t.to_owned()),
        None => out,
    }
}

/// The `title` of the prompt-cache line (`CostBreakdown.tsx`).
fn prompt_cache_title(swarm_partial: bool, swarm_unpriced: f64) -> String {
    if !swarm_partial {
        "Gross avoided full-price input value from prompt-cache hits (catalog/list rate). Continues growing with cached tokens; not a cash refund and not capped to provider spend.".into()
    } else if swarm_unpriced > 0.0 {
        format!("Partial avoided full-price input value; {} swarm cache tokens could not be priced. Not a cash refund.", tokens(swarm_unpriced))
    } else {
        "Partial avoided full-price input value; not every swarm cache hit has a trustworthy list rate. Not a cash refund.".into()
    }
}

/// The `title` of the model selection line (`CostBreakdown.tsx`).
fn model_selection_title(delegation: f64, routing_estimated: bool) -> &'static str {
    if delegation > 0.0 {
        "Full list-price value of choosing cheaper worker models vs a frontier-equivalent baseline on the same actual tokens (ignores prompt-cache discounts). Not a cash refund."
    } else if routing_estimated {
        "Running estimate vs frontier-equivalent list price (preflight). Not a cash refund or billed spend."
    } else {
        "List-price value vs a frontier-equivalent baseline on the same actual tokens. Not a cash refund."
    }
}

const ROUTING_TITLE: &str = "Narrow router-decision delta (balanced/cheap policies only; includes prompt-cache discount in counterfactual). Shown separately from model-selection value. Not billed spend.";
const UNKNOWN_ROUTING_TITLE: &str = "Routing savings basis is unknown \u{2014} refused as billed or measured value.";

pub fn view(d: &Value) -> El {
    let c = colors();
    let conversation = str_of(d, "accounting_scope") == "conversation";
    if str_of(d, "read_status") == "unavailable" {
        let est = field(d, "est_cost_usd").unwrap_or(0.0);
        let words = format!(
            "{} is partial / unavailable.{}",
            if conversation { "Session usage" } else { "App-run usage" },
            if est > 0.0 { format!(" Known spend subtotal: {}.", cost(est)) } else { " Spend total unavailable.".into() }
        );
        return col().w_full().px(rem(0.75)).py(rem(0.75)).child(para(words, sans(11.0, 400.0), c.muted));
    }
    let est = field(d, "est_cost_usd").unwrap_or(0.0);
    let prefix = if spend_estimated(d) { "~" } else { "" };
    let (model_saved, delegation, routing) = model_selection(d);
    let routing_basis = str_of(d, "routing_savings_basis");
    let delegation_measured = str_of(d, "delegation_savings_basis") == "actual_usage";
    let show_routing = routing > 0.0 && (delegation_measured || delegation > 0.0) && (routing - delegation).abs() > 0.0001;
    let swarm = positive(field(d, "cache_saved_usd_swarm"));
    let swarm_unpriced = positive(field(d, "swarm_cache_unpriced_tokens"));
    let swarm_partial = swarm > 0.0 && (str_of(d, "swarm_cache_savings_basis") == "unknown" || swarm_unpriced > 0.0);
    let prompt_cache = pilot_cache(d) + swarm;
    let compact = positive(field(d, "tool_output_savings_usd"));
    let compact_tokens = positive(field(d, "tool_output_tokens_saved"));
    let without = field(d, "nominal_cost_usd").unwrap_or(est) + list_value_total(d);
    let included = str_of(d, "cost_source") == "plan_estimated" && est == 0.0;
    let plan_value = included || d.get("plan_billing").and_then(Value::as_bool) == Some(true);
    let saved = (without - est).max(0.0);
    let percent = (without > 0.0).then(|| format!("{:.1}%", (saved / without * 100.0).clamp(0.0, 100.0)));
    let show_why = prompt_cache > 0.0 || model_saved > 0.0 || show_routing || compact > 0.0;
    let unknown_routing = routing_basis == "unknown" && positive(field(d, "routing_saved_usd")) > 0.0;
    let intro = if conversation {
        "This session, all time. Tokens and cache hits are recorded session usage; job spend includes owned worker receipts. List-price value includes attributable job evidence only."
    } else {
        "Spend and list-price value since you opened Marionette."
    };
    let mut out = col().key("meters").w_full().px(rem(0.75)).py(rem(0.75)).child(para(intro, snug(10.0), c.muted).mb(rem(0.5)));
    if conversation {
        out = out.child(
            spread(
                line(format!("{} tok", tokens(field(d, "tokens_used").unwrap_or(0.0))), tnum(sans(11.0, 400.0)), c.muted),
                line(format!("{} prompt cache", cache_percent(d).unwrap_or_else(|| "\u{2014}".into())), tnum(sans(11.0, 400.0)), c.muted),
                0.0,
            )
            .mb(rem(0.5)),
        );
    }
    let partial = if d.get("list_price_complete").and_then(Value::as_bool) == Some(false) { " (partial)" } else { "" };
    let grid = stat_grid(
        vec![
            stat(if included { "Included in plan" } else { "Spend" }, &if included { "$0 marginal spend".into() } else { format!("{prefix}{}", cost(est)) }, c.txt),
            stat(&format!("At list price{partial}"), &format!("~{}", cost(without)), c.txt),
            stat(if plan_value { "Estimated savings" } else { value_heading(weakest_basis(d)) }, &format!("~{}", cost(saved)), good()),
            stat("Less than list price", &percent.unwrap_or_else(|| "\u{2014}".into()), good()),
        ],
        rem(0.75),
        rem(0.625),
    );
    out = out.child(stat_box(rem(0.625), rem(0.625)).key("meters-stats").mb(rem(0.75)).child(grid));
    if show_why {
        let mut why = crate::style::top_rule(col().key("why").w_full(), edge(0.5), rem(0.5))
            .child(line("Why list-price is lower", sans(10.0, 400.0), c.faint).mb(rem(0.25)))
            .child(para("Each line is shown once, so the total stays honest.", snug(10.0), c.muted).mb(rem(0.375)));
        if prompt_cache > 0.0 {
            let label = format!("Prompt-cache value{}", if swarm_partial { " (partial)" } else { "" });
            why = why.child(value_line(label, format!("~{}", cost(prompt_cache)), false, Some(&prompt_cache_title(swarm_partial, swarm_unpriced))));
        }
        if model_saved > 0.0 {
            let est_tag = if routing_basis == "estimated" && delegation <= 0.0 { " (est.)" } else { "" };
            why = why.child(value_line(format!("Model selection value{est_tag}"), format!("~{}", cost(model_saved)), false, Some(model_selection_title(delegation, routing_basis == "estimated"))));
        }
        if show_routing {
            let est_tag = if routing_basis == "estimated" { " (est.)" } else { "" };
            why = why.child(value_line(format!("Routing decision value{est_tag}"), format!("~{}", cost(routing)), true, Some(ROUTING_TITLE)));
        }
        if compact > 0.0 {
            let toks = if compact_tokens > 0.0 { format!("{} tok \u{b7} ", tokens(compact_tokens)) } else { String::new() };
            why = why.child(value_line("Compact tool outputs".into(), format!("{toks}~{}", cost(compact)), false, None));
        }
        out = out.child(why);
    }
    if unknown_routing {
        out = out.child(value_line("Routing decision value".into(), "unknown basis".into(), true, Some(UNKNOWN_ROUTING_TITLE)));
    }
    out
}
