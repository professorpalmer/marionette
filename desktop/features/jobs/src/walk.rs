//! The reads after the first history page: the older pages of a list (`page.next_cursor`) and the
//! status lists (`metadataStreams`). React keeps one traversal for each stream and reads one page
//! a turn. Here the pure functions give the next step, and `fetches` runs it.
//!
//! Each read of a first page gives a new cursor, so the older pages are read again only when the
//! revision of the list changed. The rows of the last complete walk stay until the next one ends.

use serde_json::{Value, json};

/// `shell.local`: `{base path: walk}` for each list with more than one page.
pub const OLDER: &str = "jobs.older";
/// The pages of one walk at most. A page has up to 50 rows, or fewer when its rows are long.
const PAGES_MAX: u64 = 8;
/// Seconds before a complete walk starts again: soon while a kept row can still change.
const AGAIN_LIVE: f64 = 10.0;
const AGAIN: f64 = 60.0;
/// The status lists of one read turn, while a job is active and while none is.
const BATCH: usize = 4;
const BATCH_IDLE: usize = 2;

fn outcome(page: &Value) -> &str {
    page.pointer("/page/outcome").and_then(Value::as_str).unwrap_or_default()
}

fn revision(page: &Value) -> i64 {
    page.pointer("/page/revision").and_then(Value::as_i64).unwrap_or(0)
}

/// The cursor of the page after `page`, when there is one.
fn cursor_after(page: &Value) -> Option<&str> {
    (outcome(page) == "partial").then(|| page.pointer("/page/next_cursor").and_then(Value::as_str)).flatten().filter(|c| !c.is_empty())
}

/// The cursor that a walk reads now.
pub fn cursor(walk: Option<&Value>) -> Option<&str> {
    walk?.get("cursor")?.as_str()
}

/// The older rows of a walk: the new rows first, then the rows of the walk before it.
pub fn rows(walk: Option<&Value>) -> impl Iterator<Item = &Value> {
    ["rows", "kept"].into_iter().filter_map(move |k| walk?.get(k)?.as_array()).flatten()
}

/// True when the first page `first` and its walk cover the whole list.
pub fn complete(first: &Value, walk: Option<&Value>) -> bool {
    match outcome(first) {
        "complete" => true,
        "partial" => cursor(walk).is_none() && walk.is_some_and(|w| w.get("complete").and_then(Value::as_bool) == Some(true)),
        _ => false,
    }
}

fn start(first: &Value, kept: Vec<Value>, now: f64) -> Value {
    json!({"first": revision(first), "cursor": cursor_after(first), "pages": 0, "rows": [], "kept": kept, "at": now, "complete": false})
}

/// The next state of a walk, or `None` while nothing changes. `page` is the reply for the cursor
/// of the walk and `failed` says that this read failed. A walk ends at `cap` rows.
pub fn next(walk: Option<&Value>, first: &Value, page: Option<&Value>, failed: bool, now: f64, cap: usize) -> Option<Value> {
    if !matches!(outcome(first), "complete" | "partial") {
        return None;
    }
    let Some(w) = walk.filter(|w| w.is_object()) else {
        return cursor_after(first).map(|_| start(first, Vec::new(), now));
    };
    let at = w.get("at").and_then(Value::as_f64).unwrap_or(0.0);
    if cursor(walk).is_none() {
        let live = rows(walk).any(|r| r.get("lifecycle").and_then(Value::as_str).is_some_and(|l| crate::data::has(crate::data::NATIVE_ACTIVE, l)));
        let due = now - at >= if live { AGAIN_LIVE } else { AGAIN };
        if !due || w.get("first").and_then(Value::as_i64) == Some(revision(first)) {
            return None;
        }
        // With no next page the first page holds the whole list.
        let kept = if cursor_after(first).is_some() { rows(walk).cloned().collect() } else { Vec::new() };
        return Some(start(first, kept, now));
    }
    let good = page.filter(|p| !failed && matches!(outcome(p), "complete" | "partial"));
    let Some(p) = good else {
        // A cursor can expire. The first page then gives a new one. The new walk reads the rows of
        // this walk again, so the rows of the last complete walk stay, else the rows of this one.
        let broken = failed || page.is_some();
        let list = |k: &str| w.get(k).and_then(Value::as_array).filter(|r| !r.is_empty());
        return (broken && now - at >= AGAIN_LIVE).then(|| start(first, list("kept").or_else(|| list("rows")).cloned().unwrap_or_default(), now));
    };
    let mut got: Vec<Value> = w.get("rows").and_then(Value::as_array).cloned().unwrap_or_default();
    got.extend(p.get("rows").and_then(Value::as_array).into_iter().flatten().cloned());
    let pages = w.get("pages").and_then(Value::as_u64).unwrap_or(0) + 1;
    let after = cursor_after(p).filter(|_| pages < PAGES_MAX && got.len() < cap);
    let done = after.is_none();
    let mut out = w.clone();
    out["complete"] = json!(outcome(p) == "complete");
    out["cursor"] = json!(after);
    out["pages"] = json!(pages);
    out["rows"] = json!(got);
    out["at"] = json!(now);
    if done {
        out["kept"] = json!([]);
    }
    Some(out)
}

