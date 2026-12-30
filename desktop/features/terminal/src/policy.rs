//! The pure decisions of the card, copied from React `terminalStreamPolicy.ts` and
//! `terminalDims.ts`. No I/O, so the tests cover each rule.

use serde_json::Value;

/// The longest backend text that a notice shows (`MAX_NOTICE`).
const MAX_NOTICE: usize = 240;

/// Why the backend skipped output (`gap` frame).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum GapReason {
    Trimmed,
    CursorAhead,
    InvalidCursor,
}

/// One frame of `GET /api/terminal/stream` (`TerminalStreamEvent`).
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Event {
    Gap { offset: u64, reason: GapReason },
    Observation { offset: Option<u64> },
    Data { b64: String, offset: Option<u64> },
    ProcessExit { offset: Option<u64>, error: Option<String> },
    MissingSession { offset: Option<u64>, error: Option<String> },
    StreamError { offset: Option<u64>, error: Option<String> },
    LegacyExit { offset: Option<u64>, error: Option<String> },
    Unknown { offset: Option<u64> },
}

impl Event {
    /// The byte offset of the frame, if it has a valid one.
    pub fn offset(&self) -> Option<u64> {
        match self {
            Event::Gap { offset, .. } => Some(*offset),
            Event::Observation { offset }
            | Event::Data { offset, .. }
            | Event::ProcessExit { offset, .. }
            | Event::MissingSession { offset, .. }
            | Event::StreamError { offset, .. }
            | Event::LegacyExit { offset, .. }
            | Event::Unknown { offset } => *offset,
        }
    }
}

/// `decodeTerminalStreamEvent`: the old `kind: exit` frame and the new lifecycle frames.
pub fn decode(raw: &Value) -> Event {
    let Some(o) = raw.as_object() else { return Event::Unknown { offset: None } };
    let kind = o.get("kind").and_then(Value::as_str).unwrap_or("");
    // `Number.isSafeInteger(offset) && offset >= 0`.
    let offset = o.get("offset").and_then(Value::as_u64).filter(|n| *n <= (1u64 << 53) - 1);
    let error = o.get("error").and_then(Value::as_str).map(str::to_owned);
    let reason = o.get("reason").and_then(Value::as_str);
    if kind == "gap" {
        let reason = match reason {
            Some("trimmed") => Some(GapReason::Trimmed),
            Some("cursor_ahead") => Some(GapReason::CursorAhead),
            Some("invalid_cursor") => Some(GapReason::InvalidCursor),
            _ => None,
        };
        if let (Some(offset), Some(reason)) = (offset, reason) {
            return Event::Gap { offset, reason };
        }
    }
    if kind == "observation" && o.get("state").and_then(Value::as_str) == Some("unknown") {
        return Event::Observation { offset };
    }
    if kind == "exit" {
        match reason {
            Some("stream_error") => return Event::StreamError { offset, error },
            Some("missing_session") => return Event::MissingSession { offset, error },
            Some("process_exit") => return Event::ProcessExit { offset, error },
            _ => {}
        }
    }
    if kind == "data"
        && let Some(b64) = o.get("b64").and_then(Value::as_str)
    {
        return Event::Data { b64: b64.to_owned(), offset };
    }
    match kind {
        "process_exit" => Event::ProcessExit { offset, error },
        "exit" => Event::LegacyExit { offset, error },
        "missing_session" => Event::MissingSession { offset, error },
        "stream_error" => Event::StreamError { offset, error },
        _ => Event::Unknown { offset },
    }
}

/// `terminalNotice`: only backend-redacted text, cut at `MAX_NOTICE` characters.
pub fn notice(error: Option<&str>) -> String {
    error.unwrap_or("").chars().take(MAX_NOTICE).collect()
}

/// `terminalStreamPath`: the offset goes in the query only when it is above zero.
pub fn stream_path(id: &str, offset: u64) -> String {
    let mut path = format!("/api/terminal/stream?id={}", marionette_client::encode(id));
    if offset > 0 {
        path.push_str(&format!("&offset={offset}"));
    }
    path
}

/// `terminalEventIsCurrent`: a frame with an `id` must name the PTY of the attachment.
pub fn is_current(raw: &Value, id: &str) -> bool {
    match raw.as_object() {
        None => false,
        Some(o) => o.get("id").is_none_or(|v| v.as_str() == Some(id)),
    }
}

