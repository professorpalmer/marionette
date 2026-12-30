//! The Models page of Settings (React `components/ModelsSettingsPage.tsx`, with the fact line of
//! `lib/pilotModelFacts.ts`).
//!
//! The app draws [`view`] in the content box of the Settings overlay while page [`PAGE`] shows.
//!
//! React reads the catalog once when the page mounts: with `?refresh=1` on the first mount of the
//! process (`didForceRefreshThisSession`), plain after that. This page does the same from its
//! mount hook, so [`WANTS`] is empty and a toggle starts no read. React keeps its own copy of the
//! catalog: a toggle changes the copy at once and reverts it when the post fails. This page
//! keeps the toggles in `shell.local[ENABLED]` and lays them over the catalog reply.

use marionette_ui::settings::{self, ButtonKind, Row, font};
use marionette_ui::tokens::{self, colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::{El, Icon, Tx, icon, row, text};
use serde_json::{Value, json};

/// The page id (`settingsNav.ts`).
pub const PAGE: &str = "models";

/// `api.modelCatalog()`.
const CATALOG: &str = "/api/models/catalog";
/// `api.modelCatalog({ refresh: true })`: the first mount and the Refresh button.
const CATALOG_REFRESH: &str = "/api/models/catalog?refresh=1";
/// `api.toggleModel(spec, enabled)`.
const TOGGLE: &str = "/api/models/toggle";

/// The `GET` paths that this page reads at each poll: none (see the module text).
pub const WANTS: &[&str] = &[];

/// React `didForceRefreshThisSession`: one flag for the process.
static FORCED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

/// The poll while the page shows (0: no timer). React reads the catalog once.
pub const POLL_MS: u64 = 0;

/// A provider with more models than this shows only its enabled models until "Show all".
const SHORT_LIST: usize = 12;

/// Rune draws `tokens::MONO` about 0.15 px wider for each character than Chrome draws
/// `ui-monospace` at 10 px (measured on `deepseek/deepseek-v4.1-flash`: 345 against 337 device
/// px; the same fix as `features/economics`).
const MONO_WIDTH_FIX: f32 = -0.15;

/// The search field (`query`).
const QUERY: &str = "models.query";
/// `shell.local`: the switch state that this page set, by spec (React's own catalog copy).
const ENABLED: &str = "models.enabled";
/// `shell.local`: the spec of the last toggle (React `busy`).
const LAST: &str = "models.last";
/// `shell.local`: the providers whose full list shows (`showAll`).
const SHOW_ALL: &str = "models.show_all";
/// `shell.local`: the catalog path of the last read (the mount or Refresh).
const CURRENT: &str = "models.current";
/// `shell.local`: the reply count of that path when the read started. A read runs until the count
/// moves. The app keeps the last reply of a path while a new read of it runs, so the reply alone
/// cannot tell that a Refresh runs.
const SEQ: &str = "models.seq";
/// The React catalog snapshot (`pmharness.models.catalogSnapshot`: `{catalog, savedAt}`), kept
/// in storage so the page shows the last catalog while the first read after a start runs.
const SNAPSHOT: &str = "storage:pmharness.models.catalogSnapshot";

/// Lucide `Search`.
static SEARCH: Icon = Icon {
    name: "lucide-search",
    view: 24.0,
    body: r#"<path d="m21 21-4.34-4.34" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><circle cx="11" cy="11" r="8" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// One catalog row (`ModelCatalogEntry`), with the facts of `parseModelFacts`.
#[derive(Clone, Debug, PartialEq)]
struct Entry {
    provider: String,
    display: String,
    model: String,
    name: String,
    spec: String,
    enabled: bool,
    facts: String,
}

impl Entry {
    fn parse(v: &Value) -> Option<Self> {
        let s = |k: &str| v.get(k).and_then(Value::as_str).unwrap_or("").to_owned();
        let spec = s("spec");
        let model = s("model");
        if spec.is_empty() {
            return None;
        }
        Some(Self {
            provider: s("provider"),
            display: s("provider_display"),
            name: Some(s("name")).filter(|n| !n.is_empty() && *n != model).unwrap_or_else(|| model.clone()),
            model,
            enabled: v.get("enabled").and_then(Value::as_bool).unwrap_or(false),
            facts: fact_parts(v, &spec).join(" · "),
            spec,
        })
    }
}

/// `finiteOrNull`: a number that is finite and not negative.
fn finite(v: Option<&Value>) -> Option<f64> {
    v.and_then(Value::as_f64).filter(|n| n.is_finite() && *n >= 0.0)
}

/// `tierForSpec`.
fn tier(spec: &str) -> Option<&'static str> {
    let (provider, model) = spec.split_once(':').unwrap_or(("", spec));
    if provider == "local" {
        return Some("Local");
    }
    if provider != "openrouter" {
        return None;
    }
    let variant = model.rsplit_once(':').map_or("", |(_, v)| v);
    Some(match variant {
        "free" => "Free tier",
        "nitro" => "Fast routing",
        "floor" => "Lowest-price routing",
        "batch" => "Batch",
        "thinking" => "Thinking",
        "online" => "Web search",
        "exacto" => "Exacto routing",
        "extended" => "Extended context",
        _ => return None,
    })
}

/// `modelFactParts(parseModelFacts(...))`: price, context, image input, tier. An unknown fact is
/// left out.
fn fact_parts(v: &Value, spec: &str) -> Vec<String> {
    let mut out = Vec::new();
    if v.get("billing").and_then(Value::as_str) == Some("plan") {
        out.push("Plan".to_owned());
    } else {
        let pricing = v.get("pricing").filter(|p| p.is_object());
        let pick = |direct: &str, nested: &str| match v.get(direct) {
            Some(d) if !d.is_null() => finite(Some(d)),
            _ => finite(pricing.and_then(|p| p.get(nested))),
        };
        if let (Some(i), Some(o)) = (pick("price_in", "prompt"), pick("price_out", "completion")) {
            out.push(format!("{} / {} per MTok", format_price(i), format_price(o)));
        }
    }
    if let Some(ctx) = finite(v.get("context_window")) {
        out.push(format!("{} context", format_context(ctx)));
    }
    match v.get("image_input").and_then(Value::as_bool) {
        Some(true) => out.push("Vision".to_owned()),
        Some(false) => out.push("Text only".to_owned()),
        None => {}
    }
    out.extend(tier(spec).map(str::to_owned));
    out
}

/// JS `Number(x).toString()` for the short values here: no trailing zeros.
fn js_number(x: f64) -> String {
    format!("{x}")
}

/// `Number(x.toFixed(n))` with `scale` = 10^n. The product can round up to a half that the exact
/// value does not reach, so `mul_add` compares the exact one.
fn to_fixed(x: f64, scale: f64) -> f64 {
    let n = (x * scale).round();
    if x.mul_add(scale, 0.5 - n) < 0.0 { (n - 1.0) / scale } else { n / scale }
}

/// `formatPrice`: "$0", "$0.038", "$0.30", "$12.5", "$150".
fn format_price(usd: f64) -> String {
    if usd == 0.0 {
        return "$0".into();
    }
    if usd < 0.095 {
        // `Number(usd.toPrecision(2))`. It rounds a half up and Rust to the even digit. 0.0625 is
        // the only such price: each other half has no exact float.
        let two = if usd == 0.0625 { 0.063 } else { format!("{usd:.1e}").parse().unwrap_or(usd) };
        return format!("${}", js_number(two));
    }
    if usd < 10.0 {
        return format!("${:.2}", (usd * 100.0 + 1e-7).round() / 100.0);
    }
    if usd < 100.0 {
        return format!("${}", js_number(to_fixed(usd, 10.0)));
    }
    format!("${}", usd.round())
}

/// `formatContextWindow`: "1M", "1.05M", "262k", "8k".
fn format_context(tokens: f64) -> String {
    if tokens >= 1_000_000.0 {
        return format!("{}M", js_number(to_fixed(tokens / 1_000_000.0, 100.0)));
    }
    if tokens >= 1000.0 {
        return format!("{}k", (tokens / 1000.0).round());
    }
    format!("{}", tokens.round())
}

/// `orderModelsEnabledFirst`: enabled first, then by name, then by model id.
fn order(items: &mut [Entry]) {
    items.sort_by(|a, b| {
        b.enabled
            .cmp(&a.enabled)
            .then_with(|| a.name.to_lowercase().cmp(&b.name.to_lowercase()))
            .then_with(|| a.name.cmp(&b.name))
            .then_with(|| a.model.cmp(&b.model))
    });
}

/// The groups of `useMemo`: the catalog filtered by the query, one group per provider in catalog
/// order, each ordered enabled first.
fn groups(catalog: &[Entry], q: &str) -> Vec<(String, String, Vec<Entry>)> {
    let mut out: Vec<(String, String, Vec<Entry>)> = Vec::new();
    for c in catalog {
        let hit = q.is_empty() || c.model.to_lowercase().contains(q) || c.name.to_lowercase().contains(q) || c.display.to_lowercase().contains(q);
        if !hit {
            continue;
        }
        match out.iter_mut().find(|g| g.0 == c.provider) {
            Some(g) => g.2.push(c.clone()),
            None => out.push((c.provider.clone(), c.display.clone(), vec![c.clone()])),
        }
    }
    for g in &mut out {
        order(&mut g.2);
    }
    out
}

/// The catalog path of the last read.
fn current<S: ShellHost>(s: &S) -> &'static str {
    if s.shell().local(CURRENT).and_then(Value::as_str) == Some(CATALOG) { CATALOG } else { CATALOG_REFRESH }
}

