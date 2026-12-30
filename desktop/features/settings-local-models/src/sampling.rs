//! The sampling editor of a saved server (React `ExternalSamplingEditor.tsx`, with
//! `lib/localSampling.ts`).

use super::select::{Look, select};
use super::{Input, Number, draft_key, line, run, set_error};
use marionette_ui::settings::font;
use marionette_ui::tokens::{colors, rem};
use marionette_ui::ShellHost;
use rune::{El, Tx, col, row, text};
use serde_json::{Map, Value, json};

/// One field of `SAMPLING_FIELDS`.
struct Field {
    key: &'static str,
    label: &'static str,
    min: f64,
    max: f64,
    min_inclusive: bool,
    integer: bool,
    /// The `step` of the number input.
    step: &'static str,
}

/// `SAMPLING_FIELDS` (mirrors `harness/local_models.py` `SAMPLING_BOUNDS`).
const FIELDS: [Field; 4] = [
    Field { key: "temperature", label: "Temperature", min: 0.0, max: 2.0, min_inclusive: true, integer: false, step: "0.05" },
    Field { key: "top_p", label: "Top P", min: 0.0, max: 1.0, min_inclusive: false, integer: false, step: "0.01" },
    Field { key: "frequency_penalty", label: "Frequency penalty", min: -2.0, max: 2.0, min_inclusive: true, integer: false, step: "0.05" },
    Field { key: "reasoning_budget_tokens", label: "Reasoning budget", min: -1.0, max: 262144.0, min_inclusive: true, integer: true, step: "1" },
];

const HELP: &str = "Reasoning budget: blank uses the server default; -1 follows server semantics and may inherit its default; 0 requests an immediate end to thinking when supported; positive values request a reasoning token budget. Requires endpoint support (for example, llama.cpp/Bonsai); it does not limit visible answer tokens and is not a universal provider setting.";

/// JS `String(n)`.
fn js(n: f64) -> String {
    format!("{n}")
}

/// `parseSamplingDraft`: blank fields are left out, so the server default applies.
fn parse_draft(draft: &[String]) -> Result<Map<String, Value>, String> {
    let mut out = Map::new();
    for (f, raw) in FIELDS.iter().zip(draft) {
        let t = raw.trim();
        if t.is_empty() {
            continue;
        }
        let v = t.parse::<f64>().unwrap_or(f64::NAN);
        let below = if f.min_inclusive { v < f.min } else { v <= f.min };
        if !v.is_finite() || (f.integer && v.fract() != 0.0) || below || v > f.max {
            if f.integer {
                return Err(format!("{} must be an integer from {} to {}", f.label, js(f.min), js(f.max)));
            }
            let lower = if f.min_inclusive { format!("{} to", js(f.min)) } else { format!("above {} up to", js(f.min)) };
            return Err(format!("{} must be {lower} {}", f.label, js(f.max)));
        }
        out.insert(f.key.into(), if f.integer { json!(v as i64) } else { json!(v) });
    }
    Ok(out)
}

fn field_key<S: ShellHost>(s: &S, id: &str, model: &str, f: &str) -> String {
    draft_key(s, &format!("local_models.sampling.{id}.{model}.{f}"))
}

