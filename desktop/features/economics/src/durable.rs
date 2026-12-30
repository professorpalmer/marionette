//! The job receipts of the selected scope and period (React `components/EconomicsDurable.tsx`).

use crate::fmt::{field, num, str_of, unknown_money};
use crate::style::{edge, good, line, mono10, pair, para, sans, snug, spread, stat, stat_box, stat_grid, top_rule};
use marionette_ui::board::BoardOp;
use marionette_ui::shell::OPEN_JOB;
use marionette_ui::tokens::{colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::{El, Span, Tx, col, el, rich, row};
use serde_json::{Value, json};

/// The local key of the job link under the pointer.
const HOVER_JOB: &str = "economics.hover_job";

fn has_receipt(cf: &Value) -> bool {
    field(cf, "actual_cost_usd").is_some() && field(cf, "naive_cost_usd").is_some() && field(cf, "avoided_usd").is_some()
}

/// `durableReceiptHeroAvailable`.
fn receipt_hero_available(data: &Value) -> bool {
    str_of(data, "counterfactual_source") != "routing_report" && data.get("counterfactual").is_some_and(has_receipt)
}

/// `jobHeadlineTotal`.
fn headline_total(job: &Value) -> Option<f64> {
    let m = field(job, "measured_cost_usd");
    let e = field(job, "estimated_cost_usd");
    if m.is_some() || e.is_some() {
        return Some(m.unwrap_or(0.0) + e.unwrap_or(0.0));
    }
    field(job, "actual_marginal_usd")
}

/// The words of the financial issue, or empty.
fn financial_issue(data: &Value, has: bool) -> &'static str {
    match str_of(data, "counterfactual_status") {
        "mixed_reference" => "Savings unavailable because these jobs use different comparison models.",
        "receipt_mismatch" => "Savings unavailable because the job reports do not agree.",
        "incomplete" if has => "Complete reports were used; incomplete reports were excluded.",
        "incomplete" => "Savings unavailable because one or more job reports are incomplete.",
        _ => "",
    }
}

/// "Compared with <mono>{id}</mono>. {tail}".
fn compared(id: &str, tail: &str) -> El {
    let head = "Compared with ";
    let words = format!("{head}{id}. {tail}");
    let span = Span::new(head.len(), head.len() + id.len()).mono().weight(400.0).color(colors().txt);
    rich(words, vec![span]).font(snug(10.0)).color(colors().faint).wrap().w_full()
}

/// The receipt hero of a scope with terminal job receipts.
fn receipt_hero(data: &Value, reference: &str) -> El {
    let c = colors();
    let cf = &data["counterfactual"];
    let spend = field(cf, "actual_cost_usd");
    let naive = field(cf, "naive_cost_usd");
    let saved = field(cf, "avoided_usd");
    let basis = str_of(cf, "spend_basis");
    let heading = match basis {
        "plan" => "Included in your plan",
        "mixed" => "Usage cost",
        "estimated" => "Estimated cost",
        "measured_usage_x_registry_price" => "Measured usage cost",
        _ => "Cost unavailable",
    };
    let approx = if basis == "estimated" || basis == "mixed" { "~" } else { "" };
    let percent = match (saved, naive) {
        (Some(s), Some(n)) if n > 0.0 => format!("{:.1}%", (s / n * 100.0).clamp(0.0, 100.0)),
        _ => "\u{2014}".into(),
    };
    let grid = stat_grid(
        vec![
            stat(heading, &format!("{approx}{}", unknown_money(spend)), c.txt),
            stat("Estimated frontier cost", &format!("~{}", unknown_money(naive)), c.txt),
            stat("Estimated savings", &format!("~{}", unknown_money(saved)), good()),
            stat("Less than frontier", &percent, good()),
        ],
        rem(1.0),
        rem(0.625),
    );
    let mut b = stat_box(rem(0.75), rem(0.625))
        .key("receipt-hero")
        .child(para("Job receipts for the selected scope and period. Not this-open process spend.", snug(10.0), c.muted).mb(rem(0.5)))
        .child(grid);
    if basis == "mixed" {
        b = b.child(
            top_rule(row().key("receipt-mixed").w_full().mt(rem(0.625)).gap(rem(1.0)), edge(0.4), rem(0.5))
                .child(pair("Measured usage", &unknown_money(field(cf, "measured_cost_usd")), sans(10.0, 400.0), c.muted))
                .child(pair("Estimated usage", &format!("~{}", unknown_money(field(cf, "estimated_cost_usd"))), sans(10.0, 400.0), c.muted)),
        );
    }
    let jobs = field(cf, "jobs");
    let tasks = field(cf, "tasks");
    let mut foot = top_rule(col().key("receipt-foot").w_full().mt(rem(0.75)), edge(0.5), rem(0.5));
    if jobs.is_some() || tasks.is_some() {
        let left = jobs.map(|n| format!("{} jobs considered", n as i64)).unwrap_or_default();
        let right = tasks.map(|n| format!("{} priced tasks", n as i64)).unwrap_or_default();
        foot = foot.child(spread(line(left, sans(10.0, 400.0), c.faint), line(right, sans(10.0, 400.0), c.faint), rem(0.75)));
    }
    if !reference.is_empty() {
        foot = foot.child(compared(reference, "Savings are estimates, not cash back.").mt(rem(0.375)));
    }
    b = b.child(foot);
    let note = match basis {
        "measured_usage_x_registry_price" => "Based on measured usage and current model prices.",
        "mixed" => "Includes measured and estimated usage.",
        _ => "",
    };
    if !note.is_empty() {
        b = b.child(para(note, sans(10.0, 400.0), c.faint).mt(rem(0.5)));
    }
    let issue = financial_issue(data, true);
    if !issue.is_empty() {
        b = b.child(para(issue, snug(10.0), c.warn).mt(rem(0.5)));
    }
    b
}

