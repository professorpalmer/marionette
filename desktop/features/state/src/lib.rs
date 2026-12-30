//! The State panel of the right board (React `components/StatePane.tsx` and
//! `components/McpPane.tsx`): the view selector, then the CodeGraph, Wiki, Environment and MCP
//! cards.
//!
//! The app draws this view in the board card of tab [`TAB`]. The fetches follow React:
//! - The app fetches each [`WANTS`] path when the card opens, after each post and after a
//!   session switch. React loads these on mount and on `harness-config-changed`. [`POLL_MS`]
//!   is 0, so the app does not poll them.
//! - `/api/mcp` is fetched again every 4000 ms while the app is busy and every 15000 ms when it
//!   is idle (`usePolling(refreshMcp, 4000, { idleIntervalMs })`). `/api/codegraph` is fetched
//!   every 2000 ms while it indexes. The timers are in this crate (`kit::every`).
//! - `/api/wiki/graph` is fetched when the Wiki card is open and the wiki status is `ok`, each
//!   time that turns true (React `enabled: wikiOpen && wikiOkForGraph`).
//!
//! The graph and the timers start after the first frame. A parity state that shows the graph
//! is `async`, because a snapshot without the worker thread loads only `WANTS`.

mod kit;
mod mcp;

use kit::{EXTERNAL, LOADER, REFRESH, Tone, code, dot, fade, flag, grouped, hline, local_date, sans, save_flag, set_flag, small_button, small_button_spin, stat, stored, wider};
use marionette_ui::shell::REVEAL_STATE;
use marionette_ui::tokens::{colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::{El, Tx, col, el, icon, row, text};
use serde_json::{Value, json};
use std::collections::HashMap;

/// The board tab id of this panel (`marionette_ui::board::TABS`).
pub const TAB: &str = "state";

/// `api.getCodegraph()`.
const CODEGRAPH: &str = "/api/codegraph";
/// `api.getWikiStatus()`.
const WIKI: &str = "/api/wiki/status";
/// `api.getWikiGraph()`: React loads it when the Wiki card is open and the wiki is connected.
const GRAPH: &str = "/api/wiki/graph";
/// `api.environmentReadiness()`.
const ENV: &str = "/api/environment/readiness";

/// The `GET` paths that the app fetches when the card opens, after a post and after a session
/// switch. The graph is not here: see [`graph_wants`].
pub const WANTS: &[&str] = &[CODEGRAPH, WIKI, ENV, mcp::LIST, mcp::CATALOG];

/// No poll of all `WANTS`: each path with an interval has its own timer.
pub const POLL_MS: u64 = 0;
/// The poll while no session runs a turn: the same as `POLL_MS`.
pub const IDLE_POLL_MS: u64 = POLL_MS;

/// React `usePolling(refreshMcp, 4000, { idleIntervalMs: IDLE_POLL_MS })`: 4000 ms while the app
/// is busy, `IDLE_POLL_MS` (15000 ms, `lib/appActivity.ts`) when it is idle.
const MCP_POLL_SECS: f32 = 4.0;
const MCP_IDLE_POLL_SECS: f32 = 15.0;
/// React polls `/api/codegraph` every 2000 ms while `status == "indexing"`.
const CG_POLL_SECS: f32 = 2.0;

/// React `localStorage` keys (`kit::stored`, `kit::save_flag`).
const CARDS: &str = "pmharness.statePane.visibleCards.v1";
const CG_OPEN: &str = "pmharness.statePane.cgOpen";
const WIKI_OPEN: &str = "pmharness.statePane.wikiOpen";
const ENV_OPEN: &str = "pmharness.statePane.envOpen";
const MCP_OPEN: &str = "pmharness.statePane.mcpOpen";
/// Local key: the reply count of `/api/wiki/status` and `/api/wiki/graph` when the user asked
/// for them again (React `isValidating`).
const WIKI_CHECK: &str = "state.wiki.check";
/// The CodeGraph posts. React `reindexing` and `applyingExcludes` are true while each one runs.
const CG_REINDEX: &str = "/api/codegraph/reindex";
const CG_EXCLUDES: &str = "/api/codegraph/apply-excludes";
/// The marker path of a running readiness probe (`envLoading`).
const ENV_BUSY: &str = "state.envBusy";

/// `STATE_PANE_CARD_META`: id, label, short.
const CARD_META: [(&str, &str, &str); 4] = [("codegraph", "CodeGraph", "CG"), ("wiki", "Wiki", "Wiki"), ("environment", "Environment", "Env"), ("mcp", "MCP", "MCP")];
/// `DEFAULT_STATE_PANE_VISIBLE_CARDS`.
const CARD_DEFAULT: [bool; 4] = [true, true, false, true];

/// The visible cards: `pmharness.statePane.visibleCards.v1` (`loadStatePaneVisibleCards`).
fn visible<S: ShellHost>(s: &S) -> [bool; 4] {
    visible_from(stored(s, CARDS).as_deref())
}

/// `loadStatePaneVisibleCards` and `normalizeStatePaneVisibleCards`: the defaults, then each
/// boolean of the stored object; never all off.
fn visible_from(text: Option<&str>) -> [bool; 4] {
    let mut out = CARD_DEFAULT;
    if let Some(Ok(Value::Object(m))) = text.filter(|t| !t.is_empty()).map(serde_json::from_str::<Value>) {
        for (i, (id, _, _)) in CARD_META.iter().enumerate() {
            if let Some(b) = m.get(*id).and_then(Value::as_bool) {
                out[i] = b;
            }
        }
        if !out.iter().any(|b| *b) {
            out[0] = true;
        }
    }
    out
}

/// `saveStatePaneVisibleCards`: the object of the four ids.
fn save_visible<S: ShellHost>(s: &mut S, cards: [bool; 4]) {
    let mut m = serde_json::Map::new();
    for (i, (id, _, _)) in CARD_META.iter().enumerate() {
        m.insert((*id).into(), json!(cards[i]));
    }
    kit::save_value(s, CARDS, Value::Object(m));
}

/// `revealStatePaneCard`: shows card `i`, and saves only when it was hidden.
fn reveal_card<S: ShellHost>(s: &mut S, i: usize) {
    let mut cards = visible(s);
    if !cards[i] {
        cards[i] = true;
        save_visible(s, cards);
    }
}

/// The open part of `harness-expand-mcp` (`StatePane.tsx` `onExpandMcp`): `mcpOpen` true and
/// saved, and the MCP card shown. The view mounts this when `shell::REVEAL_STATE` is `"mcp"`,
/// clears the key, and scrolls the card into view.
fn reveal_mcp<S: ShellHost>(s: &S) -> Option<El> {
    if s.shell().local(REVEAL_STATE).and_then(Value::as_str) != Some("mcp") {
        return None;
    }
    Some(el().key("state-reveal-mcp").size(0.0, 0.0).absolute(0.0, 0.0).on_mount(|s: &mut S, tx: &mut Tx| {
        s.act(Action::Local(REVEAL_STATE.into(), Value::Null));
        save_flag(s, MCP_OPEN, true);
        reveal_card(s, 3);
        tx.scroll_into_view("state-card-mcp");
    }))
}

/// The `/api/mcp` poll. React `appBusy()` is true while a turn or a session runner runs
/// (`setActivity("turn")`, `setActivity("runners")`). Here that is a busy session row. When the
/// list is not there yet, the open fetch of `WANTS` is in flight, so the mount does not fetch.
fn mcp_poll<S: ShellHost>(s: &S) -> El {
    let busy = s.shell().sessions.iter().any(|r| r.busy);
    let secs = if busy { MCP_POLL_SECS } else { MCP_IDLE_POLL_SECS };
    let loaded = s.shell().get(mcp::LIST).is_some();
    kit::every::<S>("mcp", secs, s, loaded, |s: &mut S| s.act(Action::Refresh(mcp::LIST.into())))
}

/// React fetches the wiki graph only while `wikiOpen && wiki.status === "ok"`
/// (`useStaleWhileRevalidate(..., { enabled })`): once each time that turns true. This element
/// mounts when it turns true and fetches the graph then. The Refresh button of the Wiki card
/// fetches it again. A path in `shell.local[wants_key(TAB)]` would make the app fetch every
/// `WANTS` path again, so the graph is not there.
fn graph_wants<S: ShellHost>(s: &S) -> El {
    let ok = str_of(s.shell().get(WIKI), "status") == "ok";
    let open = flag(s, WIKI_OPEN, |v| v == Some("1"));
    let want = ok && open;
    let mut e = el().key(format!("state-graph-wants:{want}")).size(0.0, 0.0).absolute(0.0, 0.0);
    if want {
        e = e.on_mount(|s: &mut S, _tx: &mut Tx| {
            // After a failure this read shows its loader again.
            if s.shell().get_error(GRAPH).is_some() {
                let wiki = wiki_check(s).0;
                s.act(Action::Local(WIKI_CHECK.into(), json!({"wiki": wiki, "graph": s.shell().get_seq(GRAPH)})));
            }
            s.act(Action::Refresh(GRAPH.into()));
        });
    }
    e
}

/// `toggleStatePaneCardVisibility`: refuses to hide the last visible card.
fn toggle_card<S: ShellHost>(s: &mut S, i: usize) {
    let mut next = visible(s);
    next[i] = !next[i];
    if next.iter().any(|b| *b) {
        save_visible(s, next);
    }
}

/// The panel body. It fills the card below the card header.
pub fn view<S: ShellHost>(s: &S) -> El {
    let cards = visible(s);
    let mut body = col()
        .key("state-panel")
        .w_full()
        .h_full()
        .min_h(0.0)
        .pt(rem(0.5))
        .px(rem(0.5))
        .pb(rem(0.375))
        .gap(rem(0.25))
        .child(mcp_poll::<S>(s))
        .child(graph_wants::<S>(s))
        .children(reveal_mcp::<S>(s))
        .child(toolbar::<S>(cards));
    if str_of(s.shell().get(CODEGRAPH), "status") == "indexing" {
        // React `usePolling(revalidateCg, 2000, { enabled: cg?.status === "indexing" })`. It runs
        // when the CodeGraph card is hidden too.
        body = body.child(kit::every::<S>("cg", CG_POLL_SECS, s, true, |s: &mut S| s.act(Action::Refresh(CODEGRAPH.into()))));
    }
    if cards[0] {
        body = body.child(codegraph::<S>(s));
    }
    if cards[1] {
        body = body.child(wiki::<S>(s));
    }
    if cards[2] {
        body = body.child(environment::<S>(s));
    }
    if cards[3] {
        body = body.child(mcp_card::<S>(s));
    }
    body
}

/// The view selector: "View" and one toggle for each card.
fn toolbar<S: ShellHost>(cards: [bool; 4]) -> El {
    let c = colors();
    let mut bar = row()
        .key("state-view")
        .role("toolbar")
        .label("Status card visibility")
        .w_full()
        .px(rem(0.125))
        .gap(rem(0.125))
        .center_y()
        .child(text("VIEW").key("state-view-label").font(wider(9.0, 400.0, 13.5)).color(c.faint.alpha(0.8)).single_line().mr(rem(0.125)));
    for (i, (id, label, short)) in CARD_META.iter().enumerate() {
        let on = cards[i];
        let words = format!("{} {label}", if on { "Hide" } else { "Show" });
        let mut b = row()
            .key(format!("state-view-{id}"))
            .role("button")
            .label(words.clone())
            .focusable(true)
            .focus_ring(1.0, 0.0, c.accent)
            .cursor(rune::Cursor::Pointer)
            .h(rem(1.25))
            .min_w(rem(1.65))
            .px(rem(0.25) + 1.0)
            .center()
            .radius(rem(0.25))
            .hover_motion(fade(), fade())
            .hover_group_pointer()
            .on_press(move |s: &mut S, _tx: &mut Tx| toggle_card(s, i));
        let t = text(*short).key("text").font(sans(9.0, 500.0, 13.5)).single_line();
        if on {
            b = b.fill(c.panel2.alpha(0.5)).border(1.0, c.edge.alpha(0.5)).child(t.color(c.muted));
        } else {
            b = b.border(1.0, Color::TRANSPARENT).hover_border(c.edge.alpha(0.35)).child(t.color(c.faint.alpha(0.55)).group_color(c.faint));
        }
        bar = bar.child(b);
    }
    bar
}

use rune::Color;

/// A card: `rounded-md border border-edge/40 bg-panel/40 overflow-hidden`.
fn card(key: &'static str) -> El {
    let c = colors();
    col().key(key).w_full().padding(1.0).radius(rem(0.375)).fill(c.panel.alpha(0.4)).border(1.0, c.edge.alpha(0.4)).clip_x().clip_y()
}

/// What a card header shows after its title.
struct Status {
    lead: El,
    word: String,
    metric: String,
}

/// The header button of a card: chevron, title, dot, word, and the metric at the right end.
fn card_header<S: ShellHost>(key: &'static str, open: bool, title: &'static str, st: Status, help: String, toggle: impl Fn(&mut S) + 'static) -> El {
    let c = colors();
    let chevron = icon(if open { &kit::CHEVRON_DOWN } else { &kit::CHEVRON_RIGHT }, rem(0.75)).key("chevron").color(c.faint);
    let mut h = row()
        .key(key)
        .role("button")
        .label(help.clone())
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .w_full()
        .px(rem(0.625))
        .py(rem(0.375))
        .gap(rem(0.5))
        .center_y()
        .hover_fill(c.panel2.alpha(0.3))
        .hover_motion(fade(), fade())
        .on_press(move |s: &mut S, _tx: &mut Tx| toggle(s))
        .child(chevron)
        .child(text(title).key("title").font(wider(10.0, 600.0, 15.0)).color(c.faint).single_line())
        .child(st.lead)
        .child(text(st.word).key("word").font(sans(10.0, 400.0, 15.0)).color(c.muted).single_line())
        .child(el().key("space").grow(1.0).min_w(0.0));
    if !st.metric.is_empty() {
        h = h.child(text(st.metric).key("metric").font(sans(10.0, 400.0, 15.0)).color(c.faint).single_line().truncate().min_w(0.0).shrink());
    }
    h
}

/// The open part of a card, under a `border-t border-edge/30` line.
fn details(key: &'static str, pt: f32, body: El) -> El {
    col()
        .key(key)
        .w_full()
        .child(hline("line", colors().edge.alpha(0.3)))
        .child(body.w_full().px(rem(0.625)).pb(rem(0.5)).pt(pt))
}

/// A spinning-loader stand-in (`Loader2 animate-spin`), `size` px.
fn loader(color: Color, size: f32) -> El {
    icon(&LOADER, size).key("loader").color(color)
}

fn str_of<'a>(v: Option<&'a Value>, k: &str) -> &'a str {
    v.and_then(|v| v.get(k)).and_then(Value::as_str).unwrap_or_default()
}