/// "Next page": each complete walk starts again at the next read of its first page.
pub fn again(all: Option<&Value>) -> Value {
    let mut out = all.cloned().filter(Value::is_object).unwrap_or_else(|| json!({}));
    for w in out.as_object_mut().into_iter().flat_map(|m| m.values_mut()).filter(|w| w.is_object()) {
        if w.get("cursor").is_none_or(Value::is_null) {
            w["at"] = json!(f64::MIN);
            w["first"] = Value::Null;
        }
    }
    out
}

/// One status list: its path, whether a read ended, and whether it holds rows.
pub struct Status {
    pub path: String,
    pub read: bool,
    pub busy: bool,
}

/// The status lists to read in turn `turn`: the lists with no read first, then the lists that
/// hold rows and all lists in rotation. So the request count does not grow with the stores.
pub fn choose(all: &[Status], turn: usize) -> Vec<String> {
    let busy: Vec<&Status> = all.iter().filter(|s| s.busy).collect();
    let unread: Vec<&Status> = all.iter().filter(|s| !s.read).collect();
    let max = if busy.is_empty() && unread.is_empty() { BATCH_IDLE } else { BATCH };
    let mut out: Vec<String> = unread.iter().take(max).map(|s| s.path.clone()).collect();
    let half = max / 2;
    let mut turn_of = |list: &[&Status], room: usize| {
        let end = (out.len() + room).min(max);
        for i in 0..list.len() {
            if out.len() >= end {
                break;
            }
            let p = &list[(turn.wrapping_mul(half) + i) % list.len()].path;
            if !out.contains(p) {
                out.push(p.clone());
            }
        }
    };
    turn_of(&busy, half);
    turn_of(&all.iter().collect::<Vec<_>>(), max);
    out
}

