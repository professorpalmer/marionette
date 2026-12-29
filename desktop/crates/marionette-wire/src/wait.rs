//! The wait hint and the "Waiting on <model>…" line of a live turn, as React reads them
//! (`streamApply.ts`, `lib/composerWaitHint.ts`, `lib/turnProgress.ts`). Pure functions.

use serde_json::Value;

/// React `truncateWaitHint`: trimmed, and over 72 characters cut to 70 plus "…". Blank is none.
pub fn truncate_hint(message: &str) -> Option<String> {
    let msg = message.trim();
    if msg.is_empty() {
        return None;
    }
    if msg.chars().count() > 72 {
        // JavaScript `slice(0, 70)` counts UTF-16 units; characters are close enough and never
        // cut a character in two.
        Some(format!("{}…", msg.chars().take(70).collect::<String>()))
    } else {
        Some(msg.to_owned())
    }
}

/// React `noticeShowsWaitHint`: a notice with no kind, or kind wait, stagnation or resume_cap.
pub fn shows_wait_hint(kind: Option<&str>) -> bool {
    matches!(kind, None | Some("" | "wait" | "stagnation" | "resume_cap"))
}

/// React `noticeIsStopHonesty`: a Stop notice that stays as a row.
pub fn is_stop_notice(reason: Option<&str>) -> bool {
    matches!(reason, Some("owned_command_orphan" | "steer_dropped"))
}

/// React `isProviderFailureWaitHint`: `driver <route> failed`, any case.
pub fn is_provider_failure(hint: &str) -> bool {
    let text = hint.trim();
    let lower = text.to_lowercase();
    let Some(rest) = lower.strip_prefix("driver") else { return false };
    // `^driver\s+.+\s+failed\b`: a space, a route, a space, then "failed" at a word end.
    if !rest.starts_with(char::is_whitespace) {
        return false;
    }
    let rest = rest.trim_start();
    rest.match_indices("failed").any(|(at, _)| {
        let before = &rest[..at];
        let after = &rest[at + "failed".len()..];
        before.ends_with(char::is_whitespace)
            && !before.trim().is_empty()
            && !after.starts_with(|c: char| c.is_alphanumeric() || c == '_')
    })
}

/// React `noticeShouldLatchWaitHint`: a provider failure hint does not latch after live progress
/// or after the turn settled.
pub fn should_latch(hint: &str, live_progress: bool, settled: bool) -> bool {
    if hint.trim().is_empty() {
        return false;
    }
    !(is_provider_failure(hint) && (settled || live_progress))
}

/// React `shouldPaintThinking`: a live delta with text, or a whole thought that is not blank.
pub fn paints_thinking(data: &Value) -> bool {
    data["text"].as_str().is_some_and(|t| if data["delta"] == true { !t.is_empty() } else { !t.trim().is_empty() })
}

/// The frames that clear the wait hint (`clearWaitHintOnProgress` in `streamEventHandler.ts`).
pub fn is_progress(kind: &str, data: &Value) -> bool {
    match kind {
        "thinking" => paints_thinking(data),
        "stream_item_done" | "action_start" | "action_result" => true,
        "tool_prep" => data["name"].as_str().is_some_and(|n| !n.trim().is_empty()) || data["id"].as_str().is_some_and(|n| !n.trim().is_empty()),
        "message_delta" => true,
        "worker_delta" => data["kind"] == "text" && data["text"].as_str().is_some_and(|t| !t.is_empty()),
        _ => false,
    }
}

/// The frames that give the turn a live progress signal (`turnHasLiveProgressSignal`: a tool
/// card, a card in preparation, reasoning or answer text).
pub fn is_signal(kind: &str, data: &Value) -> bool {
    match kind {
        "thinking" | "message_delta" => data["text"].as_str().is_some_and(|t| !t.trim().is_empty()),
        "action_start" | "tool_prep" => data["kind"] != "todo" && data["name"] != "todo",
        "message" => data["role"] == "assistant" && data["text"].as_str().is_some_and(|t| !t.trim().is_empty()),
        _ => false,
    }
}

/// React `shortPilotModelLabel`: the model part of `provider:model`, its last path part, cut
/// to 26 characters plus "…" over 28.
pub fn short_model_label(driver: &str) -> String {
    let raw = driver.trim();
    if raw.is_empty() {
        return String::new();
    }
    let model = raw.split_once(':').map_or(raw, |(_, m)| m);
    let leaf = model.rsplit('/').next().filter(|l| !l.is_empty()).unwrap_or(model);
    if leaf.chars().count() > 28 { format!("{}…", leaf.chars().take(26).collect::<String>()) } else { leaf.to_owned() }
}

/// React `formatBusyElapsed`: "12s", "3m 4s", "3m", "1h 2m", "1h". Negative is empty.
pub fn format_elapsed(ms: i64) -> String {
    if ms < 0 {
        return String::new();
    }
    let sec = ms / 1000;
    if sec < 60 {
        return format!("{sec}s");
    }
    let (min, rem) = (sec / 60, sec % 60);
    if min < 60 {
        return if rem > 0 { format!("{min}m {rem}s") } else { format!("{min}m") };
    }
    let (hr, m) = (min / 60, min % 60);
    if m > 0 { format!("{hr}h {m}m") } else { format!("{hr}h") }
}