fn int_of(v: Option<&Value>, k: &str) -> Option<i64> {
    v.and_then(|v| v.get(k)).and_then(|x| x.as_i64().or_else(|| x.as_f64().map(|f| f as i64)))
}

/// Does a read with no reply yet show its loader? After a failure with no data React shows no
/// loader, until a new read runs (`isValidating`).
fn first_read(has_data: bool, failed: bool, validating: bool) -> bool {
    !has_data && (validating || !failed)
}

/// Is a Refresh still running? `ENV_BUSY` is `{marker, seq}`: the reply under the marker path (a
/// value or an error), fetched after the probe, means that the Refresh is done.
fn env_busy<S: ShellHost>(s: &S) -> bool {
    s.shell().local(ENV_BUSY).and_then(|v| v["marker"].as_str()).is_some_and(|m| !s.shell().get.contains_key(m) && s.shell().get_error(m).is_none())
}

/// `?refresh=1` probes again.
fn env_refresh<S: ShellHost>(s: &mut S) {
    let probe = format!("{ENV}?refresh=1");
    let marker = format!("{ENV}?op={}", kit::next_op(s));
    s.act(Action::Local(ENV_BUSY.into(), json!({"marker": marker, "seq": s.shell().get_seq(&probe)})));
    s.act(Action::Refresh(probe));
}