/// The forecast hero of a scope with only a routing report.
fn forecast_hero(data: &Value, reference: &str) -> El {
    let c = colors();
    let cf = &data["counterfactual"];
    let cell = |label: &str, v: Option<f64>| {
        col()
            .w(0.0)
            .grow(1.0)
            .min_w(0.0)
            .child(para(label, sans(10.0, 400.0), c.muted))
            .child(line(format!("~{}", unknown_money(v)), crate::style::tnum(sans(11.0, 500.0)), c.txt).mt(rem(0.125)))
    };
    let mut b = stat_box(rem(0.75), rem(0.625))
        .key("forecast-hero")
        .child(line("Cost unavailable", sans(10.0, 400.0), c.muted))
        .child(para("No terminal job receipts for this scope.", snug(10.0), c.faint).mt(rem(0.25)))
        .child(
            top_rule(row().w_full().mt(rem(0.625)).gap(rem(0.75)), edge(0.4), rem(0.625))
                .child(cell("Route forecast", field(cf, "actual_cost_usd")))
                .child(cell("Estimated frontier forecast", field(cf, "naive_cost_usd")))
                .child(cell("Estimated difference", field(cf, "avoided_usd"))),
        );
    if !reference.is_empty() {
        b = b.child(compared(reference, "Forecasts are predictions, not spend.").mt(rem(0.5)));
    }
    b
}

