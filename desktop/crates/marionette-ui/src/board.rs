//! The right board: the panels that the user opens beside the chat, in columns of stacked
//! cards. This is the model only. The `board` feature crate draws it.
//!
//! React sources (`~/Projects/marionette/webapp/src`): `components/RightPane.tsx` (state and
//! actions), `lib/boardColumns.ts`, `lib/boardColumnWidths.ts`, `lib/stackSplit.ts`,
//! `lib/railLayout.ts` and the board part of `App.tsx` (open state and widths).
//!
//! The board keeps its state in the React `localStorage` keys, with the same value text.
//! A preset of those keys gives the same board in the React app and in this client.
//!
//! Columns are in the React order: index 0 is the rightmost column.

use serde_json::{Value, json};
use std::collections::BTreeMap;

/// `localStorage`: key to value text.
pub type Storage = BTreeMap<String, String>;

pub const KEY_OPEN_CARDS: &str = "pmharness.board.openCards";
pub const KEY_COLUMNS: &str = "pmharness.board.columns.v1";
pub const KEY_LAYOUTS: &str = "pmharness.board.cardLayouts.v1";
pub const KEY_FRACTIONS: &str = "pmharness.board.stackFractions.v2";
pub const KEY_SPLITS_V1: &str = "pmharness.board.stackSplits.v1";
pub const KEY_TAB_ORDER: &str = "pmharness.tabOrder";
pub const KEY_SPLIT_STATE: &str = "pmharness.splitState";
pub const KEY_RIGHT_OPEN: &str = "pmharness.rightOpen";
pub const KEY_RIGHT_W: &str = "pmharness.rightW";
pub const KEY_LEFT_W: &str = "pmharness.left";
pub const KEY_LEFT_OPEN: &str = "pmharness.leftOpen";

/// The panels in `CANONICAL_ORDER`, without Settings (Settings opens an overlay, not a card):
/// the tab id and the `TAB_CONFIG` label.
pub const TABS: &[(&str, &str)] = &[
    ("state", "State"),
    ("swarm", "Jobs"),
    ("economics", "Economics"),
    ("files", "Files"),
    ("git", "Git"),
    ("worktrees", "Worktrees"),
    ("terminal", "Terminal"),
    ("processes", "Processes"),
    ("review", "Review"),
    ("checkpoints", "History"),
    ("browser", "Browser"),
];

/// `GRID_COLUMN_COUNT`, `MIN_CARD_COLUMN_SPAN`.
pub const GRID: f64 = 12.0;
pub const MIN_SPAN: f64 = 1.0;
/// `MIN_STACK_FRACTION`, `STACK_SPLIT_STEP`.
pub const MIN_STACK_FRACTION: f64 = 0.1;
pub const STACK_STEP: f64 = 0.05;
/// `MIN_MULTI_COLUMN_BOARD_PX`: the board width that a new column asks for.
pub const MIN_MULTI_COLUMN_BOARD_PX: f32 = 420.0;
/// `NEW_COLUMN_DROP_LABEL`.
pub const NEW_COLUMN_LABEL: &str = "Drop to open a column";
/// `@container (max-width: 279px)`: under this width the stacks go into one column.
pub const NARROW_PX: f32 = 279.0;

/// `railLayout.ts`.
pub const MIN_CENTER_W: f32 = 360.0;
pub const LEFT_MIN_W: f32 = 180.0;
pub const LEFT_MAX_W: f32 = 420.0;
pub const RIGHT_MIN_W: f32 = 320.0;
pub const RIGHT_COMPACT_MIN_W: f32 = 220.0;
pub const RAIL_GUTTER_W: f32 = 6.0;

/// The label of a tab id.
pub fn label(tab: &str) -> &'static str {
    TABS.iter().find(|(id, _)| *id == tab).map_or("Panel", |(_, l)| l)
}

fn is_tab(tab: &str) -> bool {
    TABS.iter().any(|(id, _)| *id == tab)
}

/// `CardLayout`.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Layout {
    pub span: f64,
    pub customized: bool,
}

/// A change to the board. The app applies it with [`Board::apply`].
#[derive(Clone, Debug, PartialEq)]
pub enum BoardOp {
    /// `openRightTo(tab)` for a panel: show the board and add the card.
    Open(String),
    /// The panel bar "Show panels": `openRightTo(lastRightTab())`.
    Expand,
    /// The panel bar "Hide panels".
    Collapse,
    /// The status bar toggle (`toggleRight`).
    Toggle,
    /// The close button of a card (`removeCard`).
    Remove(String),
    /// A card dropped on another card (`handleDrop`).
    DropOn { source: String, target: String },
    /// A card dropped on "Drop to open a column" (`handleDropNewColumn`).
    DropNewColumn(String),
    /// Alt+ArrowUp or Alt+ArrowDown on a drag handle.
    Reorder { tab: String, up: bool },
    /// A column handle drag or key (`setGroupColumnSpan`). `durable` writes storage.
    Span { group: usize, span: f64, durable: bool },
    /// A stack handle drag or key (`setStackFractionsForKey`).
    Fractions { key: String, fractions: Vec<f64>, durable: bool },
    /// The drag of the shell resizer between the chat and the board: the new right width.
    Width(f32),
    /// The drag of the shell resizer between the rail and the chat: the new left and right
    /// widths (React `setLeftW(next.leftW); setRightW(next.rightW)`).
    Widths { left: f32, right: f32 },
    /// The card that a drag carries (`draggedTab`), or none when the drag ends.
    Dragged(Option<String>),
    /// Show or hide the left rail (`setLeftOpen((v) => !v)`: Cmd/Ctrl+B, the rail collapse
    /// button, the status bar toggle).
    ToggleRail,
}