/// Replies come in any order, so the plain path reads the new cached result after the probe only.
fn env_settle<S: ShellHost>(s: &S) -> Option<El> {
    let run = s.shell().local(ENV_BUSY)?;
    let (marker, seq) = (run["marker"].as_str()?.to_owned(), run["seq"].as_u64()?);
    (s.shell().get_seq(&format!("{ENV}?refresh=1")) > seq).then(|| {
        el().key(format!("state-env-settle:{marker}")).size(0.0, 0.0).absolute(0.0, 0.0).a11y_hidden().on_mount(move |s: &mut S, _tx: &mut Tx| {
            s.act(Action::Local(ENV_BUSY.into(), json!({"marker": marker})));
            s.act(Action::Refresh(ENV.into()));
            s.act(Action::Refresh(marker.clone()));
        })
    })
}

/// The app calls it on each poll, also when the panel is shut.
pub fn sync<S: ShellHost>(s: &mut S) -> bool {
    mcp::sync(s)
}

// ---------------------------------------------------------------------------------------------
// CodeGraph.

fn codegraph<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let cg = s.shell().get(CODEGRAPH);
    let status = str_of(cg, "status");
    let (ready, indexing, needs_scope) = (status == "ready", status == "indexing", status == "needs_scope");
    let open = flag(s, CG_OPEN, |v| v == Some("1"));
    let word = match status {
        "indexing" => "indexing",
        "ready" => "ready",
        "needs_scope" => "needs scope",
        "unsupported" => "failed",
        _ => "none",
    };
    let metric = cg_metric(cg);
    let refused = cg_refused(cg);
    let lead = if indexing {
        loader(c.accent, rem(0.625))
    } else {
        dot("dot", if ready { c.good } else if needs_scope { c.accent } else { c.faint })
    };
    let help = if open { "Hide CodeGraph details" } else { "Show CodeGraph details" };
    let header = card_header::<S>("state-cg-header", open, "CODEGRAPH", Status { lead, word: word.into(), metric }, help.into(), move |s: &mut S| save_flag(s, CG_OPEN, !open));
    let mut out = card("state-card-codegraph").child(header);
    if let Some(why) = refused.filter(|_| open) {
        let why = text(why.to_owned()).key("state-cg-refused").font(sans(10.0, 400.0, 13.75)).color(c.muted).wrap().w_full();
        out = out.child(details("state-cg-details", rem(0.25), col().key("state-cg-body").child(why)));
    } else if open && status != "none" && cg.is_some() {
        out = out.child(details("state-cg-details", rem(0.25), codegraph_body::<S>(s, cg)));
    }
    out
}

/// Why the backend does not index the open folder (your home folder, Marionette Home).
fn cg_refused(cg: Option<&Value>) -> Option<&str> {
    (str_of(cg, "status") == "none").then(|| str_of(cg, "reason")).filter(|r| !r.is_empty())
}

/// The text at the right end of the CodeGraph row.
fn cg_metric(cg: Option<&Value>) -> String {
    match (str_of(cg, "status"), int_of(cg, "nodes")) {
        ("ready", Some(n)) => format!("{} nodes", grouped(n)),
        ("indexing", _) => "working".into(),
        ("needs_scope", _) => "scope tree".into(),
        ("none", _) if cg_refused(cg).is_some() => "not indexed".into(),
        ("none", _) => "no workspace".into(),
        _ => String::new(),
    }
}

/// The texts of "Apply asset excludes", "Retry index" and "Re-index": each one names its own run.
fn cg_labels(applying: bool, reindexing: bool, indexing: bool) -> [&'static str; 3] {
    [
        if applying { "Applying..." } else { "Apply asset excludes" },
        if reindexing { "Indexing..." } else { "Retry index" },
        if reindexing || indexing { "Indexing..." } else { "Re-index" },
    ]
}

/// Reads the index again. The app fetches the `WANTS` paths after the reply, as React revalidates
/// after the call.
fn reindex<S: ShellHost>(s: &mut S) {
    s.act(Action::Post { path: CG_REINDEX.into(), body: json!({}) });
}