/// The catalog that shows: the reply of the last read, else the snapshot (React
/// `readCatalogSnapshot`) while that read runs or when it failed. The shell keeps the reply of an
/// earlier read of the path, which can be older than the snapshot.
fn catalog_reply<S: ShellHost>(s: &S) -> Option<&Value> {
    let sh = s.shell();
    let path = current(s);
    let answered = sh.local(SEQ).and_then(Value::as_u64).is_some_and(|at_start| sh.get_seq(path) > at_start);
    let reply = sh.get(path).filter(|_| answered && sh.get_error(path).is_none());
    reply.or_else(|| sh.local(SNAPSHOT).filter(|v| v["catalog"].is_array()))
}

/// React `readCatalogSnapshot().length > 0`: a catalog with at least one row shows.
fn has_snapshot<S: ShellHost>(s: &S) -> bool {
    catalog_reply(s).and_then(|v| v["catalog"].as_array()).is_some_and(|a| !a.is_empty())
}

/// The `shell.local` list of the config posts (`mn_settings::config::POSTS`).
const CONFIG_POSTS: &str = "settings.config_posts";

/// A copy of `mn_settings::config::push` (a page crate cannot depend on `mn-settings`). The
/// Settings overlay follows the post also after the page closes, and sends `config-changed`
/// when it works (React `toggle`: `harness-config-changed` after `api.toggleModel`). A toggle
/// waits while an earlier toggle is in flight, so each reply gets its own check. `undo` is the
/// `[key, field, value]` that the overlay puts back in `shell.local` when this post fails.
fn config_post<S: ShellHost>(s: &mut S, path: &str, body: Value, undo: Value) {
    let mut list = s.shell().local(CONFIG_POSTS).and_then(Value::as_array).cloned().unwrap_or_default();
    let waits = list.iter().any(|e| e["path"] == path);
    if !waits {
        s.act(Action::Post { path: path.into(), body: body.clone() });
    }
    list.push(json!({ "path": path, "body": if waits { body } else { Value::Null }, "sent": !waits, "need": { "ok": true }, "after": [], "undo": undo }));
    s.act(Action::Local(CONFIG_POSTS.into(), Value::Array(list)));
}