/// What a bare end of the stream does (`terminalBareOnDoneAction`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum OnDone {
    MarkExited,
    Reattach,
}

/// `terminalBareOnDoneAction` for a live attachment. A drop does not prove that the process
/// exited, so a live session attaches again.
pub fn on_done(saw_exit: bool, has_session: bool) -> OnDone {
    if saw_exit || !has_session { OnDone::MarkExited } else { OnDone::Reattach }
}

/// `TerminalObservation`.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Obs {
    #[default]
    Unknown,
    ActiveOutput,
    Stale,
    Exited,
}

/// `terminalObservationLabel`. The times are in seconds.
pub fn obs_label(state: Obs, at: f64, now: f64) -> &'static str {
    let age = now - at;
    match state {
        Obs::Exited => "exited",
        Obs::Stale => "observation stale",
        _ if age > 5.0 => "observation stale",
        Obs::ActiveOutput if age < 1.0 => "active output",
        _ => "unknown",
    }
}

/// What the card knows about its last write (React `submission`).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Receipt {
    /// No write yet.
    #[default]
    None,
    /// The write waits for its receipt.
    Pending,
    /// The PTY took every byte.
    Accepted,
    /// A receipt came, but it does not match the write.
    NotConfirmed,
    /// The backend has no such PTY.
    NoShell,
    /// The PTY took none of the bytes.
    Refused,
    /// The PTY took only the first part.
    Partial,
    /// No answer, or one with no receipt: nobody knows if the shell has the bytes.
    Unknown,
}

/// Why a write failed, from the error body of `post_terminal_write`: 404 when there is no PTY, 409
/// when the PTY did not take all bytes. `None` is an error of the transport.
pub fn refusal(body: Option<&Value>) -> Receipt {
    let Some(b) = body else { return Receipt::Unknown };
    match (b["error"].as_str(), b["accepted_bytes"].as_u64()) {
        (Some("no such terminal"), _) => Receipt::NoShell,
        (_, Some(0)) => Receipt::Refused,
        (_, Some(_)) => Receipt::Partial,
        _ => Receipt::Unknown,
    }
}

/// The connection between the card and its shell.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Conn {
    Live,
    /// The shell starts, and it takes longer than [`SILENT_S`].
    SlowStart,
    /// The stream dropped, and the card attaches again.
    Reconnecting,
    /// No frame for [`SILENT_S`] (the backend sends one each second), or no shell at all.
    Lost,
    Ended,
}

/// The time (s) with no frame after which the card counts as not connected.
pub const SILENT_S: f64 = 5.0;
/// The time (s) after which a write with no receipt shows.
pub const LATE_S: f64 = 2.0;

/// The words in the header. Empty while all is normal, so nothing changes with each key.
/// `waits`: how long the write in flight waits for its receipt (s).
pub fn status_text(conn: Conn, receipt: Receipt, waits: Option<f64>) -> &'static str {
    match conn {
        Conn::Ended => return "Shell ended",
        Conn::Lost => return "Not connected",
        Conn::Reconnecting => return "Reconnecting...",
        Conn::SlowStart => return "Starting the shell...",
        Conn::Live => {}
    }
    match receipt {
        Receipt::NoShell => "Input not sent: this shell is gone",
        Receipt::Refused => "Input not sent: the shell did not take it",
        Receipt::Partial => "Only a part of the input reached the shell",
        Receipt::NotConfirmed | Receipt::Unknown => "The input may not have reached the shell",
        Receipt::Pending if waits.is_some_and(|w| w >= LATE_S) => "Still sending...",
        Receipt::None | Receipt::Pending | Receipt::Accepted => "",
    }
}

/// The next time (s) that the label can change by itself, as the React timer (`schedule`).
pub fn obs_deadline(state: Obs, at: f64, now: f64) -> Option<f64> {
    if matches!(state, Obs::Exited | Obs::Stale) {
        return None;
    }
    let deadline = at + if state == Obs::ActiveOutput && now < at + 1.0 { 1.0 } else { 5.001 };
    (deadline > now).then_some(deadline)
}

/// `safePtyDims`: a grid of zero cells (no layout yet) becomes 80 by 24.
pub fn safe_dims(cols: f32, rows: f32) -> (u16, u16) {
    let c = if cols.is_finite() { cols.floor() } else { 80.0 };
    let r = if rows.is_finite() { rows.floor() } else { 24.0 };
    (if c >= 1.0 { c.min(u16::MAX as f32) as u16 } else { 80 }, if r >= 1.0 { r.min(u16::MAX as f32) as u16 } else { 24 })
}