fn codegraph_body<S: ShellHost>(s: &S, cg: Option<&Value>) -> El {
    let c = colors();
    let status = str_of(cg, "status");
    let (indexing, needs_scope) = (status == "indexing", status == "needs_scope");
    let (applying, reindexing) = (s.shell().is_posting(CG_EXCLUDES), s.shell().is_posting(CG_REINDEX));
    let working = applying || reindexing;
    let [excludes_label, retry_label, reindex_label] = cg_labels(applying, reindexing, indexing);
    let mut body = col().key("state-cg-body");
    if needs_scope {
        let reason = match str_of(cg, "reason") {
            "" => "This workspace is too large or asset-heavy to index as a whole.".to_owned(),
            r => r.to_owned(),
        };
        let action = cg.and_then(|v| v.get("suggested_action"));
        let mut buttons = row().key("state-cg-scope-actions").w_full().flex_wrap().gap(rem(0.375));
        let sub_path = str_of(action, "path").to_owned();
        if str_of(action, "kind") == "open_subdir" && !sub_path.is_empty() {
            buttons = buttons.child(small_button::<S>("state-cg-open-subdir", "Open source subdir", None, Tone::Accent, 0.375, false, "Open source subdir", move |s: &mut S| {
                s.act(Action::Post { path: "/api/workspace/open".into(), body: json!({"path": sub_path}) });
            }));
        }
        let excludes: Vec<Value> = action
            .and_then(|a| a.get("excludes"))
            .or_else(|| cg.and_then(|v| v.get("preflight")).and_then(|p| p.get("suggested_excludes")))
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        buttons = buttons
            .child(small_button::<S>("state-cg-excludes", excludes_label, None, Tone::Plain, 0.375, working, "Apply asset excludes", move |s: &mut S| {
                s.act(Action::Post { path: CG_EXCLUDES.into(), body: json!({"excludes": excludes}) });
            }))
            .child(small_button::<S>("state-cg-retry", retry_label, None, Tone::Plain, 0.375, working, "Retry index", |s: &mut S| reindex(s)));
        body = body.child(
            col()
                .key("state-cg-scope")
                .w_full()
                .mb(rem(0.5))
                .gap(rem(0.375))
                .child(text(reason).key("reason").font(sans(10.0, 400.0, 13.75)).color(c.warn).wrap().w_full())
                .child(buttons),
        );
    }
    let num = |k: &str| int_of(cg, k).map_or_else(|| "-".to_owned(), grouped);
    body = body.child(
        row()
            .key("state-cg-stats")
            .w_full()
            .gap(rem(0.5))
            .child(stat("nodes", "NODES", num("nodes")))
            .child(stat("edges", "EDGES", num("edges")))
            .child(stat("files", "FILES", num("files"))),
    );
    let langs: Vec<String> = cg.and_then(|v| v.get("languages")).and_then(Value::as_array).map(|a| a.iter().filter_map(Value::as_str).map(str::to_owned).collect()).unwrap_or_default();
    if !langs.is_empty() {
        let mut chips = row().key("state-cg-langs").w_full().mt(rem(0.5)).flex_wrap().gap(rem(0.25));
        for (i, l) in langs.into_iter().enumerate() {
            chips = chips.child(
                row()
                    .key(format!("lang-{i}"))
                    .px(rem(0.25) + 1.0)
                    .py(2.0)
                    .radius(rem(0.25))
                    .fill(c.panel2)
                    .border(1.0, c.edge.alpha(0.6))
                    .child(text(l).key("text").font(sans(9.0, 400.0, 13.5)).color(c.faint).single_line()),
            );
        }
        body = body.child(chips);
    }
    let last = str_of(cg, "last_indexed");
    let mut foot = row().key("state-cg-foot").w_full().mt(rem(0.5)).gap(rem(0.5)).center_y();
    foot = if last.is_empty() {
        foot.child(el().key("space").grow(1.0))
    } else {
        foot.child(text(format!("Indexed {}", local_date(last))).key("indexed").font(sans(8.0, 400.0, 12.0)).color(c.faint).single_line().truncate().min_w(0.0).shrink().grow(1.0))
    };
    if !needs_scope {
        foot = foot.child(small_button::<S>("state-cg-reindex", reindex_label, None, Tone::Plain, 0.375, reindexing || indexing, "Re-index", |s: &mut S| reindex(s)));
    }
    body = body.child(foot);
    let reason = str_of(cg, "reason");
    if (indexing || status == "unsupported") && !reason.is_empty() {
        body = body.child(text(reason.to_owned()).key("state-cg-reason").font(sans(9.0, 400.0, 13.5)).color(c.accent.alpha(0.8)).wrap().w_full().mt(rem(0.375)));
    }
    body
}

// ---------------------------------------------------------------------------------------------
// Wiki.

/// `openWikiSetup` opens this URL when `/api/wiki/handoff` gives no `setup_url`.
const WIKI_SETUP: &str = "https://portablellm.wiki/connect/marionette?client=marionette";

/// `api.startWikiHandoff()`: mints a nonce and gives `setup_url` with the loopback `return`.
const HANDOFF: &str = "/api/wiki/handoff";
/// `api.disconnectWiki()`.
const DISCONNECT: &str = "/api/wiki/disconnect";
/// Local keys: a handoff or a disconnect waits for its reply.
const HANDOFF_WAIT: &str = "state.wiki.handoff";
const DISCONNECT_WAIT: &str = "state.wiki.disconnect";

/// The desktop call `harnessIPC.popoutBrowser(url)`: the app opens its pop-out browser window.
/// An app with no browser opens the URL in the system browser.
const POPOUT: &str = "/bridge/desktop/browser.popout";

/// `openWikiSetup`: ask for the handoff, then open its `setup_url` when the reply lands, in the
/// pop-out window, as Electron does. The pop-out window watches for the loopback return page
/// (`/api/wiki/connect?nonce=`), and the app then calls [`wiki_connected`].
fn open_wiki_setup<S: ShellHost>(s: &mut S) {
    if s.shell().is_posting(HANDOFF) {
        return;
    }
    set_flag(s, HANDOFF_WAIT, true);
    s.act(Action::Post { path: HANDOFF.into(), body: json!({}) });
}

