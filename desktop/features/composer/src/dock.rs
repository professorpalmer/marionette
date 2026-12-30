//! The dock notices above the composer card (`ComposerDock.tsx` lines 373-499): the wiki prepared
//! row, the memory proposal cards and the self-learning (distill) notice.
//!
//! The app fills the keys from the stream (`apps/desktop/src/dock.rs`). This module draws them.
//! Save, Skip, Ingest and Dismiss change the keys and post. The app reads the post replies.

use crate::{body, enter, fast};
use marionette_ui::tokens::{self, colors};
use marionette_ui::{Action, ShellHost, settings};
use rune::tok::TextStyle;
use rune::{Color, El, Icon, KeyEvent, Tx, col, el, icon, row, text};
use serde_json::{Value, json};

/// `{"pages": [..]}` of the wiki prepared row, or none.
pub const WIKI_PREPARED: &str = "composer.wiki_prepared";
/// `[{"id", "text", "category", "refine"?: {"kind", "scope"}}]`, in arrival order.
pub const MEMORY_PROPOSALS: &str = "composer.memory_proposals";
/// `{"text", "until"}`: the notice, and the wall clock second at which it clears (null: it stays).
pub const DISTILL_NOTICE: &str = "composer.distill_notice";
/// `{session: [id]}`: the proposals that a Save or Skip resolved (React
/// `memoryProposalResolution.ts`), so the stream cannot bring a card back.
pub const RESOLVED: &str = "composer.memory_resolved";
/// `{post key: value}`: one record for each Save, Skip or Ingest press in flight. The value is the
/// proposal (Save), the wiki pages (Ingest) or null (Skip). The app reads the reply of each key
/// and puts the card of a failed Save back, as the closure of each React press does.
pub const INFLIGHT: &str = "composer.dock_inflight";
/// The count of Ingest presses, for the post key of each press.
const INGEST_SEQ: &str = "composer.dock_ingest_seq";
/// The latch of the Advanced page that opens the Skills section (`expandSkills`).
pub const EXPAND_SKILLS: &str = "settings.expand_skills";

pub const MEMORY_ACCEPT: &str = "/api/memory/propose/accept";
pub const MEMORY_DISMISS: &str = "/api/memory/propose/dismiss";
pub const REFINE_ACCEPT: &str = "/api/refine/propose/accept";
pub const REFINE_DISMISS: &str = "/api/refine/propose/dismiss";
pub const WIKI_INGEST: &str = "/api/wiki/ingest-prepared";

/// `SELF_LEARNING_PREFIX` (`streamApply.ts`): a notice with this lead gets "Review in Skills".
pub const SELF_LEARNING_PREFIX: &str = "Self-learning:";

/// The hover key of the dock notices (one hovered control at a time).
const HOVER: &str = "composer.dock_hover";

/// `text-ui-11`, `text-ui-10.5` and `text-ui-10` with the body line height 1.5.
const UI11: TextStyle = tokens::ui(11.0, 400.0).lh(16.5);
const UI105: TextStyle = tokens::ui(10.5, 400.0).lh(15.75);
const UI105_MEDIUM: TextStyle = tokens::ui(10.5, 500.0).lh(15.75);
const UI10: TextStyle = tokens::ui(10.0, 400.0).lh(15.0);

static SHARE2: Icon = Icon {
    name: "lucide-share-2",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><line x1="8.59" x2="15.42" y1="13.51" y2="17.49"/><line x1="15.41" x2="8.59" y1="6.51" y2="10.49"/></g>"#,
};
static X: Icon = Icon {
    name: "lucide-x",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></g>"#,
};

/// One memory (or refine) proposal card.
#[derive(Clone, Debug, PartialEq)]
pub struct Proposal {
    pub id: String,
    pub text: String,
    pub category: String,
    /// `(kind, scope)` of a refine proposal.
    pub refine: Option<(String, String)>,
}