#[derive(Clone, Debug)]
pub struct Board {
    /// `rightOpen`.
    pub open: bool,
    /// `rightW`: the stored (preferred) board width.
    pub width: f32,
    /// `leftW`, `leftOpen`: the rail width, for the width clamp.
    pub left_w: f32,
    pub left_open: bool,
    /// `tabOrder`.
    pub order: Vec<String>,
    /// `openCards`.
    pub open_cards: Vec<String>,
    /// `columns`. Index 0 is the rightmost column.
    pub columns: Vec<Vec<String>>,
    /// `cardLayouts`.
    pub layouts: BTreeMap<String, Layout>,
    /// `stackFractions`, keyed by `stackPairKey`.
    pub fractions: BTreeMap<String, Vec<f64>>,
    /// `preferredResizeGroupRef`.
    pub preferred: Option<usize>,
    /// `draggedTab`.
    pub dragged: Option<String>,
    /// `prevBoardWidthRef`: the board width at the last layout, 0 while the board is hidden.
    pub measured: f32,
    /// `lastRightTab()`.
    pub last_tab: String,
    /// True when a change must go to storage.
    pub dirty: bool,
}

impl Default for Board {
    fn default() -> Self {
        Self::from_storage(&Storage::new())
    }
}

fn parse(storage: &Storage, key: &str) -> Option<Value> {
    serde_json::from_str(storage.get(key)?).ok()
}

/// `readTabList`.
fn tab_list(storage: &Storage, key: &str) -> Option<Vec<String>> {
    match parse(storage, key)? {
        Value::Array(a) => Some(a.into_iter().filter_map(|v| v.as_str().map(str::to_owned)).collect()),
        _ => None,
    }
}

/// `readLegacyOpenCards`.
fn legacy_open_cards(storage: &Storage) -> Vec<String> {
    let Some(v) = parse(storage, KEY_SPLIT_STATE).filter(Value::is_object) else {
        return Vec::new();
    };
    let mut tabs = vec![v.get("primaryTab").cloned()];
    if v.get("isSplit").is_some_and(truthy) {
        tabs.push(v.get("secondaryTab").cloned());
    }
    tabs.into_iter()
        .filter_map(|t| t.and_then(|t| t.as_str().map(str::to_owned)))
        .map(|t| if t == "mcp" { "state".to_owned() } else { t })
        .filter(|t| is_tab(t))
        .collect()
}

fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|f| f != 0.0 && !f.is_nan()),
        Value::String(s) => !s.is_empty(),
        _ => true,
    }
}

fn dedupe_tabs(list: impl IntoIterator<Item = String>) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    for t in list {
        let t = if t == "mcp" { "state".to_owned() } else { t };
        if is_tab(&t) && !out.contains(&t) {
            out.push(t);
        }
    }
    out
}

/// `readInitialOpenCards`.
fn initial_open_cards(storage: &Storage) -> Vec<String> {
    let legacy = legacy_open_cards(storage);
    let cards = tab_list(storage, KEY_OPEN_CARDS).unwrap_or(legacy);
    dedupe_tabs(cards)
}

/// `hasStoredRightPaneCards` (`App.tsx`).
fn has_stored_cards(storage: &Storage) -> bool {
    if let Some(Value::Array(cards)) = parse(storage, KEY_OPEN_CARDS) {
        return cards.iter().any(|t| t.as_str().is_some_and(|t| t != "settings"));
    }
    parse(storage, KEY_SPLIT_STATE)
        .and_then(|v| v.get("primaryTab").and_then(Value::as_str).map(|t| t != "settings"))
        .unwrap_or(false)
}

/// `lastRightTab` (`App.tsx`).
fn last_right_tab(storage: &Storage) -> String {
    parse(storage, KEY_SPLIT_STATE)
        .and_then(|v| v.get("primaryTab").and_then(Value::as_str).map(str::to_owned))
        .filter(|t| !t.is_empty() && t != "settings" && t != "mcp")
        .unwrap_or_else(|| "state".to_owned())
}

/// `num` (`App.tsx`): a finite value over 0, else the default.
fn num(storage: &Storage, key: &str, default: f32) -> f32 {
    let v = storage.get(key).map_or(0.0, |s| js_number(s));
    if v.is_finite() && v > 0.0 { v as f32 } else { default }
}

/// `Number(text)` for the plain decimal forms that the app writes. Other text is NaN.
fn js_number(s: &str) -> f64 {
    let t = s.trim();
    if t.is_empty() {
        return 0.0;
    }
    t.parse::<f64>().unwrap_or(f64::NAN)
}

/// `bool` (`App.tsx`).
fn flag(storage: &Storage, key: &str, default: bool) -> bool {
    storage.get(key).map_or(default, |v| v == "1")
}

/// `readCardLayouts`.
fn read_layouts(storage: &Storage) -> BTreeMap<String, Layout> {
    let mut out = BTreeMap::new();
    let Some(Value::Object(raw)) = parse(storage, KEY_LAYOUTS) else {
        return out;
    };
    for (tab, value) in raw {
        if !(is_tab(&tab) || tab == "settings") || !value.is_object() {
            continue;
        }
        let span = value.get("columnSpan").map_or(f64::NAN, js_value_number);
        if !span.is_finite() {
            continue;
        }
        out.insert(tab, Layout { span: clamp_span(span, GRID), customized: value.get("customized") == Some(&Value::Bool(true)) });
    }
    out
}