/// The effects of the wiki post replies, as zero-size elements that act when they mount:
/// open the handoff URL (the fallback URL when the handoff fails), and show the React toast when
/// the disconnect fails.
fn wiki_effects<S: ShellHost>(s: &S) -> Vec<El> {
    let mut out = Vec::new();
    let waits = |k: &str| s.shell().local(k).and_then(Value::as_bool).unwrap_or(false);
    if waits(HANDOFF_WAIT)
        && let Some(reply) = s.shell().posted(HANDOFF)
    {
        let url = match reply {
            Ok(v) => v.get("setup_url").and_then(Value::as_str).filter(|u| !u.is_empty()).unwrap_or(WIKI_SETUP).to_owned(),
            Err(_) => WIKI_SETUP.to_owned(),
        };
        out.push(el().key("state-wiki-handoff-open").size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| {
            set_flag(s, HANDOFF_WAIT, false);
            s.act(Action::ForgetPost(HANDOFF.into()));
            s.act(Action::PostOnly { path: POPOUT.into(), body: json!({ "url": url }) });
        }));
    }
    if waits(DISCONNECT_WAIT)
        && let Some(reply) = s.shell().posted(DISCONNECT)
    {
        let failed = reply.is_err();
        out.push(el().key("state-wiki-disconnect-done").size(0.0, 0.0).on_mount(move |s: &mut S, _tx: &mut Tx| {
            set_flag(s, DISCONNECT_WAIT, false);
            s.act(Action::ForgetPost(DISCONNECT.into()));
            if failed {
                s.act(Action::Notice("Could not disconnect the wiki. Try again.".into()));
            }
        }));
    }
    out
}

/// Electron `onWikiConnected` (StatePane): the Wiki card opens and shows (`revealCard`), and the
/// toast says "Wiki connected". The host reads the app state again (`harness-config-changed`)
/// and reads [`WIKI_STATUS`] again at 350 ms and 1 s until [`wiki_configured`] is true.
pub fn wiki_connected<S: ShellHost>(s: &mut S) {
    save_flag(s, WIKI_OPEN, true);
    reveal_card(s, 1);
    s.act(Action::Notice("Wiki connected".into()));
}

/// The wiki status path.
pub const WIKI_STATUS: &str = WIKI;

/// React `data.configured && data.status !== "not_configured"`.
pub fn wiki_configured<S: ShellHost>(s: &S) -> bool {
    let w = s.shell().get(WIKI);
    w.and_then(|v| v.get("configured")).and_then(Value::as_bool) == Some(true) && str_of(w, "status") != "not_configured"
}

fn wiki<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let w = s.shell().get(WIKI);
    let status = str_of(w, "status");
    let (ok, needs_auth, err) = (status == "ok", status == "needs_auth", status == "error");
    let open = flag(s, WIKI_OPEN, |v| v == Some("1"));
    let validating = wiki_validating(s);
    let lead = if validating || first_read(w.is_some(), s.shell().get_error(WIKI).is_some(), validating) {
        loader(c.faint, rem(0.625))
    } else {
        dot("dot", if ok { c.good } else if needs_auth { c.accent } else if err { c.risk } else { c.faint })
    };
    let word = if ok {
        "connected"
    } else if needs_auth {
        "public only"
    } else if err {
        "error"
    } else {
        "off"
    };
    let metric = if ok || needs_auth { format!("{} pages", int_of(w, "page_count").unwrap_or(0)) } else { String::new() };
    let help = if open { "Hide Wiki details" } else { "Show Wiki details" };
    let header = card_header::<S>("state-wiki-header", open, "WIKI", Status { lead, word: word.into(), metric }, help.into(), move |s: &mut S| save_flag(s, WIKI_OPEN, !open));
    let mut out = card("state-card-wiki").child(header).children(wiki_effects::<S>(s));
    if open {
        let body = if err {
            wiki_error::<S>(s, w)
        } else if needs_auth {
            wiki_public::<S>(s, w)
        } else if !ok {
            wiki_off::<S>(s)
        } else {
            wiki_ok::<S>(s, w)
        };
        out = out.child(details("state-wiki-details", rem(0.375), body));
    }
    out
}

/// The reply counts of the status and the graph when a re-check asked for them again.
fn wiki_check<S: ShellHost>(s: &S) -> (Option<u64>, Option<u64>) {
    let m = s.shell().local(WIKI_CHECK);
    let at = |k: &str| m.and_then(|m| m.get(k)).and_then(Value::as_u64);
    (at("wiki"), at("graph"))
}

/// React `wikiValidating`: a re-check of `/api/wiki/status` waits for its reply.
fn wiki_validating<S: ShellHost>(s: &S) -> bool {
    wiki_check(s).0.is_some_and(|n| s.shell().get_seq(WIKI) <= n)
}

/// React `wikiGraphValidating`: a re-check of `/api/wiki/graph` waits for its reply.
fn graph_validating<S: ShellHost>(s: &S) -> bool {
    wiki_check(s).1.is_some_and(|n| s.shell().get_seq(GRAPH) <= n)
}

/// The re-check button (`RefreshCw`): disabled, and its icon turns, while a re-check waits.
fn recheck<S: ShellHost>(s: &S, key: &'static str, help: &'static str, with_graph: bool) -> El {
    let busy = wiki_validating(s) || (with_graph && graph_validating(s));
    small_button_spin::<S>(key, "", Some(&REFRESH), Tone::Plain, 0.375, busy, busy, help, move |s: &mut S| {
        let graph = with_graph.then(|| s.shell().get_seq(GRAPH));
        s.act(Action::Local(WIKI_CHECK.into(), json!({"wiki": s.shell().get_seq(WIKI), "graph": graph})));
        s.act(Action::Refresh(WIKI.into()));
        if with_graph {
            s.act(Action::Refresh(GRAPH.into()));
        }
    })
}

fn disconnect<S: ShellHost>(help: &'static str) -> El {
    small_button::<S>("state-wiki-disconnect", "Disconnect", None, Tone::Danger, 0.5, false, help, |s: &mut S| {
        if s.shell().is_posting(DISCONNECT) {
            return;
        }
        set_flag(s, DISCONNECT_WAIT, true);
        s.act(Action::Post { path: DISCONNECT.into(), body: json!({}) });
    })
}

fn base_url(w: Option<&Value>) -> El {
    let url = str_of(w, "base_url");
    if url.is_empty() {
        return el().key("state-wiki-url").grow(1.0);
    }
    text(url.to_owned()).key("state-wiki-url").font(sans(8.0, 400.0, 12.0)).color(colors().faint).single_line().truncate().min_w(0.0).shrink().grow(1.0)
}

fn wiki_error<S: ShellHost>(s: &S, w: Option<&Value>) -> El {
    let c = colors();
    let msg = match str_of(w, "error") {
        "" => "Failed to fetch wiki status".to_owned(),
        e => e.to_owned(),
    };
    col()
        .key("state-wiki-error")
        .gap(rem(0.375))
        .child(text(msg).key("msg").font(sans(10.0, 400.0, 15.0).italic()).color(c.risk).wrap().w_full())
        .child(row().key("foot").w_full().gap(rem(0.5)).center_y().child(base_url(w)).child(
            // This React button is `flex items-center` with only the icon, so it has no line box.
            recheck::<S>(s, "state-wiki-recheck", "Re-check wiki connection", false).h(rem(0.625) + 2.0 * (rem(0.125) + 1.0)),
        ))
}