/// The editor, or nothing when the server has no model.
pub(crate) fn editor<S: ShellHost>(s: &S, e: &Value, id: &str, name: &str, off: bool) -> Option<El> {
    let c = colors();
    let mut models: Vec<String> = e.get("models").and_then(Value::as_array).map(|a| a.iter().filter_map(Value::as_str).map(str::to_owned).collect()).unwrap_or_default();
    let model_key = draft_key(s, &format!("local_models.sampling_model.{id}"));
    let first = e.get("selected_model").and_then(Value::as_str).filter(|m| !m.is_empty()).map(str::to_owned).or_else(|| models.first().cloned()).unwrap_or_default();
    if first.is_empty() {
        return None;
    }
    // A model id that the user typed at Save can be absent from the list of the server.
    if !models.contains(&first) {
        models.insert(0, first.clone());
    }
    let model = s.shell().local(&model_key).and_then(Value::as_str).filter(|m| models.iter().any(|x| x == m)).map(str::to_owned).unwrap_or(first);
    let saved = e.get("sampling").and_then(|v| v.get(&model));
    let defaults: Vec<String> = FIELDS.iter().map(|f| saved.and_then(|v| v.get(f.key)).and_then(Value::as_f64).map(js).unwrap_or_default()).collect();

    let head = row()
        .flex_wrap()
        .items_center()
        .gap(rem(0.5))
        .child(line(&format!("local-external-sampling-{id}-title"), "Sampling", 11.0, c.muted));
    let head = if models.len() > 1 {
        let opts = models.iter().map(|m| (m.clone(), m.clone())).collect();
        head.child(select(s, &format!("local-external-sampling-{id}-model"), &format!("Sampling model for {name}"), opts, &model, Look::Sampling, model_key))
    } else {
        head.child(text(model.clone()).font(font(11.0, 400.0)).color(c.txt).single_line())
    };

    let mut fields = row().flex_wrap().items_center().gap(rem(0.5));
    for (f, default) in FIELDS.iter().zip(&defaults) {
        let mut input = Input::field(&field_key(s, id, &model, f.key), &format!("{} for {name} {model}", f.label));
        input.default = default.clone();
        input.placeholder = Some("default".into());
        // `type="number" min={field.min} max={field.max} step={field.step}`.
        input.number = Some(Number { min: Some(f.min), max: Some(f.max), step: f.step });
        input.fill = c.panel2;
        input.border = c.edge.alpha(0.5);
        input.radius = marionette_ui::settings::radius_md();
        fields = fields.child(
            row()
                .items_center()
                .gap(rem(0.25))
                .child(text(f.label).font(font(11.0, 400.0)).color(c.muted).single_line())
                .child(rune::el().w(rem(5.0)).child(input.build(s))),
        );
    }
    let draft_of = {
        let (id, model, defaults) = (id.to_owned(), model.clone(), defaults.clone());
        move |s: &S| -> Vec<String> { FIELDS.iter().zip(&defaults).map(|(f, d)| s.field(&field_key(s, &id, &model, f.key)).map_or_else(|| d.clone(), |e| e.text.clone())).collect() }
    };
    let (sid, smodel) = (id.to_owned(), model.clone());
    let save = plain_button::<S>(&format!("local-external-sampling-{id}-save"), "Save sampling", off, move |s: &mut S| {
        let draft = draft_of(s);
        match parse_draft(&draft) {
            Ok(map) => run(s, json!({"type": "set_sampling", "endpoint_id": sid, "model": smodel, "sampling": map})),
            Err(msg) => set_error(s, &msg),
        }
    });
    let (cid, cmodel) = (id.to_owned(), model.clone());
    let clear = plain_button::<S>(&format!("local-external-sampling-{id}-clear"), "Use server defaults", off, move |s: &mut S| {
        for f in &FIELDS {
            let key = field_key(s, &cid, &cmodel, f.key);
            *s.field_mut(&key) = rune::TextEdit::new("");
        }
        run(s, json!({"type": "set_sampling", "endpoint_id": cid, "model": cmodel, "sampling": {}}));
    });
    fields = fields.child(save).child(clear);
    Some(
        col()
            .key(format!("local-external-sampling-{id}"))
            .w_full()
            .child(head)
            .child(fields.mt(rem(0.25)))
            .child(line(&format!("local-external-sampling-{id}-help"), HELP, 11.0, c.muted).mt(rem(0.25))),
    )
}

/// `BUTTON_CLASS`: `px-2 py-1 rounded-md border border-edge/40 text-ui-11 text-txt
/// hover:bg-panel2`, a 2 px accent ring on keyboard focus. React does not disable the look.
fn plain_button<S: ShellHost>(key: &str, label: &str, disabled: bool, f: impl Fn(&mut S) + 'static) -> El {
    let c = colors();
    let b = row()
        .key(key.to_owned())
        .role("button")
        .label(label.to_owned())
        .focusable(!disabled)
        .disabled(disabled)
        .items_center()
        .px(rem(0.5))
        .py(rem(0.25))
        .radius(marionette_ui::settings::radius_md())
        .border(1.0, c.edge.alpha(0.4))
        .border_layout()
        .focus_ring(2.0, 0.0, c.accent)
        .child(text(label.to_owned()).font(font(11.0, 400.0)).color(c.txt).single_line());
    if disabled {
        return b;
    }
    b.cursor(rune::Cursor::Pointer).hover(c.panel2).hover_motion(marionette_ui::settings::fade(), marionette_ui::settings::fade()).on_press(move |s: &mut S, _tx: &mut Tx| f(s))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn draft_rules_match_react() {
        let d = |a: &str, b: &str, c: &str, r: &str| vec![a.to_owned(), b.to_owned(), c.to_owned(), r.to_owned()];
        assert_eq!(parse_draft(&d("0.6", "", " ", "")).unwrap(), json!({"temperature": 0.6}).as_object().unwrap().clone());
        assert_eq!(parse_draft(&d("3", "", "", "")).unwrap_err(), "Temperature must be 0 to 2");
        assert_eq!(parse_draft(&d("", "0", "", "")).unwrap_err(), "Top P must be above 0 up to 1");
        assert_eq!(parse_draft(&d("", "", "", "1.5")).unwrap_err(), "Reasoning budget must be an integer from -1 to 262144");
        assert_eq!(parse_draft(&d("", "", "", "-1")).unwrap()["reasoning_budget_tokens"], json!(-1));
    }
}