/// Saves the catalog that shows, with the switches of this page, as React
/// `writeCatalogSnapshot` does after each read and toggle. Returns true when it saved.
pub fn sync<S: ShellHost>(s: &mut S) -> bool {
    // After `clearCatalogSnapshot()` the last reply is old: the next open reads a new one.
    if s.shell().local(CATALOG_RESET).and_then(Value::as_bool) == Some(true) {
        return false;
    }
    let Some(reply) = catalog_reply(s).and_then(|v| v["catalog"].as_array()) else { return false };
    let enabled: std::collections::HashMap<String, bool> = catalog(s).into_iter().map(|e| (e.spec, e.enabled)).collect();
    let rows: Vec<Value> = reply
        .iter()
        .map(|row| {
            let mut row = row.clone();
            if let Some(on) = row["spec"].as_str().and_then(|k| enabled.get(k)) {
                row["enabled"] = json!(on);
            }
            row
        })
        .collect();
    if s.shell().local(SNAPSHOT).and_then(|v| v["catalog"].as_array()) == Some(&rows) {
        return false;
    }
    let saved_at = (s.shell().now * 1000.0).round();
    s.act(Action::Local(SNAPSHOT.into(), json!({"catalog": rows, "savedAt": saved_at})));
    true
}

/// React `loading` and `refreshing`.
#[derive(Debug, PartialEq)]
struct Status {
    /// No catalog shows and a read runs: "Loading model catalog...", Refresh off.
    loading: bool,
    /// A refresh read runs while a catalog shows: "Refreshing...", Refresh off.
    refreshing: bool,
}