impl Proposal {
    pub fn parse(v: &Value) -> Option<Self> {
        let id = v["id"].as_str().filter(|s| !s.is_empty())?.to_owned();
        let text = v["text"].as_str().map(str::trim).filter(|s| !s.is_empty())?.to_owned();
        let category = v["category"].as_str().filter(|s| !s.is_empty()).unwrap_or("general").to_owned();
        let refine = v["refine"].is_object().then(|| {
            let f = |k: &str, d: &str| v["refine"][k].as_str().unwrap_or(d).to_owned();
            (f("kind", "memory"), f("scope", "global"))
        });
        Some(Proposal { id, text, category, refine })
    }

    pub fn to_json(&self) -> Value {
        let mut v = json!({ "id": self.id, "text": self.text, "category": self.category });
        if let Some((kind, scope)) = &self.refine {
            v["refine"] = json!({ "kind": kind, "scope": scope });
        }
        v
    }

    pub fn accept_path(&self) -> &'static str {
        if self.refine.is_some() { REFINE_ACCEPT } else { MEMORY_ACCEPT }
    }

    pub fn dismiss_path(&self) -> &'static str {
        if self.refine.is_some() { REFINE_DISMISS } else { MEMORY_DISMISS }
    }
}

/// The post key of one press: the route with a query that names the press. The backend routes a
/// POST by its path only (`urlparse(self.path).path`), and a fixture key with no query matches
/// any query. So each press has its own reply in `shell.posts`, and two presses in flight at the
/// same time do not share one reply.
pub fn post_key(path: &str, press: &str) -> String {
    format!("{path}?press={}", crate::encode(press))
}

/// The route of a post key.
pub fn route(key: &str) -> &str {
    key.split('?').next().unwrap_or(key)
}

/// The proposals in `shell.local`.
pub fn proposals<S: ShellHost>(s: &S) -> Vec<Proposal> {
    proposals_of(s.shell().local(MEMORY_PROPOSALS))
}

pub fn proposals_of(v: Option<&Value>) -> Vec<Proposal> {
    v.and_then(Value::as_array).map(|a| a.iter().filter_map(Proposal::parse).collect()).unwrap_or_default()
}

pub fn proposals_json(list: &[Proposal]) -> Value {
    Value::Array(list.iter().map(Proposal::to_json).collect())
}

/// The pages of the wiki prepared row (none when there is no row or no page).
pub fn wiki_pages(v: Option<&Value>) -> Option<&Vec<Value>> {
    v.and_then(|v| v["pages"].as_array()).filter(|p| !p.is_empty())
}

/// The text of the distill notice. A stored notice is `{"text", "until"}` or a bare string.
pub fn notice_text(v: Option<&Value>) -> Option<&str> {
    let v = v?;
    v.as_str().or_else(|| v["text"].as_str()).filter(|t| !t.is_empty())
}

/// A distill notice value that clears at `until` (wall clock seconds), or never.
pub fn notice(text: &str, until: Option<f64>) -> Value {
    json!({ "text": text, "until": until })
}

/// Records a resolved proposal of `session` (`rememberResolvedMemoryProposal`, 200 kept).
pub fn resolved_with(all: Option<&Value>, session: &str, id: &str, add: bool) -> Value {
    let mut map = all.filter(|v| v.is_object()).cloned().unwrap_or_else(|| json!({}));
    let mut ids: Vec<Value> = map[session].as_array().cloned().unwrap_or_default();
    ids.retain(|x| x.as_str() != Some(id));
    if add {
        ids.push(json!(id));
    }
    let skip = ids.len().saturating_sub(200);
    map[session] = Value::Array(ids.into_iter().skip(skip).collect());
    map
}

pub fn is_resolved(all: Option<&Value>, session: &str, id: &str) -> bool {
    all.and_then(|m| m[session].as_array()).is_some_and(|a| a.iter().any(|x| x.as_str() == Some(id)))
}

fn hot<S: ShellHost>(s: &S, key: &str) -> bool {
    s.shell().local(HOVER).and_then(Value::as_str) == Some(key)
}