/// `Number(value)` for a JSON value.
fn js_value_number(v: &Value) -> f64 {
    match v {
        Value::Number(n) => n.as_f64().unwrap_or(f64::NAN),
        Value::String(s) => js_number(s),
        Value::Bool(b) => f64::from(u8::from(*b)),
        Value::Null => 0.0,
        _ => f64::NAN,
    }
}

/// `readStackFractions`: the v2 record, then the v1 splits for keys that v2 does not have.
fn read_fractions(storage: &Storage) -> BTreeMap<String, Vec<f64>> {
    let mut out = BTreeMap::new();
    if let Some(Value::Object(raw)) = parse(storage, KEY_FRACTIONS) {
        for (key, value) in raw {
            let Value::Array(items) = value else { continue };
            let nums: Vec<f64> = items.iter().map(js_value_number).filter(|v| v.is_finite()).collect();
            if nums.len() >= 2 {
                let n = nums.len();
                out.insert(key, normalize_fractions(&nums, n));
            }
        }
    }
    if let Some(Value::Object(raw)) = parse(storage, KEY_SPLITS_V1) {
        for (key, value) in raw {
            if out.contains_key(&key) || !key.contains('|') {
                continue;
            }
            let split = clamp_stack_split(js_value_number(&value));
            out.insert(key, vec![split, 1.0 - split]);
        }
    }
    out
}

/// `readBoardColumns`.
fn read_columns(storage: &Storage, open: &[String]) -> Vec<Vec<String>> {
    match parse(storage, KEY_COLUMNS) {
        Some(Value::Array(raw)) => {
            let parsed: Vec<Vec<String>> = raw
                .iter()
                .filter_map(Value::as_array)
                .map(|col| col.iter().filter_map(Value::as_str).filter(|t| is_tab(t)).map(str::to_owned).collect())
                .collect();
            reconcile_columns(open, &parsed)
        }
        _ => default_columns(open),
    }
}

impl Board {
    /// The board as the React app reads it at start.
    pub fn from_storage(storage: &Storage) -> Self {
        let open_cards = initial_open_cards(storage);
        let valid = TABS.iter().map(|(id, _)| (*id).to_owned());
        let order = dedupe_tabs(
            tab_list(storage, KEY_TAB_ORDER)
                .unwrap_or_default()
                .into_iter()
                .chain(legacy_open_cards(storage))
                .chain(valid),
        );
        let columns = read_columns(storage, &open_cards);
        let mut board = Self {
            open: flag(storage, KEY_RIGHT_OPEN, false) && has_stored_cards(storage),
            width: num(storage, KEY_RIGHT_W, 520.0),
            left_w: num(storage, KEY_LEFT_W, 248.0),
            left_open: flag(storage, KEY_LEFT_OPEN, true),
            order,
            open_cards,
            columns,
            layouts: read_layouts(storage),
            fractions: read_fractions(storage),
            preferred: None,
            dragged: None,
            measured: 0.0,
            last_tab: last_right_tab(storage),
            dirty: false,
        };
        // React writes the open cards at start when the key is absent.
        if tab_list(storage, KEY_OPEN_CARDS).is_none() {
            board.dirty = true;
        }
        board
    }

    /// The board keys with the value text that React writes.
    pub fn to_storage(&self, storage: &mut Storage) {
        let text = |v: Value| v.to_string();
        storage.insert(KEY_RIGHT_OPEN.into(), if self.open { "1" } else { "0" }.into());
        storage.insert(KEY_LEFT_OPEN.into(), if self.left_open { "1" } else { "0" }.into());
        storage.insert(KEY_RIGHT_W.into(), js_num_text(f64::from(self.width)));
        storage.insert(KEY_LEFT_W.into(), js_num_text(f64::from(self.left_w)));
        storage.insert(KEY_TAB_ORDER.into(), text(json!(self.order)));
        storage.insert(KEY_OPEN_CARDS.into(), text(json!(self.open_cards)));
        storage.insert(KEY_COLUMNS.into(), text(json!(self.columns)));
        let layouts: serde_json::Map<String, Value> = self
            .layouts
            .iter()
            .map(|(k, l)| (k.clone(), json!({ "columnSpan": js_num_value(l.span), "customized": l.customized })))
            .collect();
        storage.insert(KEY_LAYOUTS.into(), text(Value::Object(layouts)));
        let fractions: serde_json::Map<String, Value> = self
            .fractions
            .iter()
            .map(|(k, v)| (k.clone(), Value::Array(v.iter().map(|f| js_num_value(*f)).collect())))
            .collect();
        storage.insert(KEY_FRACTIONS.into(), text(Value::Object(fractions)));
    }

    /// The columns with at least one card (`cardStacks`). Index 0 is the rightmost.
    pub fn stacks(&self) -> Vec<&Vec<String>> {
        self.columns.iter().filter(|c| !c.is_empty()).collect()
    }

    /// `cardColumnSpan` for a board of `groups` columns.
    fn card_span(&self, tab: &str, groups: usize) -> f64 {
        let fallback = default_span(groups);
        clamp_span(self.layouts.get(tab).map_or(fallback, |l| l.span), fallback)
    }