/// The status now. React keeps the last snapshot when a read fails, so an error ends both.
fn status<S: ShellHost>(s: &S) -> Status {
    let sh = s.shell();
    let path = current(s);
    let pending = match sh.local(SEQ).and_then(Value::as_u64) {
        Some(at_start) => sh.get_seq(path) <= at_start,
        None => sh.get(path).is_none() && sh.get_error(path).is_none(),
    };
    let shows = has_snapshot(s);
    Status { loading: pending && !shows, refreshing: pending && path == CATALOG_REFRESH && shows }
}

/// Reads `path` (React `load`).
fn read<S: ShellHost>(s: &mut S, path: &'static str) {
    let at_start = s.shell().get_seq(path);
    s.act(Action::Local(CURRENT.into(), json!(path)));
    s.act(Action::Local(SEQ.into(), json!(at_start)));
    s.act(Action::Refresh(path.into()));
}

/// `shell.local`: the Accounts page sets it after `clearCatalogSnapshot()` (a Cursor status
/// check), which sets `didForceRefreshThisSession` back to false. The same text is in
/// `features/settings-providers`.
const CATALOG_RESET: &str = "models.catalog_reset";

/// The mount: an empty search, short lists, and `load({ refresh: !didForceRefreshThisSession })`.
fn mount<S: ShellHost>(s: &mut S) {
    *s.field_mut(QUERY) = rune::TextEdit::new("");
    s.act(Action::Local(SHOW_ALL.into(), Value::Null));
    let reset = s.shell().local(CATALOG_RESET).and_then(Value::as_bool).unwrap_or(false);
    if reset {
        s.act(Action::Local(CATALOG_RESET.into(), Value::Null));
    }
    // Each mount sets the process flag, so a reset gives one refresh, not two.
    let swapped = !FORCED.swap(true, std::sync::atomic::Ordering::Relaxed);
    let first = reset || swapped;
    read(s, if first { CATALOG_REFRESH } else { CATALOG });
}

/// The catalog with the toggles of this page over it.
fn catalog<S: ShellHost>(s: &S) -> Vec<Entry> {
    let sh = s.shell();
    let overrides = sh.local(ENABLED);
    let rows = catalog_reply(s).and_then(|v| v.get("catalog")).and_then(Value::as_array);
    rows.into_iter()
        .flatten()
        .filter_map(Entry::parse)
        .map(|mut e| {
            if let Some(on) = overrides.and_then(|o| o.get(&e.spec)).and_then(Value::as_bool) {
                e.enabled = on;
            }
            e
        })
        .collect()
}

/// `toggle(entry)`: the switch changes at once, then the post. A failed post puts back its own
/// switch (`put(!next)`).
fn toggle<S: ShellHost>(s: &mut S, spec: &str, next: bool) {
    let busy = s.shell().is_posting(TOGGLE) && s.shell().local(LAST).and_then(Value::as_str) == Some(spec);
    if busy {
        return;
    }
    let mut map = s.shell().local(ENABLED).cloned().filter(Value::is_object).unwrap_or_else(|| json!({}));
    map[spec] = json!(next);
    s.act(Action::Local(ENABLED.into(), map));
    s.act(Action::Local(LAST.into(), json!(spec)));
    config_post(s, TOGGLE, json!({"spec": spec, "enabled": next}), json!([ENABLED, spec, !next]));
}