fn track<S: ShellHost>(b: El, key: String) -> El {
    b.on_hover_change(move |s: &mut S, inside: bool, _: &mut Tx| {
        let now = s.shell().local(HOVER).and_then(Value::as_str) == Some(key.as_str());
        if inside && !now {
            s.act(Action::Local(HOVER.into(), Value::String(key.clone())));
        } else if !inside && now {
            s.act(Action::Local(HOVER.into(), Value::Null));
        }
    })
}

/// A text button. `press` runs on a press and on Enter.
/// `press` gets the key of the button and true when a key (Enter) pressed it.
fn button<S: ShellHost>(key: String, label: &str, b: El, press: fn(&mut S, &str, bool)) -> El {
    let id = key.clone();
    let id2 = key.clone();
    let b = b
        .key(key.clone())
        .role("button")
        .label(label.to_owned())
        .cursor(rune::Cursor::Pointer)
        .focusable(true)
        .focus_ring(2.0, -2.0, colors().accent)
        .motion(fast())
        .on_key(move |s: &mut S, k: &KeyEvent, tx: &mut Tx| enter(s, k, tx, |s| press(s, &id, true)))
        .on_press(move |s: &mut S, _: &mut Tx| press(s, &id2, false));
    track::<S>(b, key)
}

/// The accent button (Ingest, Save): `px-2 py-0.5 rounded bg-accent/15 hover:bg-accent/25
/// text-accent font-medium text-ui-10.5`.
fn accent_button<S: ShellHost>(s: &S, key: String, word: &str, press: fn(&mut S, &str, bool)) -> El {
    let c = colors();
    let fill = if hot(s, &key) { c.accent.alpha(0.25) } else { c.accent.alpha(0.15) };
    let b = row()
        .px(tokens::rem(0.5))
        .py(tokens::rem(0.125))
        .radius(tokens::rem(0.25))
        .fill(fill)
        .child(text(word.to_owned()).font(body(UI105_MEDIUM)).color(c.accent).nowrap());
    button::<S>(key, word, b, press)
}

/// The press of a dock button: the part after the last `:` of the key is the proposal id.
fn arg(key: &str) -> &str {
    key.split_once(':').map_or("", |(_, id)| id)
}

fn set<S: ShellHost>(s: &mut S, key: &str, v: Value) {
    s.act(Action::Local(key.into(), v));
}

fn clear_hover<S: ShellHost>(s: &mut S) {
    set(s, HOVER, Value::Null);
}

fn ingest<S: ShellHost>(s: &mut S, _: &str, _: bool) {
    let Some(pages) = wiki_pages(s.shell().local(WIKI_PREPARED)).cloned() else { return };
    clear_hover(s);
    set(s, WIKI_PREPARED, Value::Null);
    let n = s.shell().local(INGEST_SEQ).and_then(Value::as_u64).unwrap_or(0) + 1;
    set(s, INGEST_SEQ, json!(n));
    let key = post_key(WIKI_INGEST, &n.to_string());
    inflight(s, &key, Value::Array(pages.clone()));
    s.act(Action::Post { path: key, body: json!({ "pages": pages }) });
}

fn dismiss_wiki<S: ShellHost>(s: &mut S, _: &str, _: bool) {
    clear_hover(s);
    set(s, WIKI_PREPARED, Value::Null);
}

fn inflight<S: ShellHost>(s: &mut S, path: &str, v: Value) {
    let mut map = s.shell().local(INFLIGHT).filter(|v| v.is_object()).cloned().unwrap_or_else(|| json!({}));
    map[path] = v;
    set(s, INFLIGHT, map);
}

/// Takes the proposal `id` off the list and records it as resolved.
fn resolve<S: ShellHost>(s: &mut S, id: &str) -> Option<Proposal> {
    let mut list = proposals(s);
    let i = list.iter().position(|p| p.id == id)?;
    let prop = list.remove(i);
    clear_hover(s);
    let session = s.shell().active.clone().unwrap_or_default();
    let resolved = resolved_with(s.shell().local(RESOLVED), &session, id, true);
    set(s, RESOLVED, resolved);
    set(s, MEMORY_PROPOSALS, proposals_json(&list));
    Some(prop)
}