fn wiki_stats(w: Option<&Value>) -> El {
    row()
        .key("state-wiki-stats")
        .w_full()
        .gap(rem(0.5))
        .child(stat("pages", "PAGES", grouped(int_of(w, "page_count").unwrap_or(0))))
        .child(stat("links", "LINKS", grouped(int_of(w, "link_count").unwrap_or(0))))
}

fn wiki_public<S: ShellHost>(s: &S, w: Option<&Value>) -> El {
    let c = colors();
    let hint = match str_of(w, "hint") {
        "" => "Connected at public tier only. Paste your personal LLM URL or owner token in Settings \u{2192} Wiki Graph.".to_owned(),
        h => h.to_owned(),
    };
    let buttons = row()
        .key("state-wiki-actions")
        .w_full()
        .flex_wrap()
        .gap(rem(0.375))
        .center_y()
        .child(small_button::<S>("state-wiki-owner", "Owner console", Some(&EXTERNAL), Tone::Accent, 0.5, false, "Open portablellm.wiki Owner console", |s: &mut S| open_wiki_setup(s)))
        .child(disconnect::<S>("Clear wiki URL and token so you can reconnect"))
        .child(recheck::<S>(s, "state-wiki-recheck", "Re-check wiki connection", false));
    let mut out = col()
        .key("state-wiki-public")
        .gap(rem(0.375))
        .child(text(hint).key("hint").font(sans(10.0, 400.0, 16.25)).color(c.warn).wrap().w_full())
        .child(wiki_stats(w))
        .child(buttons);
    if !str_of(w, "base_url").is_empty() {
        out = out.child(row().key("url-row").w_full().child(base_url(w)));
    }
    out
}

fn wiki_off<S: ShellHost>(s: &S) -> El {
    let c = colors();
    col()
        .key("state-wiki-off")
        .gap(rem(0.375))
        .child(
            text("A portable LLM wiki is a personal, URL-addressable briefing about you that any model can read. Click below to open portablellm.wiki in a pop-out browser \u{2014} sign up (or sign in), and Marionette links automatically at owner tier. No token paste.")
                .key("intro")
                .font(sans(10.0, 400.0, 16.25))
                .color(c.faint)
                .wrap()
                .w_full(),
        )
        .child(
            row()
                .key("state-wiki-actions")
                .gap(rem(0.375))
                .center_y()
                .child(small_button::<S>("state-wiki-connect", "Connect portablellm.wiki", Some(&EXTERNAL), Tone::Accent, 0.5, false, "Open portablellm.wiki signup in a pop-out browser", |s: &mut S| open_wiki_setup(s)))
                .child(recheck::<S>(s, "state-wiki-recheck", "Re-check wiki connection", false)),
        )
}

/// `topWikiNodesByLinkCount`: the five pages with the most links.
fn top_linked(graph: &Value) -> Vec<(String, String, Option<String>, usize)> {
    let mut counts: HashMap<&str, usize> = HashMap::new();
    for e in graph.get("edges").and_then(Value::as_array).into_iter().flatten() {
        *counts.entry(str_of(Some(e), "source")).or_default() += 1;
        *counts.entry(str_of(Some(e), "target")).or_default() += 1;
    }
    let mut degree: Vec<(&str, usize)> = counts.into_iter().collect();
    degree.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(b.0)));
    let nodes = graph.get("nodes").and_then(Value::as_array);
    degree
        .into_iter()
        .take(5)
        .map(|(id, links)| {
            let node = nodes.and_then(|n| n.iter().find(|n| str_of(Some(n), "id") == id));
            let title = node.map(|n| str_of(Some(n), "title").trim().to_owned()).filter(|t| !t.is_empty()).unwrap_or_else(|| id.to_owned());
            let section = node.map(|n| str_of(Some(n), "section").to_owned()).filter(|t| !t.is_empty());
            (id.to_owned(), title, section, links)
        })
        .collect()
}

fn wiki_ok<S: ShellHost>(s: &S, w: Option<&Value>) -> El {
    let c = colors();
    let mut out = col().key("state-wiki-ok").gap(rem(0.5)).child(wiki_stats(w));
    let graph = s.shell().get(GRAPH);
    let gstatus = str_of(graph, "status");
    let top = graph.filter(|_| gstatus == "ok").map(top_linked).unwrap_or_default();
    if first_read(graph.is_some(), s.shell().get_error(GRAPH).is_some(), graph_validating(s)) {
        out = out.child(
            row()
                .key("state-wiki-loading")
                .gap(rem(0.375))
                .center_y()
                .child(loader(c.faint, rem(0.625)))
                .child(text("Loading graph\u{2026}").key("text").font(sans(9.0, 400.0, 13.5)).color(c.faint).single_line()),
        );
    } else if gstatus == "error" {
        let msg = match str_of(graph, "error") {
            "" => "Could not load wiki graph".to_owned(),
            e => e.to_owned(),
        };
        out = out.child(text(msg).key("state-wiki-graph-error").font(sans(9.0, 400.0, 12.375)).color(c.risk.alpha(0.9)).wrap().w_full());
    } else if gstatus == "needs_auth" {
        let msg = match str_of(graph, "hint") {
            "" => "Owner token required for graph preview".to_owned(),
            h => h.to_owned(),
        };
        out = out.child(text(msg).key("state-wiki-graph-auth").font(sans(9.0, 400.0, 12.375)).color(c.warn).wrap().w_full());
    } else if !top.is_empty() {
        let mut list = col().key("list").w_full().gap(rem(0.125));
        for (i, (_id, title, section, links)) in top.into_iter().enumerate() {
            let mut full = title.clone();
            let mut spans = Vec::new();
            if let Some(sec) = section {
                full.push_str(&format!(" \u{b7} {sec}"));
                spans.push(rune::Span { color: Some(c.faint), ..rune::Span::new(title.len(), full.len()) });
            }
            list = list.child(
                row()
                    .key(format!("top-{i}"))
                    .w_full()
                    .gap(rem(0.375))
                    .items_baseline()
                    .child(text(full).key("name").font(sans(9.0, 400.0, 12.375)).color(c.muted).spans(spans).single_line().truncate().min_w(0.0).shrink().grow(1.0))
                    .child(text(links.to_string()).key("links").font(sans(9.0, 400.0, 12.375)).color(c.faint).single_line()),
            );
        }
        out = out.child(
            col()
                .key("state-wiki-top")
                .w_full()
                .child(text("TOP LINKED").key("caption").font(kit::wide(9.0, 400.0, 13.5)).color(c.faint).single_line().mb(rem(0.25)))
                .child(list),
        );
    } else if gstatus == "ok" && graph.and_then(|g| g.get("edges")).and_then(Value::as_array).is_none_or(Vec::is_empty) {
        out = out.child(text("No links in graph yet").key("state-wiki-no-links").font(sans(9.0, 400.0, 13.5).italic()).color(c.faint).single_line());
    }
    out.child(
        row()
            .key("state-wiki-foot")
            .w_full()
            .gap(rem(0.5))
            .center_y()
            .child(base_url(w))
            .child(row().key("buttons").gap(rem(0.375)).center_y().child(disconnect::<S>("Clear wiki URL and token")).child(recheck::<S>(s, "state-wiki-refresh", "Refresh Wiki Stats", true))),
    )
}