/// The page.
pub fn view<S: ShellHost>(s: &S) -> El {
    let sh = s.shell();
    let all = catalog(s);
    let Status { loading, refreshing } = status(s);
    let query = s.field(QUERY).map_or("", |e| e.text.as_str()).to_owned();
    let q = query.trim().to_lowercase();
    let enabled_count = all.iter().filter(|e| e.enabled).count();
    let description = if enabled_count > 0 {
        format!("Choose the models the pilot picker shows. {enabled_count} on.")
    } else {
        "Choose the models the pilot picker shows. None is on, so the picker shows every available model.".to_owned()
    };

    let mut children = vec![toolbar(s, loading || refreshing, refreshing)];
    let gs = groups(&all, &q);
    if loading && all.is_empty() {
        children.push(note("models-loading", "Loading model catalog..."));
    } else if gs.is_empty() {
        let words = if q.is_empty() {
            "No models are available. Connect a provider in Accounts first.".to_owned()
        } else {
            format!("No model matches \"{}\".", query.trim())
        };
        children.push(note("models-empty", &words));
    } else {
        let show_all = sh.local(SHOW_ALL);
        let busy_spec = sh.is_posting(TOGGLE).then(|| sh.local(LAST).and_then(Value::as_str)).flatten();
        for (provider, display, items) in gs {
            let on = items.iter().filter(|i| i.enabled).count();
            let opened = show_all.and_then(|m| m.get(&provider)).and_then(Value::as_bool).unwrap_or(false);
            let short = q.is_empty() && !opened && items.len() > SHORT_LIST;
            let visible: Vec<&Entry> = items.iter().filter(|i| !short || i.enabled).collect();
            let hidden = items.len() - visible.len();
            let mut rows: Vec<El> = visible.iter().map(|e| model_row::<S>(e,busy_spec == Some(e.spec.as_str()))).collect();
            if short {
                let p = provider.clone();
                let more = Row::new(&format!("models-more-{provider}"), &format!("{hidden} more model{}", if hidden == 1 { "" } else { "s" }))
                    .description(if on > 0 { "Only the models that are on show here." } else { "No model of this provider is on." })
                    .control(settings::button(&format!("models-show-all-{provider}"), "Show all", ButtonKind::Quiet, false, move |s: &mut S, _tx: &mut Tx| {
                        let mut map = s.shell().local(SHOW_ALL).cloned().filter(Value::is_object).unwrap_or_else(|| json!({}));
                        map[p.as_str()] = json!(true);
                        s.act(Action::Local(SHOW_ALL.into(), map));
                    }))
                    .build();
                rows.push(more);
            }
            let desc = format!("{} model{}{}", items.len(), if items.len() == 1 { "" } else { "s" }, if on > 0 { format!(", {on} on") } else { String::new() });
            children.push(settings::group(&format!("models-group-{provider}"), Some(&display), Some(&desc), rows));
        }
    }
    settings::page("settings-page-models", "Models", Some(&description), children).on_mount(|s: &mut S, _tx: &mut Tx| mount(s))
}

/// `<p className="text-ui-12 text-faint py-6 text-center">`.
fn note(key: &str, words: &str) -> El {
    row()
        .key(key.to_owned())
        .w_full()
        .justify_center()
        .py(rem(1.5))
        .child(text(words.to_owned()).key(format!("{key}-text")).font(font(12.0, 400.0)).color(colors().faint).wrap())
}