fn save<S: ShellHost>(s: &mut S, key: &str, _: bool) {
    let Some(prop) = resolve(s, arg(key)) else { return };
    let key = post_key(prop.accept_path(), &prop.id);
    inflight(s, &key, prop.to_json());
    s.act(Action::Post { path: key, body: json!({ "id": prop.id }) });
}

fn skip<S: ShellHost>(s: &mut S, key: &str, _: bool) {
    let Some(prop) = resolve(s, arg(key)) else { return };
    let key = post_key(prop.dismiss_path(), &prop.id);
    inflight(s, &key, Value::Null);
    s.act(Action::Post { path: key, body: json!({ "id": prop.id }) });
}

/// `focusSettingsPage("advanced")` and `expandSkills()`. The overlay takes the focus as a key open
/// does, for a pointer press too: React moves the focus in code, and the React reference
/// (`dock-review`) shows the focus ring on the close button.
fn review_skills<S: ShellHost>(s: &mut S, _: &str, _: bool) {
    clear_hover(s);
    set(s, DISTILL_NOTICE, Value::Null);
    settings::focus_page(s, "advanced");
    set(s, EXPAND_SKILLS, Value::Bool(true));
}

fn dismiss_notice<S: ShellHost>(s: &mut S, _: &str, _: bool) {
    clear_hover(s);
    set(s, DISTILL_NOTICE, Value::Null);
}

/// The notices column, or none when no notice shows. `max-h-[25dvh] overflow-y-auto`.
/// `queue`: the prompt queue list (`crate::queue::view`), last in the list.
pub fn view<S: ShellHost>(s: &S, max_w: f32, queue: Option<El>) -> Option<El> {
    let shell = s.shell();
    let wiki = wiki_pages(shell.local(WIKI_PREPARED)).map(|p| wiki_row(s, p));
    let list = proposals(s);
    let cards = (!list.is_empty()).then(|| {
        col().key("dock-proposals").w_full().gap(tokens::rem(0.375)).mb(tokens::rem(0.5)).children(list.iter().map(|p| card(s, p)))
    });
    let distill = notice_text(shell.local(DISTILL_NOTICE)).map(|t| distill_row(s, t));
    if wiki.is_none() && cards.is_none() && distill.is_none() && queue.is_none() {
        return None;
    }
    let max_h = tokens::viewport().1 * 0.25;
    Some(
        col()
            .key("composer-context")
            .w_full()
            .max_w(max_w)
            .max_h(max_h)
            .scroll(rune::ScrollSpec::default())
            .children(wiki)
            .children(cards)
            .children(distill)
            .children(queue),
    )
}

/// `mb-2 px-2.5 py-1.5 rounded-lg bg-accent/5 border border-accent/20 gap-2 text-ui-11 text-txt/85`.
fn frame() -> El {
    let c = colors();
    row()
        .w_full()
        .px(tokens::rem(0.625) + 1.0)
        .py(tokens::rem(0.375) + 1.0)
        .gap(tokens::rem(0.5))
        .radius(tokens::rem(0.5))
        .fill(c.accent.alpha(0.05))
        .border(1.0, c.accent.alpha(0.2))
}

fn wiki_row<S: ShellHost>(s: &S, pages: &[Value]) -> El {
    let c = colors();
    let n = pages.len();
    let mut kinds: Vec<String> = Vec::new();
    for p in pages {
        // `p.kind` of each page, first seen first. A page with no kind gives "undefined" in
        // React's join; an empty word is closer to what a person wants and no state has one.
        let k = p["kind"].as_str().unwrap_or("").to_owned();
        if !kinds.contains(&k) {
            kinds.push(k);
        }
    }
    let lead = format!("Wiki: {n} structured page{} ready", if n == 1 { "" } else { "s" });
    let full = format!("{lead} ({})", kinds.join(", "));
    let words = text(full.clone()).color(c.txt.alpha(0.85)).spans(vec![rune::Span { color: Some(c.faint), ..rune::Span::new(lead.len(), full.len()) }]);
    let x_ink = if hot(s, "dock-wiki-dismiss") { c.muted } else { c.faint.alpha(0.6) };
    frame()
        .key("dock-wiki")
        .mb(tokens::rem(0.5))
        .center_y()
        .child(icon(&SHARE2, 11.0).color(c.accent))
        .child(words.font(body(UI11)).grow(1.0).min_w(0.0))
        .child(accent_button::<S>(s, "dock-wiki-ingest".into(), "Ingest", ingest::<S>))
        .child(button::<S>("dock-wiki-dismiss".into(), "dismiss", row().child(text("x").font(body(UI11)).color(x_ink)), dismiss_wiki::<S>))
}