/// The text of an error that `marionette_client` gives (`<path>: HTTP 500: <error>`), as React
/// shows `e.message`: the backend `error` field.
pub fn error_detail(e: &str) -> &str {
    match e.find(": HTTP ") {
        Some(i) => {
            let rest = &e[i + 7..];
            rest.find(": ").map_or(rest, |j| &rest[j + 2..])
        }
        None => e,
    }
}

/// The receipt check of `writeInput`: the reply names this PTY and this submission, says ok,
/// and accepted every byte.
pub fn receipt_ok(reply: &Value, id: &str, submission: &str, bytes: usize) -> bool {
    reply["id"].as_str() == Some(id)
        && reply["submission_id"].as_str() == Some(submission)
        && reply["ok"] == Value::Bool(true)
        && reply["accepted_bytes"].as_u64() == Some(bytes as u64)
}

/// The xterm DOM cursor blink (`cursorBlink: true`): the `blink_block` animation, `1s
/// step-end infinite`, shows the block for the first half of each second. It starts again
/// when xterm draws the cursor row again (output, a key, focus), at `epoch` (s).
pub fn cursor_lit(epoch: f64, now: f64) -> bool {
    (now - epoch).max(0.0) % 1.0 < 0.5
}

/// The time of the next blink edge after `now` (s).
pub fn blink_edge(epoch: f64, now: f64) -> f64 {
    let dt = (now - epoch).max(0.0);
    epoch + ((dt / 0.5).floor() + 1.0) * 0.5
}

/// The top and the height of the xterm scrollbar slider in a track of `track` px, or `None` when
/// all lines show. xterm 6 uses the VS Code scrollable element: the slider is `len / total` of the
/// track, at least 20 px (`MINIMUM_SLIDER_SIZE`), at `offset / total` of the free track.
pub fn slider(total: u64, offset: u64, len: u64, track: f32) -> Option<(f32, f32)> {
    if total <= len || track <= 0.0 {
        return None;
    }
    let h = (track * len as f32 / total as f32).max(20.0).min(track);
    let top = (track - h) * offset.min(total - len) as f32 / (total - len) as f32;
    Some((top, h))
}

// ---- Add to chat (`lib/terminalSelection.ts`) ----

/// `terminalSelectionLabel`: `term:N` or `term:N-M` from the buffer rows of the selection
/// (xterm `getSelectionPosition`, 0-based rows of the whole buffer). With no position, the line
/// count of the text (`term:1` or `term:1-N`).
pub fn selection_label(text: &str, shell: &str, rows: Option<(u64, u64)>) -> String {
    let name = match shell.trim() {
        "" => "term",
        n => n,
    };
    if let Some((start, end)) = rows {
        return if start == end { format!("{name}:{start}") } else { format!("{name}:{start}-{end}") };
    }
    let lines = text.trim_end().split('\n').count().max(1);
    if lines == 1 { format!("{name}:1") } else { format!("{name}:1-{lines}") }
}

/// The buffer rows for the label. `tracked` comes from the mouse drag, `shown` from the rows that
/// the screen shows selected. The tracked range wins when it holds every shown row (the selection
/// passes the screen edge). Else the selection came from somewhere else (a key, select all), and
/// the shown rows are the best guess.
pub fn selection_rows(tracked: Option<(u64, u64)>, shown: Option<(u64, u64)>) -> Option<(u64, u64)> {
    match (tracked, shown) {
        (Some((a, b)), Some((c, d))) if a <= c && d <= b => Some((a, b)),
        (Some(t), None) => Some(t),
        (_, shown) => shown,
    }
}

/// `terminalSelectionAnchor`: the button sits under the last selected row, at the left end of
/// that row, inside the host box. `rect` is the left, top and bottom of that row in the host
/// box, `host` its width and height. The React width of the button is 120.
pub fn selection_anchor(rect: (f32, f32), host: (f32, f32)) -> (f32, f32) {
    const BUTTON_W: f32 = 120.0;
    let (left, bottom) = rect;
    let x = left.max(8.0).min((host.0 - BUTTON_W - 8.0).max(8.0));
    let y = (bottom + 4.0).max(8.0).min((host.1 - 34.0).max(8.0));
    (x, y)
}