/// The search field and the Refresh button: `flex items-center gap-2`.
fn toolbar<S: ShellHost>(s: &S, busy_text: bool, disabled: bool) -> El {
    let c = colors();
    let edit = s.field(QUERY).cloned().unwrap_or_default();
    let input = rune::text_input(&edit, font(12.0, 400.0))
        .key("models-search")
        .label("Search models or providers")
        .single_line()
        .color(c.txt)
        .placeholder("Search models or providers", c.faint)
        .caret(c.txt, tokens::hex("#3e5c8b"))
        .on_edit(|s: &mut S| s.field_mut(QUERY))
        .no_focus_ring()
        .grow(1.0)
        .min_w(0.0);
    // `flex flex-1 items-center gap-2 px-2.5 py-1.5 rounded-md bg-panel2 border border-edge/50`.
    let field = row()
        .key("models-search-box")
        .grow(1.0)
        .min_w(0.0)
        .items_center()
        .gap(rem(0.5))
        .px(rem(0.625))
        .py(rem(0.375))
        .radius(settings::radius_md())
        .fill(c.panel2)
        .border(1.0, c.edge.alpha(0.5))
        .border_layout()
        .child(icon(&SEARCH, 13.0).key("models-search-icon").color(c.faint).shrink_by(0.0))
        .child(input);
    let label = if busy_text { "Refreshing..." } else { "Refresh" };
    let refresh = settings::button("models-refresh", label, ButtonKind::Quiet, disabled, |s: &mut S, _tx: &mut Tx| {
        read(s, CATALOG_REFRESH);
    });
    row().key("models-toolbar").w_full().items_center().gap(rem(0.5)).child(field).child(refresh)
}

/// One model row: the name (and the id in mono when they differ), the fact line, the switch.
fn model_row<S: ShellHost>(e: &Entry, busy: bool) -> El {
    let c = colors();
    // The spec, not the position: a toggle moves the row, and the focus follows the key.
    let key = format!("model-row-{}", e.spec);
    let mut label = row()
        .key(format!("{key}-name"))
        .items_baseline()
        .gap(rem(0.5))
        .min_w(0.0)
        .child(text(e.name.clone()).key(format!("{key}-title")).font(font(12.0, 400.0)).color(c.txt).truncate().shrink());
    if e.name != e.model {
        let mono = tokens::mono(10.0, 400.0).lh(15.0).tracking(settings::body_tracking() + MONO_WIDTH_FIX);
        label = label.child(text(e.model.clone()).key(format!("{key}-id")).font(mono).color(c.faint).truncate().shrink());
    }
    let mut r = Row::with_label(&key, label).control(model_switch::<S>(&key, &e.spec, &e.name, e.enabled, busy));
    if !e.facts.is_empty() {
        r = r.description(&e.facts);
    }
    r.build()
}

/// The switch of a model row (`settings::switch_flex`).
fn model_switch<S: ShellHost>(key: &str, spec: &str, name: &str, on: bool, busy: bool) -> El {
    let spec = spec.to_owned();
    settings::switch_flex::<S>(&format!("{key}-switch"), on, name, busy, move |s: &mut S, next: bool| toggle(s, &spec, next))
}

#[cfg(test)]
mod tests {
    use super::*;
    use marionette_ui::Shell;

    /// A host that applies `Local` and records each read.
    #[derive(Default)]
    struct Fake {
        shell: Shell,
        field: rune::TextEdit,
        reads: Vec<String>,
    }

    impl ShellHost for Fake {
        fn shell(&self) -> &Shell {
            &self.shell
        }
        fn act(&mut self, action: Action) {
            match action {
                Action::Local(k, v) => {
                    self.shell.local.insert(k, v);
                }
                Action::Refresh(p) => self.reads.push(p),
                // As the app: a post drops the last reply of its path.
                Action::ForgetPost(p) | Action::Post { path: p, .. } => {
                    self.shell.posts.remove(&p);
                }
                _ => {}
            }
        }
        fn field(&self, _: &str) -> Option<&rune::TextEdit> {
            None
        }
        fn field_mut(&mut self, _: &str) -> &mut rune::TextEdit {
            &mut self.field
        }
    }

    /// Each toggle goes to the config list of the overlay. A toggle while an earlier one is in
    /// flight waits there, so the reply of each toggle gets its own check.
    #[test]
    fn a_quick_second_toggle_waits_in_the_config_list() {
        let mut s = Fake::default();
        toggle(&mut s, "p:a", true);
        toggle(&mut s, "p:b", true);
        let list = s.shell.local(CONFIG_POSTS).and_then(Value::as_array).cloned().unwrap_or_default();
        assert_eq!(list.len(), 2);
        assert!(list.iter().all(|e| e["path"] == TOGGLE && e["need"]["ok"] == true));
        assert_eq!((list[0]["sent"].clone(), list[1]["sent"].clone()), (json!(true), json!(false)));
        assert_eq!(list[1]["body"], json!({"spec": "p:b", "enabled": true}));
        // Each entry puts back its own switch when it fails.
        assert_eq!(list[0]["undo"], json!([ENABLED, "p:a", false]));
        assert_eq!(list[1]["undo"], json!([ENABLED, "p:b", false]));
    }