// ---------------------------------------------------------------------------------------------
// Environment.

const ENV_ITEMS: [(&str, &str, &str, &str); 3] = [
    ("Browser", "browser", "Standalone Chrome/Chromium (not Electron)", "browser"),
    ("Python", "python_analyzer", "pyright on PATH or workspace .venv / node_modules", "py"),
    ("TypeScript", "typescript_analyzer", "tsc on PATH or workspace node_modules/.bin", "ts"),
];

fn environment<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let env = s.shell().get(ENV).filter(|v| v.is_object() && v.get("error").is_none());
    let refreshing = env_busy(s);
    let notice = env_notice(s);
    // React `envLoading`: the first read, or a Refresh, waits for its reply.
    let loading = (env.is_none() && notice.is_none() && s.shell().get_error(ENV).is_none()) || refreshing;
    let open = flag(s, ENV_OPEN, |v| v == Some("1"));
    let avail = |k: &str| env.and_then(|e| e.get(k)).and_then(|i| i.get("available")).and_then(Value::as_bool).unwrap_or(false);
    let ready = ENV_ITEMS.iter().filter(|(_, k, _, _)| avail(k)).count();
    let lead = if loading {
        loader(c.accent, rem(0.625))
    } else {
        dot("dot", if notice.is_some() { c.risk } else if env.is_none() { c.faint } else if ready == 3 { c.good } else if ready > 0 { c.accent } else { c.faint })
    };
    let word = if notice.is_some() {
        "error".into()
    } else if env.is_some() {
        format!("{ready}/3 ready")
    } else {
        "\u{2026}".into()
    };
    let metric = ENV_ITEMS.iter().filter(|(_, k, _, _)| avail(k)).map(|(_, _, _, m)| *m).collect::<Vec<_>>().join(" \u{b7} ");
    let help = if open { "Hide environment readiness" } else { "Show environment readiness" };
    let header = card_header::<S>("state-env-header", open, "ENVIRONMENT", Status { lead, word, metric }, help.into(), move |s: &mut S| save_flag(s, ENV_OPEN, !open));
    let mut out = card("state-card-environment").child(header).children(env_settle(s));
    if open {
        let mut body = col().key("state-env-body").gap(rem(0.5));
        if let Some(msg) = &notice {
            body = body.child(
                row()
                    .key("state-env-error")
                    .role("alert")
                    .w_full()
                    .px(rem(0.5) + 1.0)
                    .py(rem(0.375) + 1.0)
                    .radius(rem(0.25))
                    .fill(c.risk.alpha(0.1))
                    .border(1.0, c.risk.alpha(0.35))
                    .child(text(msg.clone()).key("text").font(sans(10.0, 400.0, 13.75)).color(c.risk).wrap().w_full()),
            );
        }
        match env {
            None if notice.is_some() => {}
            None => {
                let words = if loading { "Checking optional tools\u{2026}" } else { "No readiness data yet." };
                body = body.child(text(words).key("state-env-wait").role("status").font(sans(9.0, 400.0, 12.375)).color(c.faint).wrap().w_full());
            }
            Some(e) => {
                body = body.child(
                    text("Optional tools for the active workspace. Missing items are not product failures \u{2014} install locally when you need them. Browser tools stay hidden without standalone Chrome.")
                        .key("state-env-intro")
                        .font(sans(9.0, 400.0, 12.375))
                        .color(c.faint)
                        .wrap()
                        .w_full(),
                );
                for (label, k, hint, _) in ENV_ITEMS {
                    let item = e.get(k);
                    let ok = avail(k);
                    let word = if ok { "available" } else { "unavailable" };
                    let line = row()
                        .key("line")
                        .role("status")
                        .label(format!("{label}: {word}"))
                        .gap(rem(0.375))
                        .center_y()
                        .child(dot("dot", if ok { c.good } else { c.faint }))
                        .child(text(label).key("label").font(sans(10.0, 500.0, 15.0)).color(c.txt).single_line())
                        .child(text(word).key("word").font(sans(10.0, 400.0, 15.0)).color(c.muted).single_line());
                    let path = str_of(item, "path");
                    let sub = if ok && !path.is_empty() {
                        text(path.to_owned()).key("path").font(code(9.0, 400.0, 13.5)).color(c.faint).single_line().truncate().w_full().pl(rem(0.75))
                    } else {
                        let remedy = match str_of(item, "remedy") {
                            "" => hint.to_owned(),
                            r => r.to_owned(),
                        };
                        text(remedy).key("remedy").font(sans(9.0, 400.0, 12.375)).color(c.muted).wrap().w_full().pl(rem(0.75))
                    };
                    body = body.child(col().key(format!("state-env-{k}")).w_full().gap(rem(0.125)).child(line).child(sub));
                }
            }
        }
        body = body.child(row().key("state-env-foot").w_full().justify_end().child(small_button::<S>(
            "state-env-refresh",
            "Refresh",
            Some(&REFRESH),
            Tone::Plain,
            0.375,
            refreshing,
            "Re-probe Chrome and analyzers",
            |s: &mut S| env_refresh(s),
        )));
        out = out.child(details("state-env-details", rem(0.25), body));
    }
    out
}

/// React `envFetchError` (`refreshEnvReady`): the error of the last readiness read, none while a
/// Refresh runs. A failed `?refresh=1` probe counts until the next Refresh.
fn env_notice<S: ShellHost>(s: &S) -> Option<String> {
    if env_busy(s) {
        return None;
    }
    let probe = s.shell().local(ENV_BUSY).is_some().then(|| s.shell().get_error(&format!("{ENV}?refresh=1"))).flatten();
    env_error_text(probe.or_else(|| s.shell().get_error(ENV)))
}

/// `e.message || "Failed to load environment readiness"`, with the backend words of the error.
/// `marionette_client::error_words`: the words after `HTTP <status>: `, else all of the text.
/// This crate does not depend on the client crate.
fn error_words(err: &str) -> &str {
    err.split_once("HTTP ").and_then(|(_, r)| r.split_once(": ")).map_or(err, |(_, m)| m).trim()
}