    /// The span that each column asks for before normalization.
    fn requested_spans(&self) -> Vec<f64> {
        let stacks = self.stacks();
        let n = stacks.len();
        stacks.iter().map(|g| g.iter().map(|t| self.card_span(t, n)).fold(f64::MIN, f64::max)).collect()
    }

    /// The span of each column (`buildCardPlacements`, `normalizeGroupWidths`).
    pub fn group_spans(&self) -> Vec<f64> {
        normalize_group_widths(&self.requested_spans(), self.preferred)
    }

    /// The width of each column in px, in the React order, for a board `board_w` px wide
    /// (`columnTrackTemplate`). The leftmost column takes what the others leave.
    pub fn column_widths(&self, board_w: f32) -> Vec<f32> {
        let spans = self.group_spans();
        if spans.len() <= 1 {
            return vec![board_w; spans.len()];
        }
        let total: f64 = spans.iter().sum::<f64>();
        let total = if total == 0.0 { 1.0 } else { total };
        let leftmost = spans.len() - 1;
        let mut out: Vec<f32> = spans.iter().map(|s| (s / total * f64::from(board_w)) as f32).collect();
        let others: f32 = out[..leftmost].iter().sum();
        out[leftmost] = (board_w - others).max(0.0);
        out
    }

    /// The row fractions of one stack.
    pub fn stack_fractions(&self, stack: &[String]) -> Vec<f64> {
        let key = stack_key(stack);
        let n = stack.len();
        normalize_fractions(self.fractions.get(&key).map_or(&equal_fractions(n)[..], |v| &v[..]), n)
    }

    /// Is the card of `tab` on the board, and the board open?
    pub fn shows(&self, tab: &str) -> bool {
        self.open && self.columns.iter().flatten().any(|t| t == tab)
    }

    /// The board and rail widths that the window shows (`reclampRailWidths`).
    pub fn displayed(&self, window_w: f32) -> (f32, f32) {
        rail_widths(self.left_w, self.width, self.left_open, self.open, window_w)
    }

    /// Applies one change. Returns true when the board changed.
    pub fn apply(&mut self, op: BoardOp) -> bool {
        match op {
            BoardOp::Open(tab) => {
                self.open = true;
                self.add_card(&tab);
            }
            BoardOp::Expand => {
                self.open = true;
                let tab = self.last_tab.clone();
                self.add_card(&tab);
            }
            BoardOp::Collapse => self.open = false,
            BoardOp::Toggle => {
                if self.open {
                    self.open = false;
                } else {
                    self.open = true;
                    if !self.open_cards.iter().any(|t| t != "settings") {
                        let tab = self.last_tab.clone();
                        self.add_card(&tab);
                    }
                }
            }
            BoardOp::Remove(tab) => {
                let next: Vec<String> = self.open_cards.iter().filter(|t| **t != tab).cloned().collect();
                self.persist(next, None);
            }
            BoardOp::DropOn { source, target } => {
                self.dragged = None;
                if source == target {
                    return true;
                }
                let Some(col) = self.columns.iter().position(|c| c.contains(&target)) else {
                    return true;
                };
                let at = self.columns[col].iter().position(|t| *t == target).unwrap_or(0);
                // A column that holds only the card goes away, and the columns after it move by one.
                let col = col - usize::from(self.columns[..col].iter().any(|c| c.iter().all(|t| *t == source)));
                let cols = move_card_into_column(&self.columns, &source, col, at);
                self.persist(flatten(&cols), Some(cols));
            }
            BoardOp::DropNewColumn(source) => {
                self.dragged = None;
                if !can_open_left_column(&self.columns, &source) {
                    return true;
                }
                let cols = extract_card_to_left_column(&self.columns, &source);
                self.persist(flatten(&cols), Some(cols));
                self.width = self.width.max(MIN_MULTI_COLUMN_BOARD_PX);
            }
            BoardOp::Reorder { tab, up } => {
                let Some(ci) = self.columns.iter().position(|c| c.contains(&tab)) else {
                    return false;
                };
                let col = &self.columns[ci];
                let Some(i) = col.iter().position(|t| *t == tab) else { return false };
                let j = if up { i.checked_sub(1) } else { Some(i + 1).filter(|j| *j < col.len()) };
                let Some(j) = j else { return false };
                let mut next = self.columns.clone();
                let card = next[ci].remove(i);
                next[ci].insert(j, card);
                self.persist(flatten(&next), Some(next));
            }
            BoardOp::Span { group, span, durable } => return self.set_group_span(group, span, durable),
            BoardOp::Fractions { key, fractions, durable } => {
                let n = fractions.len();
                let normalized = normalize_fractions(&fractions, n);
                let current = self.fractions.get(&key).cloned().unwrap_or_else(|| equal_fractions(n));
                if !durable && normalized == current {
                    return false;
                }
                self.fractions.insert(key, normalized);
                self.dirty |= durable;
            }
            BoardOp::Width(w) => {
                self.width = w;
            }
            BoardOp::Widths { left, right } => {
                self.left_w = left;
                self.width = right;
            }
            BoardOp::Dragged(tab) => {
                self.dragged = tab;
                return true;
            }
            BoardOp::ToggleRail => self.left_open = !self.left_open,
        }
        self.dirty = true;
        true
    }

    /// `addCard`.
    fn add_card(&mut self, tab: &str) {
        if !is_tab(tab) {
            return;
        }
        let mut next = self.open_cards.clone();
        if !next.iter().any(|t| t == tab) {
            next.push(tab.to_owned());
        }
        self.persist(next, None);
    }