/// `isAddSelectionShortcut`: the primary modifier (Cmd on macOS, Ctrl elsewhere) with L, and no
/// Shift.
pub fn is_add_selection_shortcut(primary: bool, shift: bool, key: Option<char>) -> bool {
    primary && !shift && key.is_some_and(|c| c.eq_ignore_ascii_case(&'l'))
}

/// xterm `prepareTextForTerminal`: each line break of a paste is a carriage return.
pub fn prepare_paste(text: &str) -> String {
    text.replace("\r\n", "\r").replace('\n', "\r")
}

/// Is the key Cmd+W (the logo key, no Ctrl, Alt or Shift)? xterm lets a Cmd chord go to the
/// `window` listener of `App.tsx` (`isCloseTabKey`), which closes the focused card. Ctrl+W is a
/// key of the shell: xterm sends `\x17` and stops the event.
pub fn closes_card(logo: bool, ctrl: bool, alt: bool, shift: bool, key: Option<char>) -> bool {
    logo && !ctrl && !alt && !shift && key.is_some_and(|c| c.eq_ignore_ascii_case(&'w'))
}

/// Does a failed write belong to the write `submission` (`writeInput` `current()`)? The error
/// body of the backend names its write. With no body, the error counts only when no write is
/// in flight.
pub fn write_error_is_for(body: Option<&Value>, submission: &str, in_flight: bool) -> bool {
    match body.and_then(|b| b["submission_id"].as_str()) {
        Some(id) => id == submission,
        None => !in_flight,
    }
}

/// `addToChatShortcutHint`.
pub fn shortcut_hint() -> &'static str {
    if cfg!(target_os = "macos") { "Cmd+L" } else { "Ctrl+L" }
}

#[cfg(test)]
mod tests {
    #[test]
    fn a_paste_sends_each_line_break_as_a_return() {
        assert_eq!(prepare_paste("a\r\nb\nc\rd"), "a\rb\rc\rd");
        assert_eq!(prepare_paste("ls"), "ls");
        assert_eq!(prepare_paste(""), "");
    }

    #[test]
    fn only_cmd_w_passes_the_terminal() {
        assert!(closes_card(true, false, false, false, Some('w')));
        assert!(closes_card(true, false, false, false, Some('W')));
        // Ctrl+W deletes a word in the shell.
        assert!(!closes_card(false, true, false, false, Some('w')));
        assert!(!closes_card(true, true, false, false, Some('w')));
        assert!(!closes_card(true, false, true, false, Some('w')));
        assert!(!closes_card(true, false, false, true, Some('w')));
        assert!(!closes_card(true, false, false, false, Some('v')));
        assert!(!closes_card(true, false, false, false, None));
    }

    #[test]
    fn an_error_marks_only_its_own_write() {
        let older = serde_json::json!({"id": "p", "submission_id": "p-1", "error": "no such terminal"});
        let newer = serde_json::json!({"id": "p", "submission_id": "p-2", "error": "no such terminal"});
        assert!(!write_error_is_for(Some(&older), "p-2", false));
        assert!(write_error_is_for(Some(&newer), "p-2", true));
        // A network error has no body: it counts when nothing else is in flight.
        assert!(write_error_is_for(None, "p-2", false));
        assert!(!write_error_is_for(None, "p-2", true));
    }

    #[test]
    fn the_slider_follows_the_scroll() {
        assert_eq!(slider(52, 0, 52, 728.0), None);
        // `seq 1 80`: 82 lines in 52 rows, at the bottom.
        let (top, h) = slider(82, 30, 52, 728.0).unwrap();
        assert!((h - 461.66).abs() < 0.1 && (top + h - 728.0).abs() < 0.01);
        assert_eq!(slider(82, 0, 52, 728.0).unwrap().0, 0.0);
        assert_eq!(slider(10_000, 0, 52, 728.0).unwrap().1, 20.0);
    }

    #[test]
    fn the_cursor_blinks_each_half_second() {
        assert!(cursor_lit(10.0, 10.0));
        assert!(cursor_lit(10.0, 10.49));
        assert!(!cursor_lit(10.0, 10.5));
        assert!(!cursor_lit(10.0, 10.99));
        assert!(cursor_lit(10.0, 11.0));
        assert!(cursor_lit(10.0, 9.0));
        assert_eq!(blink_edge(10.0, 10.2), 10.5);
        assert_eq!(blink_edge(10.0, 10.5), 11.0);
        assert_eq!(blink_edge(10.0, 9.0), 10.5);
    }