/// The model ids of a job row.
fn model_ids(job: &Value) -> Vec<String> {
    job.get("models")
        .and_then(Value::as_array)
        .map(|ms| {
            ms.iter()
                .filter_map(|m| m.get("model_id").and_then(Value::as_str))
                .filter(|id| !id.trim().is_empty())
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_default()
}

/// The job id: `font-mono text-accent/80`, `hover:text-accent hover:underline`.
fn job_link<S: ShellHost>(s: &S, id: &str) -> El {
    let hovered = s.shell().local(HOVER_JOB).and_then(Value::as_str) == Some(id);
    let accent = colors().accent;
    let color = if hovered { accent } else { accent.alpha(0.8) };

    let (enter, press) = (id.to_owned(), id.to_owned());
    el().key(format!("job-{id}"))
        .role("button")
        .focusable(true)
        .focus_ring(2.0, -2.0, accent)
        .min_w(0.0)
        .shrink()
        .cursor(rune::Cursor::Pointer)
        .on_hover_change(move |s: &mut S, on: bool, _tx: &mut Tx| {
            let now = s.shell().local(HOVER_JOB).and_then(Value::as_str) == Some(enter.as_str());
            if on {
                s.act(Action::Local(HOVER_JOB.into(), json!(enter)));
            } else if now {
                s.act(Action::Local(HOVER_JOB.into(), Value::Null));
            }
        })
        .on_press(move |s: &mut S| {
            s.act(Action::Local(OPEN_JOB.into(), json!(press)));
            s.act(Action::Board(BoardOp::Open("swarm".into())));
        })
        .child(if hovered {
            rich(id.to_owned(), vec![Span::new(0, id.len()).underline(accent)]).font(mono10()).color(color).single_line().truncate().min_w(0.0)
        } else {
            line(id, mono10(), color).truncate().min_w(0.0)
        })
}

/// One job receipt row.
fn job_row<S: ShellHost>(s: &S, job: &Value, i: usize, aligned: bool, reference: &str) -> El {
    let c = colors();
    let owned = job.get("accounting_owned").and_then(Value::as_bool).unwrap_or(false);
    let models = model_ids(job);
    let basis = str_of(job, "cost_basis");
    let measured_v = field(job, "measured_cost_usd");
    let estimated_v = field(job, "estimated_cost_usd");
    let marginal = field(job, "actual_marginal_usd");
    let measured = match measured_v {
        Some(m) if m > 0.0 || basis == "measured" => Some(m),
        _ => match (estimated_v, marginal) {
            (None, Some(a)) if a > 0.0 => Some(a),
            _ => None,
        },
    };
    let estimated = estimated_v.filter(|e| *e > 0.0);
    let status = str_of(job, "status");
    let no_billable = owned && status == "failed" && models.is_empty() && headline_total(job) == Some(0.0);
    let plan = owned && basis == "plan";
    let cf = &job["counterfactual"];
    let saving = (aligned
        && cf.get("reference_priced").and_then(Value::as_bool) == Some(true)
        && str_of(cf, "reference_model_id") == reference)
        .then(|| field(cf, "avoided_usd"))
        .flatten()
        .filter(|v| *v > 0.0);
    let id = str_of(job, "job_id");
    let head = row()
        .w_full()
        .gap(rem(0.5))
        .items_center()
        .child(if id.is_empty() { line("Job", mono10(), c.txt) } else { job_link(s, id) })
        .child(el().grow(1.0))
        .child(line(if status.is_empty() { "unknown" } else { status }, mono10(), c.faint));
    let mut r = col().key(format!("job-row-{i}")).w_full().py(rem(0.5));
    if i > 0 {
        r = top_rule(r, edge(0.4), rem(0.5));
    }
    r = r.child(head);
    if !models.is_empty() {
        // `title={modelIds.join(", ")}` of `EconomicsDurable.tsx`.
        r = r.child(line(models.join(", "), mono10(), c.faint).truncate().min_w(0.0).w_full().mt(rem(0.25)).help(models.join(", ")));
    }
    let t10 = sans(10.0, 400.0);
    let cost = if !owned {
        line("Visible only", t10, c.muted)
    } else if plan {
        line("Included in your plan", t10, c.muted)
    } else if no_billable {
        line("No billable worker ran", t10, c.muted)
    } else if measured.is_some() || estimated.is_some() {
        // `flex flex-wrap gap-x-3 gap-y-1`.
        let mut parts = row().flex_wrap().gaps(rem(0.25), rem(0.75)).min_w(0.0);
        if let Some(m) = measured {
            parts = parts.child(pair("Measured usage", &unknown_money(Some(m)), t10, c.muted));
        }
        if let Some(e) = estimated {
            parts = parts.child(pair("Estimated usage", &format!("~{}", unknown_money(Some(e))), t10, c.muted));
        }
        parts
    } else {
        line("Cost unavailable", t10, c.muted)
    };
    let right = match saving {
        Some(v) => line(format!("Estimated savings ~{}", unknown_money(Some(v))), crate::style::tnum(t10), good()),
        None => el(),
    };
    r.child(spread(cost, right, rem(0.75)).mt(rem(0.25)))
}

/// The durable report. `hero` is false for This session / All time, where the ledger leads.
pub fn view<S: ShellHost>(s: &S, data: &Value, hero: bool) -> El {
    let c = colors();
    let cf = &data["counterfactual"];
    let reference = {
        let a = str_of(cf, "reference_model_id");
        if a.is_empty() { str_of(&data["savings"]["counterfactual"], "reference_model_id") } else { a }
    };
    let jobs: &[Value] = data.get("recent_jobs").and_then(Value::as_array).map_or(&[], Vec::as_slice);
    let aligned = str_of(data, "counterfactual_source") == "job_financial_reports";
    let routing = str_of(data, "counterfactual_source") == "routing_report";
    let has = has_receipt(cf);
    let unavailable = data.get("available").and_then(Value::as_bool) == Some(false);
    let issue = financial_issue(data, has);
    let mut out = col().key("durable").w_full().pb(rem(1.0));
    if unavailable {
        let words = data.get("error").and_then(Value::as_str).filter(|e| !e.is_empty()).unwrap_or("Economics unavailable.");
        out = out.child(el().w_full().px(rem(0.75)).pb(rem(0.75)).child(para(words, snug(10.0), c.muted)));
    }
    if hero && receipt_hero_available(data) {
        out = out.child(el().w_full().px(rem(0.75)).pb(rem(0.75)).child(receipt_hero(data, reference)));
    } else if hero && routing && has {
        out = out.child(el().w_full().px(rem(0.75)).pb(rem(0.75)).child(forecast_hero(data, reference)));
    } else if !issue.is_empty() {
        out = out.child(el().w_full().px(rem(0.75)).pb(rem(0.75)).child(para(issue, snug(10.0), c.warn)));
    } else if str_of(data, "scope") == "conversation" && !unavailable && !receipt_hero_available(data) {
        let words = if jobs.is_empty() { "No owned jobs for this session." } else { "A full comparison is not available for this session yet." };
        out = out.child(el().w_full().px(rem(0.75)).pb(rem(0.75)).child(para(words, snug(10.0), c.muted)));
    }
    let total = num(data.get("recent_jobs_total"));
    let showing = match total {
        Some(t) if t > jobs.len() as f64 => line(format!("Showing {} of {} jobs in this scope", jobs.len(), t as i64), sans(10.0, 400.0).tracking(0.0), c.faint),
        _ => el(),
    };
    let header = spread(line("Job receipts", sans(10.0, 500.0), c.muted), showing, rem(0.75)).px(rem(0.75)).py(rem(0.5));
    let mut list = col().key("jobs").w_full().px(rem(0.75)).pb(rem(0.75));
    if jobs.is_empty() {
        list = list.child(line("No job receipts in this scope.", sans(10.0, 400.0), c.faint).py(rem(0.5)));
    }
    for (i, job) in jobs.iter().enumerate() {
        list = list.child(job_row(s, job, i, aligned, reference));
    }
    out.child(top_rule(col().key("receipts").w_full(), edge(0.6), 0.0).child(header).child(list))
}