/// The waiting line of a live turn (React `deriveBusyProgress`): with a hint and no running
/// tool, "Waiting on <model>… · 12s · <hint>"; with no progress signal yet, "Waiting on
/// <model>… · 12s". The time shows from one second. `None` when the turn shows progress and
/// has no hint: the live line then names its work.
pub fn waiting_line(model: &str, elapsed_ms: Option<i64>, hint: Option<&str>, signal: bool, running_tool: bool) -> Option<String> {
    // `waitHintForBusyProgress`: a provider failure hint goes once the turn shows progress.
    let hint = hint.map(str::trim).filter(|h| !h.is_empty()).filter(|h| !(signal && is_provider_failure(h)));
    let show_hint = hint.is_some() && !running_tool;
    if !show_hint && signal {
        return None;
    }
    let model = short_model_label(model);
    let who = if model.is_empty() { "Waiting on provider".to_owned() } else { format!("Waiting on {model}") };
    let mut line = match elapsed_ms.filter(|&ms| ms >= 1000) {
        Some(ms) => format!("{who}… · {}", format_elapsed(ms)),
        None => format!("{who}…"),
    };
    if show_hint && let Some(h) = hint {
        line.push_str(" · ");
        line.push_str(h);
    }
    Some(line)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn hint_is_cut_at_72() {
        assert_eq!(truncate_hint("   "), None);
        assert_eq!(truncate_hint(" rate limited ").as_deref(), Some("rate limited"));
        let long = "x".repeat(73);
        let cut = truncate_hint(&long).unwrap();
        assert_eq!(cut.chars().count(), 71);
        assert!(cut.ends_with('…'));
        assert_eq!(truncate_hint(&"é".repeat(72)).unwrap().chars().count(), 72);
    }

    #[test]
    fn notice_kinds() {
        assert!(shows_wait_hint(None));
        assert!(shows_wait_hint(Some("resume_cap")));
        assert!(!shows_wait_hint(Some("info")));
        assert!(is_stop_notice(Some("steer_dropped")));
        assert!(!is_stop_notice(Some("implement_unverified")));
    }

    #[test]
    fn provider_failure_shape() {
        assert!(is_provider_failure("driver openrouter:deepseek failed"));
        assert!(is_provider_failure("Driver x failed: 500"));
        assert!(!is_provider_failure("driver failed"));
        assert!(!is_provider_failure("driver x failedness"));
        assert!(!is_provider_failure("rate limited, retry in 5s"));
        assert!(!should_latch("driver x failed", true, false));
        assert!(!should_latch("driver x failed", false, true));
        assert!(should_latch("driver x failed", false, false));
        assert!(should_latch("rate limited", true, true));
    }

    #[test]
    fn model_label() {
        assert_eq!(short_model_label("openrouter:deepseek/deepseek-v4"), "deepseek-v4");
        assert_eq!(short_model_label(""), "");
        assert_eq!(short_model_label("a:b:c"), "b:c");
        assert_eq!(short_model_label(&format!("p:{}", "m".repeat(29))).chars().count(), 27);
    }

    #[test]
    fn elapsed_text() {
        assert_eq!(format_elapsed(999), "0s");
        assert_eq!(format_elapsed(61_000), "1m 1s");
        assert_eq!(format_elapsed(120_000), "2m");
        assert_eq!(format_elapsed(3_660_000), "1h 1m");
        assert_eq!(format_elapsed(-1), "");
    }

    #[test]
    fn waiting_line_rules() {
        // No signal yet: wait on the model, with the time from one second.
        assert_eq!(waiting_line("p:m", Some(500), None, false, false).as_deref(), Some("Waiting on m…"));
        assert_eq!(waiting_line("", Some(12_000), None, false, false).as_deref(), Some("Waiting on provider… · 12s"));
        // A hint shows also after progress, unless a tool runs.
        assert_eq!(waiting_line("p:m", Some(3_000), Some("rate limited"), true, false).as_deref(), Some("Waiting on m… · 3s · rate limited"));
        assert_eq!(waiting_line("p:m", None, Some("rate limited"), true, true), None);
        // A provider failure hint goes after progress.
        assert_eq!(waiting_line("p:m", None, Some("driver x failed"), true, false), None);
        assert_eq!(waiting_line("p:m", None, None, true, false), None);
    }

    #[test]
    fn progress_frames() {
        assert!(is_progress("message_delta", &json!({})));
        assert!(!is_progress("thinking", &json!({"text": ""})));
        assert!(!is_progress("thinking", &json!({"text": " \n"})));
        assert!(is_progress("thinking", &json!({"text": " ", "delta": true})));
        assert!(!is_progress("notice", &json!({})));
        assert!(is_signal("action_start", &json!({"kind": "read_file"})));
        assert!(!is_signal("action_start", &json!({"kind": "todo"})));
        assert!(!is_signal("thinking", &json!({"text": "  "})));
    }
}