    /// `persistBoard`. An empty board closes (`onEmpty`).
    fn persist(&mut self, next_open: Vec<String>, next_columns: Option<Vec<Vec<String>>>) {
        self.preferred = None;
        let cols = reconcile_columns(&next_open, next_columns.as_ref().unwrap_or(&self.columns));
        self.open_cards = flatten(&cols);
        self.columns = cols;
        if self.open_cards.is_empty() {
            self.open = false;
        }
        self.dirty = true;
    }

    /// `setGroupColumnSpan`.
    fn set_group_span(&mut self, group: usize, span: f64, durable: bool) -> bool {
        let n = self.stacks().len();
        if !show_column_handle(group, n) {
            return false;
        }
        // The spans that show: the stored ones can add up to less than the grid.
        let current = self.group_spans();
        let next = pairwise_resize(&current, group, span);
        if !durable && next == current {
            return false;
        }
        self.preferred = Some(group);
        let groups: Vec<Vec<String>> = self.stacks().into_iter().cloned().collect();
        for (i, g) in groups.iter().enumerate() {
            for tab in g {
                self.layouts.insert(tab.clone(), Layout { span: next[i], customized: true });
            }
        }
        self.dirty |= durable;
        true
    }

    /// The board width after a layout (`applyWidth` in the `ResizeObserver` effect): a change
    /// of the shell width keeps the pixel width of each column except the leftmost
    /// (`absorbShellResize`). `None` while the board is hidden. Returns true when spans changed.
    pub fn observe(&mut self, width: Option<f32>) -> bool {
        let Some(next) = width else {
            self.measured = 0.0;
            return false;
        };
        let prev = self.measured;
        self.measured = next;
        if !(prev > 0.0 && next > 0.0) || (prev - next).abs() < 0.5 {
            return false;
        }
        let groups: Vec<Vec<String>> = self.stacks().into_iter().cloned().collect();
        if groups.len() <= 1 {
            return false;
        }
        let absorbed = absorb_shell_resize(&self.group_spans(), f64::from(prev), f64::from(next));
        for (i, g) in groups.iter().enumerate() {
            for tab in g {
                self.layouts.insert(tab.clone(), Layout { span: absorbed[i], customized: true });
            }
        }
        // React writes these after the shell settles. The next durable change writes them too.
        self.dirty = true;
        true
    }