/// The items of header turn `turn` (1 is the first): 8 of `list`, and the next 8 in the next turn
/// (`headerBatch`).
pub fn batch<T: Clone>(list: &[T], turn: i64) -> Vec<T> {
    const SIZE: usize = 8;
    if list.len() <= SIZE {
        return list.to_vec();
    }
    let at = (turn.max(1) as usize - 1).wrapping_mul(SIZE) % list.len();
    list.iter().cycle().skip(at).take(SIZE).cloned().collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn page(rev: i64, cursor: Option<&str>, ids: &[&str]) -> Value {
        let rows: Vec<Value> = ids.iter().map(|i| json!({"id": i, "lifecycle": "completed"})).collect();
        json!({"rows": rows, "page": {"outcome": if cursor.is_some() { "partial" } else { "complete" }, "revision": rev, "next_cursor": cursor}})
    }
    fn ids(w: &Value) -> Vec<&str> {
        rows(Some(w)).filter_map(|r| r["id"].as_str()).collect()
    }

    #[test]
    fn a_walk_reads_each_older_page_and_keeps_its_rows() {
        let first = page(5, Some("c1"), &["a"]);
        assert!(next(None, &page(5, None, &["a"]), None, false, 0.0, 200).is_none(), "one page needs no walk");
        let w = next(None, &first, None, false, 0.0, 200).unwrap();
        assert_eq!(cursor(Some(&w)), Some("c1"));
        assert!(next(Some(&w), &first, None, false, 1.0, 200).is_none(), "the read is in flight");
        let w = next(Some(&w), &first, Some(&page(5, Some("c2"), &["b"])), false, 1.0, 200).unwrap();
        assert_eq!(cursor(Some(&w)), Some("c2"));
        assert!(!complete(&first, Some(&w)));
        let w = next(Some(&w), &first, Some(&page(5, None, &["c"])), false, 2.0, 200).unwrap();
        assert_eq!((cursor(Some(&w)), ids(&w)), (None, vec!["b", "c"]));
        assert!(complete(&first, Some(&w)));
        // A new cursor of the same revision starts nothing. A new revision walks again, and the
        // old rows stay until the walk ends.
        assert!(next(Some(&w), &page(5, Some("c9"), &["a"]), None, false, 500.0, 200).is_none());
        let changed = page(6, Some("d1"), &["z"]);
        assert!(next(Some(&w), &changed, None, false, 3.0, 200).is_none(), "not at once");
        let w = next(Some(&w), &changed, None, false, 100.0, 200).unwrap();
        assert_eq!((cursor(Some(&w)), ids(&w)), (Some("d1"), vec!["b", "c"]));
        let w = next(Some(&w), &changed, Some(&page(6, None, &["a", "b"])), false, 101.0, 200).unwrap();
        assert_eq!(ids(&w), ["a", "b"]);
    }

    #[test]
    fn a_walk_stops_at_the_cap_and_starts_again_after_a_dead_cursor() {
        let first = page(5, Some("c1"), &["a"]);
        let w = next(None, &first, None, false, 0.0, 2).unwrap();
        let full = next(Some(&w), &first, Some(&page(5, Some("c2"), &["b", "c"])), false, 1.0, 2).unwrap();
        assert_eq!(cursor(Some(&full)), None);
        assert!(!complete(&first, Some(&full)), "a cut walk does not cover the list");
        let fresh = page(5, Some("c7"), &["a"]);
        assert!(next(Some(&w), &fresh, None, true, 1.0, 200).is_none(), "not at once");
        assert_eq!(cursor(next(Some(&w), &fresh, None, true, 20.0, 200).as_ref()), Some("c7"));
        let expired = json!({"rows": [], "page": {"outcome": "cursor_expired", "revision": 0}});
        assert_eq!(cursor(next(Some(&w), &fresh, Some(&expired), false, 20.0, 200).as_ref()), Some("c7"));
    }

    #[test]
    fn walks_that_fail_in_a_row_keep_each_row_once() {
        let first = page(5, Some("c1"), &["a"]);
        let mut w = next(None, &first, None, false, 0.0, 200).unwrap();
        for turn in 1..5 {
            let now = f64::from(turn) * 20.0;
            w = next(Some(&w), &first, Some(&page(5, Some("c2"), &["b"])), false, now, 200).unwrap();
            w = next(Some(&w), &first, None, true, now + 15.0, 200).unwrap();
            assert_eq!(ids(&w), ["b"]);
        }
    }

    #[test]
    fn next_page_walks_a_complete_list_again() {
        let first = page(5, Some("c1"), &["a"]);
        let w = next(None, &first, None, false, 0.0, 200).unwrap();
        let w = next(Some(&w), &first, Some(&page(5, None, &["b"])), false, 1.0, 200).unwrap();
        let all = again(Some(&json!({"/p": w})));
        assert_eq!(cursor(next(all.get("/p"), &first, None, false, 2.0, 200).as_ref()), Some("c1"));
    }

    #[test]
    fn the_status_reads_reach_each_list_in_small_turns() {
        let list = |read: bool, busy: &[usize]| -> Vec<Status> { (0..30).map(|i| Status { path: format!("/{i}"), read, busy: busy.contains(&i) }).collect() };
        assert_eq!(choose(&list(false, &[]), 0), ["/0", "/1", "/2", "/3"]);
        let all = list(true, &[29]);
        assert_eq!(choose(&all, 0)[0], "/29", "a list with rows is read each turn");
        let mut seen: Vec<String> = Vec::new();
        for turn in 0..20 {
            let got = choose(&all, turn);
            assert!(got.len() <= BATCH);
            seen.extend(got);
        }
        assert!((0..30).all(|i| seen.contains(&format!("/{i}"))));
        assert_eq!(choose(&list(true, &[]), 0).len(), BATCH_IDLE);
        assert!(choose(&[], 3).is_empty());
    }

    #[test]
    fn the_header_batches_reach_each_job() {
        let few = [1, 2, 3];
        assert_eq!(batch(&few, 4), [1, 2, 3]);
        let many: Vec<i32> = (0..20).collect();
        assert_eq!(batch(&many, 1), (0..8).collect::<Vec<_>>());
        assert_eq!(batch(&many, 2), (8..16).collect::<Vec<_>>());
        assert_eq!(batch(&many, 3), [16, 17, 18, 19, 0, 1, 2, 3]);
    }
}