fn card<S: ShellHost>(s: &S, p: &Proposal) -> El {
    let c = colors();
    let ask = match &p.refine {
        Some((kind, scope)) => format!("Save harness refine ({kind}/{scope})?"),
        None => "Save to durable memory?".into(),
    };
    // One inline text that wraps (the div has no `truncate`): the question, then the category in
    // `ml-1 text-muted`. A Rune span has no margin, so a space and a hair space stand for the 4 px.
    let lead = format!("{ask} \u{200a}");
    let full = format!("{lead}({})", p.category);
    let head = text(full.clone())
        .font(body(UI10))
        .color(c.faint)
        .spans(vec![rune::Span { color: Some(c.muted), ..rune::Span::new(lead.len(), full.len()) }])
        .w_full()
        .mb(tokens::rem(0.125));
    let quote = text(format!("\u{201c}{}\u{201d}", p.text)).font(body(UI11).italic()).color(c.txt.alpha(0.85)).nowrap().truncate().min_w(0.0);
    let skip_key = format!("dock-skip:{}", p.id);
    let skip_ink = if hot(s, &skip_key) { c.muted } else { c.faint };
    frame()
        .key(format!("dock-card:{}", p.id))
        .items_start()
        .child(el().mt(tokens::rem(0.125)).child(icon(&crate::BRAIN, 11.0).color(c.accent)))
        .child(col().grow(1.0).min_w(0.0).child(head).child(quote))
        .child(accent_button::<S>(s, format!("dock-save:{}", p.id), "Save", save::<S>))
        .child(button::<S>(
            skip_key,
            "Skip",
            row().px(tokens::rem(0.5)).py(tokens::rem(0.125)).radius(tokens::rem(0.25)).child(text("Skip").font(body(UI105)).color(skip_ink).nowrap()),
            skip::<S>,
        ))
}

/// `mb-2 px-1 flex items-center gap-2 text-ui-10.5 text-faint/80`.
fn distill_row<S: ShellHost>(s: &S, t: &str) -> El {
    let c = colors();
    let review = t.starts_with(SELF_LEARNING_PREFIX).then(|| {
        let on = hot(s, "dock-review");
        let ink = if on { c.txt } else { c.muted };
        const WORD: &str = "Review in Skills";
        let mut t = text(WORD).font(body(UI105)).color(ink).nowrap();
        // `hover:underline underline-offset-2`.
        if on {
            t = t.spans(vec![rune::Span { underline: Some(ink), ..rune::Span::new(0, WORD.len()) }]);
        }
        let b = row().child(t);
        button::<S>("dock-review".into(), "Review in Skills", b, review_skills::<S>)
    });
    let on = hot(s, "dock-notice-dismiss");
    let x = row()
        .padding(tokens::rem(0.125))
        .radius(tokens::rem(0.25))
        .fill(if on { c.panel2 } else { Color::TRANSPARENT })
        .child(icon(&X, 11.0).color(if on { c.muted } else { c.faint.alpha(0.6) }));
    row()
        .key("dock-distill")
        .w_full()
        .mb(tokens::rem(0.5))
        .px(tokens::rem(0.25))
        .gap(tokens::rem(0.5))
        .center_y()
        .child(text(t.to_owned()).font(body(UI105)).color(c.faint.alpha(0.8)).nowrap().truncate().grow(1.0).min_w(0.0))
        .children(review)
        .child(button::<S>("dock-notice-dismiss".into(), "Dismiss", x, dismiss_notice::<S>))
}