    /// The panels that the Add panel menu offers (`addablePanels` in `RightDock.tsx`): the
    /// stored tab order first, without open cards.
    pub fn addable(&self, menu: &[&'static str]) -> Vec<&'static str> {
        let mut order: Vec<&str> = Vec::new();
        for t in self.order.iter().map(String::as_str).chain(menu.iter().copied()) {
            if !order.contains(&t) {
                order.push(t);
            }
        }
        order
            .into_iter()
            .filter(|t| *t != "settings" && !self.open_cards.iter().any(|c| c == t))
            .filter_map(|t| menu.iter().find(|m| **m == t).copied())
            .collect()
    }
}

/// JSON number text as JavaScript writes it (`String(n)`, `JSON.stringify`): no ".0" for a
/// whole number.
fn js_num_text(n: f64) -> String {
    js_num_value(n).to_string()
}

fn js_num_value(n: f64) -> Value {
    if n.fract() == 0.0 && n.abs() < 9.0e15 { json!(n as i64) } else { json!(n) }
}

/// `stackPairKey`.
pub fn stack_key(tabs: &[String]) -> String {
    tabs.iter().filter(|t| !t.is_empty()).cloned().collect::<Vec<_>>().join("|")
}

/// `defaultColumns`.
pub fn default_columns(open: &[String]) -> Vec<Vec<String>> {
    if open.is_empty() { Vec::new() } else { vec![open.to_vec()] }
}

pub fn flatten(columns: &[Vec<String>]) -> Vec<String> {
    columns.iter().flatten().cloned().collect()
}

/// `reconcileColumns`.
pub fn reconcile_columns(open: &[String], columns: &[Vec<String>]) -> Vec<Vec<String>> {
    let mut seen: Vec<&String> = Vec::new();
    let mut next: Vec<Vec<String>> = Vec::new();
    for col in columns {
        let mut kept = Vec::new();
        for tab in col {
            if open.contains(tab) && !seen.contains(&tab) {
                seen.push(tab);
                kept.push(tab.clone());
            }
        }
        if !kept.is_empty() {
            next.push(kept);
        }
    }
    let missing: Vec<String> = open.iter().filter(|t| !seen.contains(t)).cloned().collect();
    if missing.is_empty() {
        return next;
    }
    if next.is_empty() {
        return vec![missing];
    }
    next[0].extend(missing);
    next
}

/// `moveCardIntoColumn`.
pub fn move_card_into_column(columns: &[Vec<String>], card: &str, dest_col: usize, dest_index: usize) -> Vec<Vec<String>> {
    let mut stripped: Vec<Vec<String>> = columns
        .iter()
        .map(|c| c.iter().filter(|t| *t != card).cloned().collect::<Vec<_>>())
        .filter(|c| !c.is_empty())
        .collect();
    if stripped.is_empty() {
        return vec![vec![card.to_owned()]];
    }
    let target = dest_col.min(stripped.len());
    if target == stripped.len() {
        stripped.push(vec![card.to_owned()]);
        return stripped;
    }
    let at = dest_index.min(stripped[target].len());
    stripped[target].insert(at, card.to_owned());
    stripped
}

/// `extractCardToLeftColumn`.
pub fn extract_card_to_left_column(columns: &[Vec<String>], card: &str) -> Vec<Vec<String>> {
    let mut stripped: Vec<Vec<String>> = columns
        .iter()
        .map(|c| c.iter().filter(|t| *t != card).cloned().collect::<Vec<_>>())
        .filter(|c| !c.is_empty())
        .collect();
    stripped.push(vec![card.to_owned()]);
    stripped
}

/// `canOpenLeftColumn`.
pub fn can_open_left_column(columns: &[Vec<String>], card: &str) -> bool {
    columns.iter().find(|c| c.iter().any(|t| t == card)).is_some_and(|c| c.len() > 1)
}

/// `minGroupWidth`.
pub fn min_group_width(groups: usize) -> f64 {
    if groups <= 4 { 2.0 } else { 1.0 }
}

/// `clampCardColumnSpan`.
pub fn clamp_span(value: f64, fallback: f64) -> f64 {
    if !value.is_finite() {
        return fallback;
    }
    value.min(GRID).max(MIN_SPAN)
}

/// `defaultCardColumnSpan`.
pub fn default_span(groups: usize) -> f64 {
    (GRID / groups.max(1) as f64).floor().max(MIN_SPAN)
}

/// `showColumnResizeHandle`: on every column except the leftmost.
pub fn show_column_handle(group: usize, groups: usize) -> bool {
    groups > 1 && group < groups - 1
}

/// `columnSpanFromPointerDelta`. A move left makes the column wider.
pub fn span_from_pointer(start_span: f64, dx: f64, board_w: f64) -> f64 {
    if !board_w.is_finite() || board_w <= 0.0 {
        return start_span;
    }
    start_span - dx / (board_w / GRID)
}

/// `normalizeGroupWidths`.
pub fn normalize_group_widths(requested: &[f64], preferred: Option<usize>) -> Vec<f64> {
    if requested.is_empty() {
        return Vec::new();
    }
    let n = requested.len();
    let min = min_group_width(n);
    let mut widths: Vec<f64> = requested.iter().map(|w| w.min(GRID).max(min)).collect();
    let total: f64 = widths.iter().sum();
    if total <= GRID {
        let mut remaining = GRID - total;
        let mut order: Vec<usize> = (0..n).collect();
        order.sort_by_key(|i| (Some(*i) != preferred, *i));
        let mut cursor = 0;
        while remaining >= 1.0 {
            widths[order[cursor % n]] += 1.0;
            remaining -= 1.0;
            cursor += 1;
        }
        return widths;
    }
    let primary = match preferred {
        Some(p) if p < n => p,
        // `widths.indexOf(Math.max(...widths))`: the first maximum.
        _ => {
            let max = widths.iter().copied().fold(f64::MIN, f64::max);
            widths.iter().position(|w| *w == max).unwrap_or(0)
        }
    };
    let primary_w = widths[primary].min(GRID - min * (n as f64 - 1.0));
    let mut out = vec![min; n];
    out[primary] = primary_w;
    let mut remaining = GRID - primary_w - min * (n as f64 - 1.0);
    let mut secondary: Vec<usize> = (0..n).filter(|i| *i != primary).collect();
    // A stable sort, larger first, as `Array.prototype.sort` with `b - a`.
    secondary.sort_by(|a, b| widths[*b].partial_cmp(&widths[*a]).unwrap_or(std::cmp::Ordering::Equal));
    for i in secondary {
        if remaining <= 0.0 {
            break;
        }
        let extra = (widths[i] - min).max(0.0).min(remaining);
        out[i] += extra;
        remaining -= extra;
    }
    out
}

/// `applyPairwiseColumnResize`: the column and its left neighbor share their total.
pub fn pairwise_resize(widths: &[f64], group: usize, span: f64) -> Vec<f64> {
    let n = widths.len();
    if n <= 1 || group + 1 >= n {
        return widths.to_vec();
    }
    let min = min_group_width(n);
    let current: Vec<f64> = widths.iter().map(|w| w.min(GRID).max(min)).collect();
    let pair = current[group] + current[group + 1];
    let span = if span.is_finite() { span } else { current[group] };
    let primary = span.min(pair - min).max(min);
    let mut next = current;
    next[group] = primary;
    next[group + 1] = pair - primary;
    next
}

/// `absorbShellResize`: a new board width keeps the px width of every column except the
/// leftmost, down to the minimum.
pub fn absorb_shell_resize(widths: &[f64], old_w: f64, new_w: f64) -> Vec<f64> {
    if widths.len() <= 1 || !(old_w > 0.0 && new_w > 0.0) || old_w == new_w {
        return widths.to_vec();
    }
    let min = min_group_width(widths.len());
    let total: f64 = widths.iter().sum();
    let total = if total == 0.0 { 1.0 } else { total };
    let mut px: Vec<f64> = widths.iter().map(|w| w / total * old_w).collect();
    let leftmost = widths.len() - 1;
    let min_px = min / GRID * new_w;
    let locked: f64 = px[..leftmost].iter().sum();
    let mut left_px = new_w - locked;
    if left_px < min_px {
        let mut remaining = min_px - left_px;
        left_px = min_px;
        for i in (0..leftmost).rev() {
            if remaining <= 0.0 {
                break;
            }
            let take = (px[i] - min_px).max(0.0).min(remaining);
            px[i] -= take;
            remaining -= take;
        }
    }
    px[leftmost] = left_px;
    let others: Vec<f64> = px[..leftmost].iter().map(|v| v / new_w * GRID).collect();
    let sum: f64 = others.iter().sum();
    let mut out = others;
    out.push(GRID - sum);
    out
}

/// `clampStackSplit`.
pub fn clamp_stack_split(v: f64) -> f64 {
    if !v.is_finite() { 0.5 } else { v.max(0.1).min(0.9) }
}

/// `equalFractions`.
pub fn equal_fractions(n: usize) -> Vec<f64> {
    match n {
        0 => Vec::new(),
        1 => vec![1.0],
        n => vec![1.0 / n as f64; n],
    }
}

/// `normalizeFractions`.
pub fn normalize_fractions(values: &[f64], n: usize) -> Vec<f64> {
    match n {
        0 => return Vec::new(),
        1 => return vec![1.0],
        _ => {}
    }
    let min = MIN_STACK_FRACTION.min(1.0 / n as f64);
    let mut raw: Vec<f64> = values.iter().take(n).copied().collect();
    while raw.len() < n {
        raw.push(1.0 / n as f64);
    }
    let clamped: Vec<f64> = raw.iter().map(|v| if v.is_finite() { v.max(min) } else { 1.0 / n as f64 }).collect();
    let sum: f64 = clamped.iter().sum();
    let sum = if sum == 0.0 { 1.0 } else { sum };
    clamped.iter().map(|v| v / sum).collect()
}

/// The grow weight of each stack row, in percent, at least 1. React (`stackRowTemplateN`) rounds it
/// to a whole percent, so a divider moves in jumps of 1% of the column (9 px in a 900 px window).
/// Here the divider follows the pointer (owner change 2026-12-22).
pub fn row_weights(fractions: &[f64]) -> Vec<f32> {
    normalize_fractions(fractions, fractions.len()).iter().map(|v| ((v * 100.0).max(1.0)) as f32).collect()
}

/// `fractionsFromBoundaryDrag`.
pub fn fractions_from_drag(fractions: &[f64], boundary: usize, dy: f64, stack_h: f64) -> Vec<f64> {
    let mut next = normalize_fractions(fractions, fractions.len());
    if boundary + 1 >= next.len() || !stack_h.is_finite() || stack_h <= 0.0 {
        return next;
    }
    let min = MIN_STACK_FRACTION.min(1.0 / next.len() as f64);
    let pair = next[boundary] + next[boundary + 1];
    let top = (next[boundary] + dy / stack_h).min(pair - min).max(min);
    next[boundary] = top;
    next[boundary + 1] = pair - top;
    let n = next.len();
    normalize_fractions(&next, n)
}

/// `fractionsFromKey`: ArrowUp or ArrowDown moves the boundary by one step.
pub fn fractions_from_key(fractions: &[f64], boundary: usize, down: bool) -> Vec<f64> {
    let dy = if down { 1.0 } else { -1.0 } * STACK_STEP * 400.0;
    fractions_from_drag(fractions, boundary, dy, 400.0)
}

/// `layoutChrome` + `reclampRailWidths`: the rail and board widths for a window `inner` px
/// wide. The right board gives way first.
pub fn rail_widths(left_w: f32, right_w: f32, left_open: bool, right_open: bool, inner: f32) -> (f32, f32) {
    let clamp = |n: f32, lo: f32, hi: f32| n.min(hi).max(lo);
    let gutters = f32::from(u8::from(left_open) + u8::from(right_open));
    let available = (inner - (2.0 + gutters * RAIL_GUTTER_W)).max(0.0);
    let pref_left = if left_open { clamp(left_w, LEFT_MIN_W, LEFT_MAX_W) } else { 0.0 };
    let pref_right = if right_open { right_w.max(RIGHT_MIN_W) } else { 0.0 };
    let required = if left_open { LEFT_MIN_W } else { 0.0 } + if right_open { RIGHT_MIN_W } else { 0.0 };
    let center = MIN_CENTER_W.min((available - required).max(0.0));
    let budget = (available - center).max(0.0);
    match (left_open, right_open) {
        (false, false) => (left_w, right_w),
        (true, true) => {
            let right_min = RIGHT_MIN_W.min(RIGHT_COMPACT_MIN_W).min(budget);
            let left_min = LEFT_MIN_W.min((budget - right_min).max(0.0));
            let left_max = LEFT_MAX_W.min(left_min.max(budget - right_min));
            let left = clamp(pref_left, left_min, left_max);
            let right = clamp(pref_right, right_min, right_min.max(budget - left));
            (left, right)
        }
        (true, false) => {
            let left_min = LEFT_MIN_W.min(budget);
            (clamp(pref_left, left_min, LEFT_MAX_W.min(budget)), right_w)
        }
        (false, true) => {
            let right_min = RIGHT_MIN_W.min(budget);
            (left_w, clamp(pref_right, right_min, budget))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|t| (*t).to_owned()).collect()
    }

    #[test]
    fn rail_widths_match_react_at_the_parity_sizes() {
        assert_eq!(rail_widths(248.0, 520.0, true, true, 1280.0), (248.0, 520.0));
        assert_eq!(rail_widths(248.0, 520.0, true, true, 1024.0), (248.0, 402.0));
        assert_eq!(rail_widths(248.0, 520.0, true, true, 1680.0), (248.0, 520.0));
    }

    #[test]
    fn reconcile_keeps_order_and_appends_missing_to_the_rightmost_column() {
        let cols = reconcile_columns(&s(&["a", "b", "c"]), &[s(&["b"]), s(&["a", "x"])]);
        assert_eq!(cols, vec![s(&["b", "c"]), s(&["a"])]);
    }

    #[test]
    fn two_columns_split_the_grid_evenly() {
        let mut b = Board::default();
        b.columns = vec![s(&["swarm"]), s(&["economics"])];
        b.open_cards = flatten(&b.columns);
        assert_eq!(b.group_spans(), vec![6.0, 6.0]);
        assert_eq!(b.column_widths(520.0), vec![260.0, 260.0]);
    }

    #[test]
    fn a_card_that_leaves_its_own_column_lands_on_the_target() {
        let drop = |cols: &[&[&str]], source: &str, target: &str| {
            let mut b = Board::default();
            b.columns = cols.iter().map(|c| s(c)).collect();
            b.open_cards = flatten(&b.columns);
            b.apply(BoardOp::DropOn { source: source.into(), target: target.into() });
            b.columns
        };
        assert_eq!(drop(&[&["swarm"], &["files"]], "swarm", "files"), vec![s(&["swarm", "files"])]);
        assert_eq!(drop(&[&["swarm"], &["files"], &["git"]], "swarm", "files"), vec![s(&["swarm", "files"]), s(&["git"])]);
    }

    /// The stored spans can add up to less than the grid. The board shows them wider.
    #[test]
    fn a_press_on_a_divider_moves_no_column() {
        let mut b = Board::default();
        b.columns = vec![s(&["swarm"]), s(&["files"])];
        b.open_cards = flatten(&b.columns);
        for tab in ["swarm", "files"] {
            b.layouts.insert(tab.into(), Layout { span: 4.0, customized: true });
        }
        let shown = b.group_spans();
        b.apply(BoardOp::Span { group: 0, span: shown[0], durable: true });
        assert_eq!(b.group_spans(), shown);
    }

    #[test]
    fn three_columns_give_the_extra_span_to_the_first() {
        assert_eq!(normalize_group_widths(&[4.0, 4.0, 4.0], None), vec![4.0, 4.0, 4.0]);
        assert_eq!(normalize_group_widths(&[3.0, 3.0, 3.0], None), vec![4.0, 4.0, 4.0]);
        assert_eq!(normalize_group_widths(&[10.0, 6.0], None), vec![10.0, 2.0]);
    }

    #[test]
    fn a_divider_follows_the_pointer_exactly() {
        assert_eq!(row_weights(&[0.5, 0.5]), vec![50.0, 50.0]);
        // One point in a column of 871: no jump to a whole percent.
        let w = row_weights(&fractions_from_drag(&[0.5, 0.5], 0, 1.0, 871.0));
        assert!((f64::from(w[0]) * 8.71 - 436.5).abs() < 0.01, "{w:?}");
    }

    #[test]
    fn storage_round_trip_keeps_the_board() {
        let mut st = Storage::new();
        st.insert(KEY_OPEN_CARDS.into(), r#"["swarm","economics"]"#.into());
        st.insert(KEY_COLUMNS.into(), r#"[["swarm"],["economics"]]"#.into());
        st.insert(KEY_RIGHT_OPEN.into(), "1".into());
        let b = Board::from_storage(&st);
        assert!(b.open);
        assert_eq!(b.columns, vec![s(&["swarm"]), s(&["economics"])]);
        let mut out = Storage::new();
        b.to_storage(&mut out);
        assert_eq!(out[KEY_COLUMNS], r#"[["swarm"],["economics"]]"#);
        assert_eq!(out[KEY_RIGHT_W], "520");
        assert_eq!(out[KEY_LEFT_OPEN], "1");
        // The drag of the left resizer sets both widths, and the rail width is saved.
        let mut b = b;
        b.apply(BoardOp::Widths { left: 300.0, right: 480.0 });
        b.to_storage(&mut out);
        assert_eq!(out[KEY_LEFT_W], "300");
        assert_eq!(out[KEY_RIGHT_W], "480");
    }

    /// Cmd/Ctrl+B: the rail toggles, and the stored `pmharness.leftOpen` follows.
    #[test]
    fn the_rail_toggle_is_stored() {
        let mut b = Board::default();
        b.left_open = true;
        assert!(b.apply(BoardOp::ToggleRail));
        assert!(!b.left_open && b.dirty);
        let mut out = Storage::new();
        b.to_storage(&mut out);
        assert_eq!(out[KEY_LEFT_OPEN], "0");
        assert!(Board::from_storage(&out).left_open == false);
    }

    #[test]
    fn removing_the_last_card_closes_the_board() {
        let mut b = Board::default();
        b.apply(BoardOp::Open("economics".into()));
        assert!(b.open);
        b.apply(BoardOp::Remove("economics".into()));
        assert!(!b.open);
        assert!(b.columns.is_empty());
    }

    #[test]
    fn a_new_column_goes_left_and_asks_for_width() {
        let mut b = Board::default();
        b.width = 330.0;
        b.apply(BoardOp::Open("swarm".into()));
        b.apply(BoardOp::Open("economics".into()));
        b.apply(BoardOp::DropNewColumn("economics".into()));
        assert_eq!(b.columns, vec![s(&["swarm"]), s(&["economics"])]);
        assert_eq!(b.width, 420.0);
    }

    #[test]
    fn shell_resize_keeps_the_right_column_px() {
        let out = absorb_shell_resize(&[6.0, 6.0], 520.0, 400.0);
        assert!((out[0] - 7.8).abs() < 1e-9 && (out[1] - 4.2).abs() < 1e-9);
    }
}