    use super::*;
    use serde_json::json;

    #[test]
    fn decode_reads_old_and_new_exit_frames() {
        assert_eq!(decode(&json!({"kind": "exit", "offset": 5, "reason": "process_exit"})), Event::ProcessExit { offset: Some(5), error: None });
        assert_eq!(decode(&json!({"kind": "exit", "offset": 5})), Event::LegacyExit { offset: Some(5), error: None });
        assert_eq!(
            decode(&json!({"kind": "exit", "reason": "missing_session", "error": "gone"})),
            Event::MissingSession { offset: None, error: Some("gone".into()) }
        );
        assert_eq!(decode(&json!({"kind": "exit", "reason": "stream_error"})), Event::StreamError { offset: None, error: None });
        assert_eq!(decode(&json!({"kind": "data", "b64": "aGk=", "offset": 2})), Event::Data { b64: "aGk=".into(), offset: Some(2) });
        assert_eq!(decode(&json!({"kind": "observation", "state": "unknown", "offset": 2})), Event::Observation { offset: Some(2) });
        assert_eq!(decode(&json!({"kind": "gap", "offset": 9, "reason": "trimmed"})), Event::Gap { offset: 9, reason: GapReason::Trimmed });
        assert_eq!(decode(&json!({"kind": "gap", "reason": "trimmed"})), Event::Unknown { offset: None });
        assert_eq!(decode(&json!({"kind": "data", "offset": -1, "b64": ""})), Event::Data { b64: String::new(), offset: None });
        assert_eq!(decode(&json!("x")), Event::Unknown { offset: None });
    }

    #[test]
    fn stream_path_adds_only_a_positive_offset() {
        assert_eq!(stream_path("a b", 0), "/api/terminal/stream?id=a%20b");
        assert_eq!(stream_path("t1", 42), "/api/terminal/stream?id=t1&offset=42");
    }

    #[test]
    fn current_frames_name_the_pty_or_nothing() {
        assert!(is_current(&json!({"kind": "data"}), "t1"));
        assert!(is_current(&json!({"id": "t1"}), "t1"));
        assert!(!is_current(&json!({"id": "t2"}), "t1"));
        assert!(!is_current(&json!(null), "t1"));
    }

    #[test]
    fn the_status_is_empty_while_all_is_normal() {
        for r in [Receipt::None, Receipt::Pending, Receipt::Accepted] {
            for waits in [None, Some(0.0), Some(1.9)] {
                assert_eq!(status_text(Conn::Live, r, waits), "");
            }
        }
        assert_eq!(status_text(Conn::Live, Receipt::Pending, Some(2.0)), "Still sending...");
    }

    #[test]
    fn the_status_uses_plain_words() {
        assert_eq!(status_text(Conn::Ended, Receipt::Accepted, None), "Shell ended");
        assert_eq!(status_text(Conn::Lost, Receipt::Pending, Some(9.0)), "Not connected");
        assert_eq!(status_text(Conn::Reconnecting, Receipt::Accepted, None), "Reconnecting...");
        for r in [Receipt::NoShell, Receipt::Refused, Receipt::Partial, Receipt::NotConfirmed, Receipt::Unknown] {
            let text = status_text(Conn::Live, r, None);
            assert!(!text.is_empty());
            for word in ["unknown", "pending", "accepted", "observation", "unconfirmed", "receipt"] {
                assert!(!text.to_lowercase().contains(word), "{text}");
            }
        }
    }

    #[test]
    fn a_refusal_says_what_the_shell_took() {
        let body = |v: serde_json::Value| refusal(Some(&v));
        assert_eq!(body(json!({"accepted_bytes": 0, "error": "no such terminal"})), Receipt::NoShell);
        assert_eq!(body(json!({"accepted_bytes": 0, "error": "terminal input not fully accepted; execution unknown"})), Receipt::Refused);
        assert_eq!(body(json!({"accepted_bytes": 3, "error": "terminal input not fully accepted; execution unknown"})), Receipt::Partial);
        assert_eq!(body(json!({"error": "bad"})), Receipt::Unknown);
        assert_eq!(refusal(None), Receipt::Unknown);
    }