    #[test]
    fn first_mount_refreshes_and_a_later_mount_shows_the_snapshot() {
        let mut s = Fake { field: rune::TextEdit::new("typed"), ..Fake::default() };
        s.shell.local.insert(SHOW_ALL.into(), json!({"p": true}));
        mount(&mut s);
        // The search and the open lists of the last mount go.
        assert_eq!(s.field.text, "");
        assert!(s.shell.local[SHOW_ALL].is_null());
        s.shell.store_get(CATALOG_REFRESH.into(), Ok(json!({"catalog": []})));
        assert!(sync(&mut s));
        mount(&mut s);
        assert_eq!(s.reads, vec![CATALOG_REFRESH.to_owned(), CATALOG.to_owned()]);
        // The plain read runs: the refreshed reply shows meanwhile, with no loading text.
        assert_eq!(current(&s), CATALOG);
        assert!(catalog_reply(&s).is_some());
        // A catalog reset (Cursor sign-out) forces one refresh, then plain reads again.
        // It is in this test because `FORCED` is one flag for the process.
        s.shell.local.insert(CATALOG_RESET.into(), json!(true));
        mount(&mut s);
        assert_eq!(s.reads.last().map(String::as_str), Some(CATALOG_REFRESH));
        assert!(s.shell.local[CATALOG_RESET].is_null());
        mount(&mut s);
        assert_eq!(s.reads.last().map(String::as_str), Some(CATALOG));
    }

    fn one_row() -> Value {
        json!({"catalog": [{"provider": "p", "model": "m", "spec": "p:m", "enabled": false}]})
    }

    #[test]
    fn loading_and_refreshing_follow_react() {
        let mut s = Fake::default();
        read(&mut s, CATALOG_REFRESH);
        // First read, no catalog yet: "Loading model catalog...".
        assert_eq!(status(&s), Status { loading: true, refreshing: false });
        s.shell.store_get(CATALOG_REFRESH.into(), Ok(one_row()));
        assert_eq!(status(&s), Status { loading: false, refreshing: false });
        // Refresh while a catalog shows: "Refreshing...", no loading text.
        sync(&mut s);
        read(&mut s, CATALOG_REFRESH);
        assert_eq!(status(&s), Status { loading: false, refreshing: true });
        // A failed read ends both.
        s.shell.store_get(CATALOG_REFRESH.into(), Err("HTTP 500".into()));
        assert_eq!(status(&s), Status { loading: false, refreshing: false });
        // A plain read while a catalog shows is neither (React: no refresh flag).
        read(&mut s, CATALOG);
        assert_eq!(status(&s), Status { loading: false, refreshing: false });
        // An empty catalog is no snapshot (React `length > 0`): a refresh loads.
        let mut s = Fake::default();
        s.shell.store_get(CATALOG.into(), Ok(json!({"catalog": []})));
        read(&mut s, CATALOG_REFRESH);
        assert_eq!(status(&s), Status { loading: true, refreshing: false });
    }

    /// Refresh keeps the list of the plain read, not the older reply of its own path. A cleared
    /// snapshot stays cleared.
    #[test]
    fn a_refresh_does_not_bring_an_older_list_back() {
        let mut s = Fake::default();
        let list = |model: &str| Ok(json!({"catalog": [{"provider": "p", "model": model, "spec": model}]}));
        for (path, model) in [(CATALOG_REFRESH, "old"), (CATALOG, "new")] {
            read(&mut s, path);
            s.shell.store_get(path.into(), list(model));
            sync(&mut s);
        }
        read(&mut s, CATALOG_REFRESH);
        assert_eq!(catalog(&s)[0].spec, "new");
        s.shell.store_get(CATALOG_REFRESH.into(), Err("HTTP 500".into()));
        assert!(!sync(&mut s));
        assert_eq!(catalog(&s)[0].spec, "new");
        s.shell.store_get(CATALOG_REFRESH.into(), list("newest"));
        s.shell.local.insert(SNAPSHOT.into(), Value::Null);
        s.shell.local.insert(CATALOG_RESET.into(), json!(true));
        assert!(!sync(&mut s));
    }