fn env_error_text(err: Option<&str>) -> Option<String> {
    let e = err?;
    let words = error_words(e);
    Some(if words.is_empty() { "Failed to load environment readiness".into() } else { words.to_owned() })
}

// ---------------------------------------------------------------------------------------------
// MCP.

fn mcp_card<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let open = flag(s, MCP_OPEN, |v| v != Some("0"));
    let servers = mcp::servers(s);
    let total = servers.len();
    let running = servers.iter().filter(|v| v.get("running").and_then(Value::as_bool).unwrap_or(false)).count();
    let lead = dot("dot", if running > 0 { c.good } else if total > 0 { c.accent } else { c.faint });
    let word = if total == 0 {
        "none"
    } else if running > 0 {
        "running"
    } else {
        "stopped"
    };
    let metric = if total > 0 { format!("{running}/{total}") } else { String::new() };
    let help = if open { "Hide MCP servers" } else { "Show MCP servers" };
    let header = card_header::<S>("state-mcp-header", open, "MCP", Status { lead, word: word.into(), metric }, help.into(), move |s: &mut S| save_flag(s, MCP_OPEN, !open));
    let mut out = card("state-card-mcp").child(header);
    if open {
        out = out.grow(1.0).min_h(0.0).child(
            col()
                .key("state-mcp-body")
                .w_full()
                .grow(1.0)
                .min_h(0.0)
                .clip_y()
                .child(hline("line", c.edge.alpha(0.3)))
                .child(mcp::pane::<S>(s)),
        );
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(Default)]
    struct H {
        shell: marionette_ui::Shell,
        reads: Vec<String>,
        spare: rune::TextEdit,
    }
    impl ShellHost for H {
        fn shell(&self) -> &marionette_ui::Shell {
            &self.shell
        }
        fn act(&mut self, a: Action) {
            match a {
                Action::Local(k, v) => {
                    self.shell.local.insert(k, v);
                }
                Action::Refresh(path) => self.reads.push(path),
                _ => {}
            }
        }
        fn field(&self, _: &str) -> Option<&rune::TextEdit> {
            None
        }
        fn field_mut(&mut self, _: &str) -> &mut rune::TextEdit {
            &mut self.spare
        }
    }

    /// The cached path is read after the reply of the probe, not beside it.
    #[test]
    fn a_refresh_reads_the_card_after_the_probe() {
        fn root(s: &H, _: &mut rune::Cx<H>) -> El {
            environment(s)
        }
        let mut h = H::default();
        env_refresh(&mut h);
        let mut rt = rune::Runtime::new(h, root, (300.0, 300.0), rune::Env::new(true, 1.0));
        rt.frame(0.0);
        assert_eq!(rt.state.reads, ["/api/environment/readiness?refresh=1"]);
        rt.update(|s, _| s.shell.store_get("/api/environment/readiness?refresh=1".into(), Ok(json!({}))));
        rt.frame(0.1);
        rt.frame(0.2);
        assert_eq!(rt.state.reads[1..], ["/api/environment/readiness", "/api/environment/readiness?op=1"]);
        assert!(env_busy(&rt.state));
        rt.update(|s, _| s.shell.store_get("/api/environment/readiness?op=1".into(), Ok(json!({}))));
        assert!(!env_busy(&rt.state));
    }

    #[test]
    fn visible_cards_follow_normalize() {
        assert_eq!(visible_from(None), CARD_DEFAULT);
        assert_eq!(visible_from(Some("")), CARD_DEFAULT);
        assert_eq!(visible_from(Some("not json")), CARD_DEFAULT);
        assert_eq!(visible_from(Some(r#"{"environment": true, "mcp": false}"#)), [true, true, true, false]);
        // Never all off: CodeGraph comes back.
        assert_eq!(visible_from(Some(r#"{"codegraph": false, "wiki": false, "environment": false, "mcp": false}"#)), [true, false, false, false]);
        // A value that is not a boolean keeps the default.
        assert_eq!(visible_from(Some(r#"{"wiki": "no"}"#)), CARD_DEFAULT);
    }

    /// A failed first read ends its loader. A re-check shows it again.
    #[test]
    fn a_failed_read_shows_no_loader() {
        assert!(first_read(false, false, false), "the first read waits");
        assert!(!first_read(false, true, false), "it failed");
        assert!(first_read(false, true, true), "a new read runs");
        assert!(!first_read(true, true, true), "old data stays");
    }

    #[test]
    fn a_folder_without_an_index_says_why() {
        let why = "CodeGraph does not index your home folder. Open a project folder.";
        let home = json!({"status": "none", "repo": "/Users/me", "reason": why});
        assert_eq!((cg_metric(Some(&home)).as_str(), cg_refused(Some(&home))), ("not indexed", Some(why)));
        let nothing_open = json!({"status": "none", "repo": ""});
        assert_eq!((cg_metric(Some(&nothing_open)).as_str(), cg_refused(Some(&nothing_open))), ("no workspace", None));
        let ready = json!({"status": "ready", "nodes": 1200, "reason": "old"});
        assert_eq!((cg_metric(Some(&ready)).as_str(), cg_refused(Some(&ready))), ("1,200 nodes", None));
    }

    #[test]
    fn codegraph_buttons_name_their_own_run() {
        assert_eq!(cg_labels(false, false, false), ["Apply asset excludes", "Retry index", "Re-index"]);
        assert_eq!(cg_labels(true, false, false), ["Applying...", "Retry index", "Re-index"]);
        assert_eq!(cg_labels(false, true, false), ["Apply asset excludes", "Indexing...", "Indexing..."]);
        assert_eq!(cg_labels(false, false, true), ["Apply asset excludes", "Retry index", "Indexing..."]);
    }

    #[test]
    fn env_error_uses_backend_words() {
        assert_eq!(env_error_text(None), None);
        assert_eq!(env_error_text(Some("/api/environment/readiness: HTTP 500: probe crashed")).as_deref(), Some("probe crashed"));
        assert_eq!(env_error_text(Some("connection refused")).as_deref(), Some("connection refused"));
        assert_eq!(env_error_text(Some("/x: HTTP 500: ")).as_deref(), Some("Failed to load environment readiness"));
    }

    #[test]
    fn top_linked_counts_both_ends() {
        let g = json!({
            "nodes": [{"id": "a", "title": "A", "section": "projects"}, {"id": "b", "title": " "}, {"id": "c", "title": "C"}],
            "edges": [{"source": "a", "target": "b"}, {"source": "a", "target": "c"}, {"source": "b", "target": "c"}],
        });
        let top = top_linked(&g);
        assert_eq!(top[0].1, "A");
        assert_eq!(top[0].2.as_deref(), Some("projects"));
        assert_eq!(top[1].1, "b");
        assert_eq!(top.iter().map(|t| t.3).collect::<Vec<_>>(), vec![2, 2, 2]);
    }
}