    #[test]
    fn labels_follow_the_clock() {
        assert_eq!(obs_label(Obs::Unknown, 0.0, 1.0), "unknown");
        assert_eq!(obs_label(Obs::Unknown, 0.0, 5.5), "observation stale");
        assert_eq!(obs_label(Obs::ActiveOutput, 0.0, 0.5), "active output");
        assert_eq!(obs_label(Obs::ActiveOutput, 0.0, 1.5), "unknown");
        assert_eq!(obs_label(Obs::Stale, 0.0, 0.0), "observation stale");
        assert_eq!(obs_label(Obs::Exited, 0.0, 99.0), "exited");
        assert_eq!(obs_deadline(Obs::ActiveOutput, 0.0, 0.2), Some(1.0));
        assert_eq!(obs_deadline(Obs::Unknown, 0.0, 0.2), Some(5.001));
        assert_eq!(obs_deadline(Obs::Exited, 0.0, 0.2), None);
    }

    #[test]
    fn dims_never_reach_zero() {
        assert_eq!(safe_dims(0.0, 0.0), (80, 24));
        assert_eq!(safe_dims(70.9, 52.2), (70, 52));
        assert_eq!(safe_dims(f32::NAN, 3.0), (80, 3));
    }

    #[test]
    fn done_reattaches_only_a_live_session() {
        assert_eq!(on_done(false, true), OnDone::Reattach);
        assert_eq!(on_done(true, true), OnDone::MarkExited);
        assert_eq!(on_done(false, false), OnDone::MarkExited);
    }

    #[test]
    fn error_detail_is_the_backend_error() {
        assert_eq!(error_detail("/api/terminal/create: HTTP 500: pty spawn failed"), "pty spawn failed");
        assert_eq!(error_detail("POST /api/terminal/create: connection refused"), "POST /api/terminal/create: connection refused");
    }

    #[test]
    fn receipts_must_match_every_field() {
        let ok = json!({"id": "t1", "submission_id": "s1", "ok": true, "accepted_bytes": 3});
        assert!(receipt_ok(&ok, "t1", "s1", 3));
        assert!(!receipt_ok(&ok, "t1", "s2", 3));
        assert!(!receipt_ok(&ok, "t1", "s1", 4));
        assert!(!receipt_ok(&json!({"id": "t1", "submission_id": "s1", "accepted_bytes": 3}), "t1", "s1", 3));
    }

    #[test]
    fn notice_is_bounded() {
        assert_eq!(notice(None), "");
        assert_eq!(notice(Some(&"x".repeat(300))).len(), 240);
    }

    #[test]
    fn selection_label_reads_rows_or_lines() {
        assert_eq!(selection_label("ls", "term", Some((12, 12))), "term:12");
        assert_eq!(selection_label("a\nb", "term", Some((3, 7))), "term:3-7");
        assert_eq!(selection_label("one line  \n", "", None), "term:1");
        assert_eq!(selection_label("a\r\nb\nc", "term", None), "term:1-3");
    }

    #[test]
    fn selection_anchor_stays_in_the_host() {
        assert_eq!(selection_anchor((6.0, 40.0), (500.0, 300.0)), (8.0, 44.0));
        // Near the right and bottom edges it moves in.
        assert_eq!(selection_anchor((450.0, 290.0), (500.0, 300.0)), (372.0, 266.0));
        // A small host keeps the 8 px floor.
        assert_eq!(selection_anchor((50.0, 50.0), (100.0, 20.0)), (8.0, 8.0));
    }

    #[test]
    fn add_shortcut_needs_the_primary_key_and_no_shift() {
        assert!(is_add_selection_shortcut(true, false, Some('l')));
        assert!(is_add_selection_shortcut(true, false, Some('L')));
        assert!(!is_add_selection_shortcut(true, true, Some('l')));
        assert!(!is_add_selection_shortcut(false, false, Some('l')));
        assert!(!is_add_selection_shortcut(true, false, Some('k')));
    }

    #[test]
    fn selection_rows_keep_the_part_out_of_view() {
        // Rows 30-45 selected, the screen shows 40-45: the label keeps 30.
        assert_eq!(selection_rows(Some((30, 45)), Some((40, 45))), Some((30, 45)));
        // Nothing of it shows on the screen.
        assert_eq!(selection_rows(Some((30, 45)), None), Some((30, 45)));
        // A selection that the drag did not make: the shown rows.
        assert_eq!(selection_rows(Some((2, 3)), Some((40, 45))), Some((40, 45)));
        assert_eq!(selection_rows(None, Some((40, 45))), Some((40, 45)));
        assert_eq!(selection_rows(None, None), None);
    }
}