    #[test]
    fn the_stored_snapshot_shows_while_the_first_read_runs_and_each_read_saves_it() {
        let mut s = Fake::default();
        s.shell.local.insert(SNAPSHOT.into(), json!({"catalog": one_row()["catalog"], "savedAt": 1}));
        read(&mut s, CATALOG_REFRESH);
        // React: the snapshot shows, and the refresh runs as "Refreshing...".
        assert_eq!(status(&s), Status { loading: false, refreshing: true });
        assert_eq!(catalog(&s).len(), 1);
        // No reply yet: nothing to save.
        assert!(!sync(&mut s));
        // A reply arrives: it is saved once, with the page switches over it.
        s.shell.store_get(CATALOG_REFRESH.into(), Ok(json!({"catalog": [{"provider": "p", "model": "n", "spec": "p:n", "enabled": false}]})));
        s.shell.local.insert(ENABLED.into(), json!({"p:n": true}));
        assert!(sync(&mut s));
        assert_eq!(s.shell.local[SNAPSHOT]["catalog"][0]["spec"], "p:n");
        assert_eq!(s.shell.local[SNAPSHOT]["catalog"][0]["enabled"], true);
        assert!(!sync(&mut s));
    }

    #[test]
    fn prices_and_context_match_react() {
        assert_eq!(format_price(0.0), "$0");
        assert_eq!([0.038, 0.0155, 0.0625, 0.0399].map(format_price), ["$0.038", "$0.015", "$0.063", "$0.04"]);
        assert_eq!(format_price(0.09999999), "$0.10");
        assert_eq!(format_price(0.435), "$0.44");
        assert_eq!(format_price(0.3), "$0.30");
        assert_eq!(format_price(12.5), "$12.5");
        assert_eq!([12.35, 12.25].map(format_price), ["$12.3", "$12.3"]);
        assert_eq!(format_price(15.0), "$15");
        assert_eq!(format_price(150.0), "$150");
        assert_eq!(format_context(1_000_000.0), "1M");
        assert_eq!(format_context(1_048_576.0), "1.05M");
        assert_eq!(format_context(262_144.0), "262k");
        assert_eq!(format_context(8000.0), "8k");
    }

    #[test]
    fn facts_and_tiers() {
        let v = json!({"spec": "openrouter:x/y:free", "price_in": 0, "price_out": 0, "context_window": 163840, "image_input": false});
        assert_eq!(fact_parts(&v, "openrouter:x/y:free"), vec!["$0 / $0 per MTok", "164k context", "Text only", "Free tier"]);
        let plan = json!({"billing": "plan", "price_in": 3, "price_out": 15, "image_input": true});
        assert_eq!(fact_parts(&plan, "anthropic:claude"), vec!["Plan", "Vision"]);
        let nested = json!({"pricing": {"prompt": 1.25, "completion": 10}});
        assert_eq!(fact_parts(&nested, "openai:gpt"), vec!["$1.25 / $10 per MTok"]);
        assert_eq!(fact_parts(&json!({}), "local:a/b"), vec!["Local"]);
    }

    #[test]
    fn groups_keep_catalog_order_and_put_enabled_first() {
        let e = |p: &str, m: &str, on: bool| Entry { provider: p.into(), display: p.into(), model: m.into(), name: m.into(), spec: format!("{p}:{m}"), enabled: on, facts: String::new() };
        let cat = vec![e("b", "zeta", false), e("a", "beta", false), e("b", "alpha", false), e("b", "omega", true)];
        let gs = groups(&cat, "");
        assert_eq!(gs.iter().map(|g| g.0.as_str()).collect::<Vec<_>>(), ["b", "a"]);
        assert_eq!(gs[0].2.iter().map(|x| x.model.as_str()).collect::<Vec<_>>(), ["omega", "alpha", "zeta"]);
        assert_eq!(groups(&cat, "alp").len(), 1);
    }
}
