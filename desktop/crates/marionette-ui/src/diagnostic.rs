//! The operational diagnostic: the one current explanation of an application failure, as the
//! React renderer keeps it (`lib/operationalDiagnostic.ts`, `lib/operationalDiagnosticBus.ts`,
//! `lib/transportFailure.ts`). The app publishes one for a failed `GET`, post or stream, and for
//! the diagnostic of `GET /api/diagnostics`. The header draws it (`ConversationHeader.tsx`): a
//! recovery button, the trace id and the error pill.
//!
//! The value is in `Shell::diagnostic`. Only the app sets it.

use serde_json::Value;

pub const TRANSPORT_HTTP: &str = "transport_http";
pub const TRANSPORT_UNCERTAIN: &str = "transport_uncertain";
pub const TRANSPORT_BUSY: &str = "transport_busy";
pub const AUTH_FAILURE: &str = "provider_auth_failure";
pub const MALFORMED_DIAGNOSTIC_WIRE: &str = "malformed_diagnostic_wire";

/// `GET /api/diagnostics`.
pub const DIAGNOSTICS: &str = "/api/diagnostics";

const SUMMARY_MAX: usize = 160;
const DETAIL_MAX: usize = 280;

const SCOPES: &[&str] = &[
    "desktop_bridge",
    "transport",
    "backend",
    "conversation",
    "workspace",
    "projects",
    "sessions",
    "prompt_queue",
    "config",
    "update",
    "panel",
];

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Severity {
    Info,
    Warning,
    Error,
}

impl Severity {
    fn parse(s: &str) -> Option<Self> {
        match s {
            "info" => Some(Self::Info),
            "warning" => Some(Self::Warning),
            "error" => Some(Self::Error),
            _ => None,
        }
    }
}

/// `DiagnosticRecovery`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Recovery {
    None,
    Retry(String),
    Relaunch(String),
}

impl Recovery {
    pub fn label(&self) -> Option<&str> {
        match self {
            Self::None => None,
            Self::Retry(l) | Self::Relaunch(l) => Some(l),
        }
    }
}

/// `OperationalDiagnostic`.
#[derive(Clone, Debug, PartialEq)]
pub struct Diagnostic {
    pub id: String,
    pub scope: String,
    pub operation: String,
    pub code: Option<String>,
    pub summary: String,
    pub detail: Option<String>,
    pub severity: Severity,
    pub retryable: bool,
    pub recovery: Recovery,
    pub session_id: Option<String>,
    pub repo: Option<String>,
    pub correlation_id: Option<String>,
}

/// The ids of new diagnostics (`newDiagnosticId`).
static NEXT_ID: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(1);

fn new_id() -> String {
    format!("diag-{}", NEXT_ID.fetch_add(1, std::sync::atomic::Ordering::Relaxed))
}

/// `sanitizeDiagnosticText`: no carriage returns, secret-like words redacted, at most `max`
/// characters (an ellipsis ends a cut text).
pub fn sanitize(text: &str, max: usize) -> String {
    let text = text.replace('\r', "");
    let redacted = redact(&text);
    if redacted.chars().count() <= max {
        return redacted;
    }
    let cut: String = redacted.chars().take(max.saturating_sub(1)).collect();
    format!("{}…", cut.trim_end())
}

/// The `SECRET_LIKE` rule of React: a bearer token, `sk-` keys, Google, GitHub and Slack keys, JWTs
/// and `api_key=`, `authorization:`, `x-harness-token:` values.
fn redact(text: &str) -> String {
    let lower = text.to_ascii_lowercase();
    let mut out = String::with_capacity(text.len());
    let (mut i, mut before) = (0, ' ');
    while let Some(c) = text[i..].chars().next() {
        let secret = secret_len(&lower[i..], !before.is_ascii_alphanumeric());
        if secret > 0 {
            out.push_str("[redacted]");
        } else {
            out.push(c);
        }
        i += if secret > 0 { secret } else { c.len_utf8() };
        before = c;
    }
    out
}

/// The bytes of the secret at the start of `s` (lower case), or 0. `edge`: no letter or digit is
/// before it.
fn secret_len(s: &str, edge: bool) -> usize {
    // The end of the word after the white space at the start of `rest`.
    let word_end = |rest: &str| {
        let word = rest.trim_start();
        s.len() - word.len() + word.find(char::is_whitespace).unwrap_or(word.len())
    };
    if let Some(rest) = s.strip_prefix("bearer").filter(|r| r.starts_with(char::is_whitespace) && !r.trim_start().is_empty()) {
        return word_end(rest);
    }
    let key = ["api_key", "api-key", "apikey", "x-harness-token", "authorization"].iter().find_map(|k| s.strip_prefix(k));
    if let Some(value) = key.and_then(|r| r.trim_start().strip_prefix([':', '='])) {
        let end = word_end(value);
        // `Authorization: Basic abc`: the secret comes after its scheme.
        let scheme = ["bearer", "basic"].contains(&value[..value.len() - (s.len() - end)].trim_start());
        return if scheme { word_end(&s[end..]) } else { end };
    }
    let name = |c: char| c.is_ascii_alphanumeric() || matches!(c, '_' | '-');
    let run = |prefix: &str, min: usize, ok: &dyn Fn(char) -> bool| {
        let rest = s.strip_prefix(prefix)?;
        let n = rest.find(|c| !ok(c)).unwrap_or(rest.len());
        (n >= min).then_some(prefix.len() + n)
    };
    let slack = || {
        let n = run("xox", 18, &|c| name(c) || matches!(c, '%' | '+' | '/' | '='))?;
        (s.as_bytes()[4] == b'-' && s[5..n].contains(|c: char| c.is_ascii_digit())).then_some(n)
    };
    // "task-scheduler" holds `sk-` and is no key.
    let at_edge = || run("sk-", 8, &name).or_else(slack);
    run("aiza", 10, &name)
        .or_else(|| run("ghp_", 20, &name))
        .or_else(|| run("github_pat_", 20, &name))
        .or_else(|| run("eyj", 4, &|c| name(c) || c == '.').filter(|n| s[..*n].matches('.').count() >= 2))
        .or_else(|| if edge { at_edge() } else { None })
        .unwrap_or(0)
}

/// The input of `createOperationalDiagnostic`.
pub struct New<'a> {
    pub scope: &'a str,
    pub operation: &'a str,
    pub code: Option<String>,
    pub summary: &'a str,
    pub detail: Option<String>,
    pub severity: Severity,
    pub retryable: bool,
    pub recovery: Recovery,
    pub session_id: Option<String>,
    pub repo: Option<String>,
    pub correlation_id: Option<String>,
}

/// `createOperationalDiagnostic`: sanitized text and a new id. An empty correlation id is none.
pub fn create(n: New<'_>) -> Diagnostic {
    Diagnostic {
        id: new_id(),
        scope: n.scope.to_owned(),
        operation: n.operation.to_owned(),
        code: n.code,
        summary: sanitize(n.summary, SUMMARY_MAX),
        detail: n.detail.filter(|d| !d.is_empty()).map(|d| sanitize(&d, DETAIL_MAX)),
        severity: n.severity,
        retryable: n.retryable,
        recovery: n.recovery,
        session_id: n.session_id,
        repo: n.repo,
        correlation_id: n.correlation_id.filter(|c| !c.is_empty()),
    }
}

/// One failed request, read from the error text of `marionette_client`: `"<path>: HTTP <status>:
/// <message>"` for an HTTP error, else a transport error (`"GET <path>: <cause>"`).
#[derive(Clone, Debug, PartialEq)]
pub struct Failure {
    pub status: Option<u16>,
    /// React `err.message`: the `error` of the reply body, else `<path> -> <status>`, else the
    /// transport cause.
    pub message: String,
    /// The reply had an `error` string (React `isLocalActionFailure` needs it).
    pub has_error_text: bool,
}

impl Failure {
    pub fn parse(path: &str, err: &str) -> Self {
        if let Some((_, rest)) = err.split_once(": HTTP ") {
            let (status, msg) = rest.split_once(':').map(|(a, b)| (a, b.trim())).unwrap_or((rest, ""));
            if let Ok(status) = status.trim().parse::<u16>() {
                // With no `error` string in the reply, the text is the JSON of the body. Only the
                // body tells them apart: a backend error can start with `{` or `[` too.
                let dump = marionette_client::error_body(err).map_or(msg == "{}" || msg.starts_with("{\""), |b| !b["error"].is_string());
                // `read_json` says "not JSON (...)" for a reply that is not JSON.
                let has_error_text = !msg.is_empty() && !msg.starts_with("not JSON (") && !dump;
                let message = if has_error_text { msg.to_owned() } else { format!("{path} -> {status}") };
                return Self { status: Some(status), message, has_error_text };
            }
        }
        // A transport error: "GET /p: cause", "POST /p: cause", "stream /p: cause".
        let cause = err.split_once(&format!("{path}: ")).map(|(_, c)| c).unwrap_or(err);
        Self { status: None, message: cause.to_owned(), has_error_text: false }
    }

    pub fn transient(&self) -> bool {
        self.status.is_none() && transient(&self.message)
    }
}

/// `isTransientHarnessConnError`: a refused, reset, closed, broken or timed out connection. The
/// client (ureq) writes a time limit as "timeout: <phase>", where the browser says "timed out".
/// Windows gives its own text in the language of the user, so its error numbers count.
pub fn transient(message: &str) -> bool {
    let m = message.to_ascii_lowercase();
    ["econnrefused", "econnreset", "socket hang up", "epipe", "etimedout", "connection refused", "connection reset", "broken pipe", "timed out", "timeout: ",
        "connection failed", "peer disconnected", "os error 10053", "os error 10054", "os error 10060", "os error 10061"]
        .iter()
        .any(|p| m.contains(p))
}

/// How React's transport treats a failure of a path (`JSONRequestContext.failureKind`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Operational,
    /// A recognized action: a structured backend reason stays with its control.
    Action,
    /// Any HTTP answer is a result for the caller.
    Lookup,
}

/// The POST paths that React sends with `failureKind: "action"` (`lib/api.ts`, `transport.ts`
/// `WORKTREE_ACTION_PATHS`).
const ACTION_POSTS: &[&str] = &[
    "/api/session/compact",
    "/api/session/fork",
    "/api/sessions/delete",
    "/api/commands/approve",
    "/api/commands/approve-amendment",
    "/api/commands/allowed/remove",
    "/api/session/queue",
    "/api/session/queue/reorder",
    "/api/schedules/add",
    "/api/schedules/update",
    "/api/schedules/enable",
    "/api/schedules/disable",
    "/api/schedules/remove",
    "/api/schedules/run-now",
    "/api/worktrees/add",
    "/api/worktrees/remove",
    "/api/worktrees/prune",
    "/api/worktrees/prune-edit-branches",
    "/api/worktrees/max",
];

fn path_only(path: &str) -> &str {
    path.split('?').next().unwrap_or(path)
}

/// The value of query field `key` of `path`, decoded.
fn query(path: &str, key: &str) -> Option<String> {
    let q = path.split_once('?')?.1;
    q.split('&').find_map(|pair| {
        let (k, v) = pair.split_once('=')?;
        (k == key).then(|| decode(v)).filter(|v| !v.is_empty())
    })
}

fn decode(v: &str) -> String {
    let b = v.as_bytes();
    let mut out = Vec::with_capacity(b.len());
    let mut i = 0;
    while i < b.len() {
        if b[i] == b'%' && i + 2 < b.len() && b[i + 1..i + 3].iter().all(u8::is_ascii_hexdigit) {
            if let Ok(n) = u8::from_str_radix(&v[i + 1..i + 3], 16) {
                out.push(n);
                i += 3;
                continue;
            }
        }
        out.push(if b[i] == b'+' { b' ' } else { b[i] });
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// The kind of a request (`requestContext`).
pub fn kind(method: &str, path: &str) -> Kind {
    let p = path_only(path);
    // The Processes card shows a refused Stop or move itself (`failureKind: "lookup"`).
    let local = method == "POST" && ["/api/processes/background", "/api/processes/stop"].contains(&p);
    if local || (method == "GET" && p == "/api/file/resolve") {
        return Kind::Lookup;
    }
    if (method == "POST" && ACTION_POSTS.contains(&p)) || (method == "GET" && p == "/api/session/queue") {
        return Kind::Action;
    }
    Kind::Operational
}

/// The 409 codes of a read that a session switch supersedes (`SWITCH_RACE_CODES`).
const SWITCH_RACE_CODES: &[&str] = &["session_changed", "view_changed", "input_session_changed"];

const CONTEXT_USAGE: &str = "/api/context/usage";

/// Does the good reply `v` of a `GET` of `path` end the warning `d`? A usage read ends the warning
/// of a failed one of the same session.
pub fn repaired_by(d: &Diagnostic, path: &str, v: &Value) -> bool {
    path_only(path) == CONTEXT_USAGE
        && v["available"] == true
        && d.scope == "transport"
        && d.operation == "context_usage"
        && d.session_id.is_some()
        && d.session_id.as_deref() == v["session_id"].as_str()
}

/// `publishTransportFailure`: the diagnostic of a failed request, or none when React keeps it
/// local. `method` is `GET`, `POST` or `STREAM`. `body` is the post body. The backend `code` of
/// the reply comes from `marionette_client::error_code`.
pub fn from_failure(method: &str, path: &str, body: Option<&Value>, err: &str) -> Option<Diagnostic> {
    // Desktop calls go to Electron, not to the transport.
    if path.starts_with("/bridge/") || err == marionette_client::PENDING {
        return None;
    }
    // The job reads of the Jobs panel: React sends them through `MetadataClient`, which never
    // publishes. The panel shows its own failure. A 409 `view_changed` comes after each view
    // refresh, until the panel reads the new view.
    if path_only(path).starts_with("/api/jobs/metadata") {
        return None;
    }
    let f = Failure::parse(path, err);
    let code = marionette_client::error_code(err);
    // `isInputFailure`: an input failure stays with the composer.
    if code.starts_with("input_") {
        return None;
    }
    // `isSupersededBySwitch`.
    if f.status == Some(409) && (SWITCH_RACE_CODES.contains(&code.as_str()) || f.message == "session changed or missing") {
        return None;
    }
    match kind(if method == "STREAM" { "GET" } else { method }, path) {
        Kind::Action if f.has_error_text && matches!(f.status, Some(400 | 409 | 422)) => return None,
        // `isLocalActionFailure`: a queue store fault is a result of the queue action.
        Kind::Action if f.has_error_text && f.status == Some(503) && matches!(code.as_str(), "queue_write_failed" | "queue_read_failed") => return None,
        Kind::Lookup if f.status.is_some() => return None,
        _ => {}
    }
    let operation = match method {
        "POST" => "postJSON",
        "STREAM" => "stream",
        _ if path_only(path) == CONTEXT_USAGE => "context_usage",
        _ => "getJSON",
    };
    let field = |k: &str| body.and_then(|b| b.get(k)).and_then(Value::as_str).filter(|v| !v.is_empty()).map(str::to_owned);
    let session_id = field("session_id").or_else(|| field("session")).or_else(|| query(path, "session")).or_else(|| query(path, "session_id"));
    let repo = field("repo").or_else(|| query(path, "repo"));
    let status = f.status.map(|s| format!(" (HTTP {s})")).unwrap_or_default();
    if f.transient() {
        return Some(create(New {
            scope: "transport",
            operation,
            code: Some(TRANSPORT_UNCERTAIN.into()),
            summary: "Backend connection is uncertain",
            detail: Some(sanitize(&format!("{}{status}", f.message), DETAIL_MAX)),
            severity: Severity::Warning,
            retryable: true,
            recovery: Recovery::Retry("Retry".into()),
            session_id,
            repo,
            // The transport passes the reply's correlation id, which a failed request has not.
            correlation_id: None,
        }));
    }
    Some(create(New {
        scope: "transport",
        operation,
        code: Some(TRANSPORT_HTTP.into()),
        summary: "Request failed",
        detail: Some(sanitize(&format!("{path}: {}{status}", f.message), DETAIL_MAX)),
        severity: Severity::Error,
        retryable: true,
        recovery: Recovery::Retry("Retry".into()),
        session_id,
        repo,
        correlation_id: None,
    }))
}

/// The result of `parseBackendDiagnostic`.
#[derive(Clone, Debug, PartialEq)]
pub enum Parsed {
    Absent,
    Invalid(String),
    Ok(Diagnostic),
}

fn wire_bool(v: &Value) -> Option<bool> {
    match v {
        Value::Null => Some(false),
        Value::Bool(b) => Some(*b),
        Value::Number(n) if n.as_f64() == Some(1.0) => Some(true),
        Value::Number(n) if n.as_f64() == Some(0.0) => Some(false),
        Value::String(s) => match s.trim().to_ascii_lowercase().as_str() {
            "1" | "true" | "yes" | "on" => Some(true),
            "0" | "false" | "no" | "off" | "" => Some(false),
            _ => None,
        },
        _ => None,
    }
}

fn wire_recovery(v: &Value) -> Option<Recovery> {
    if v.is_null() {
        return Some(Recovery::None);
    }
    let o = v.as_object()?;
    let label = || o.get("label").and_then(Value::as_str).map(str::trim).filter(|l| !l.is_empty()).map(|l| sanitize(l, 80));
    match o.get("kind").and_then(Value::as_str) {
        Some("none") => Some(Recovery::None),
        Some("retry") => label().map(Recovery::Retry),
        Some("relaunch") => label().map(Recovery::Relaunch),
        _ => None,
    }
}

/// `parseBackendDiagnostic` of the `diagnostic` of `GET /api/diagnostics`. `correlation` is the
/// global correlation id, for a diagnostic with none of its own (`getCorrelationId`).
pub fn parse_backend(wire: &Value, correlation: &str) -> Parsed {
    if wire.is_null() {
        return Parsed::Absent;
    }
    let Some(bag) = wire.as_object() else {
        return Parsed::Invalid("diagnostic wire must be an object".into());
    };
    let text_of = |v: &Value| match v {
        Value::String(s) => s.clone(),
        other => other.to_string(),
    };
    let present = ["summary", "scope", "operation", "severity"]
        .iter()
        .any(|k| bag.get(*k).is_some_and(|v| !v.is_null() && !text_of(v).trim().is_empty()));
    if !present {
        return Parsed::Absent;
    }
    let s = |k: &str| bag.get(k).and_then(Value::as_str).map(str::trim).unwrap_or("").to_owned();
    let summary = s("summary");
    if summary.is_empty() {
        return Parsed::Invalid("summary required".into());
    }
    let operation = s("operation");
    if operation.is_empty() {
        return Parsed::Invalid("operation required".into());
    }
    let scope = bag.get("scope").and_then(Value::as_str).unwrap_or("");
    if !SCOPES.contains(&scope) {
        return Parsed::Invalid("scope must be a known DiagnosticScope".into());
    }
    let Some(severity) = bag.get("severity").and_then(Value::as_str).and_then(Severity::parse) else {
        return Parsed::Invalid("severity must be info|warning|error".into());
    };
    let null = Value::Null;
    let Some(retryable) = wire_bool(bag.get("retryable").unwrap_or(&null)) else {
        return Parsed::Invalid("retryable must be a boolean-like value".into());
    };
    let Some(recovery) = wire_recovery(bag.get("recovery").unwrap_or(&null)) else {
        return Parsed::Invalid("recovery must be none|retry|relaunch with label".into());
    };
    if let Some(v) = bag.get("dataSafe").filter(|v| !v.is_null()) {
        if wire_bool(v).is_none() {
            return Parsed::Invalid("dataSafe must be boolean-like".into());
        }
    }
    let mut strings: Vec<Option<String>> = Vec::new();
    for (key, name) in [("sessionId", "sessionId"), ("repo", "repo"), ("jobId", "jobId"), ("taskId", "taskId"), ("code", "code"), ("detail", "detail"), ("id", "id"), ("correlation_id", "correlation_id")] {
        match bag.get(key) {
            None | Some(Value::Null) => strings.push(None),
            Some(Value::String(v)) => strings.push(Some(v.trim().to_owned()).filter(|v| !v.is_empty())),
            Some(_) => return Parsed::Invalid(format!("{name} must be a string")),
        }
    }
    if let Some(v) = bag.get("createdAt").filter(|v| !v.is_null()) {
        if !v.as_f64().is_some_and(f64::is_finite) {
            return Parsed::Invalid("createdAt must be a finite number".into());
        }
    }
    let [session_id, repo, _job, _task, code, detail, id, corr]: [Option<String>; 8] = strings.try_into().unwrap_or_default();
    let mut d = create(New {
        scope,
        operation: &operation,
        code,
        summary: &summary,
        detail,
        severity,
        retryable,
        recovery,
        session_id,
        repo,
        correlation_id: corr.or_else(|| Some(correlation.to_owned())),
    });
    if let Some(id) = id {
        d.id = id;
    }
    Parsed::Ok(d)
}

/// `malformedBackendDiagnostic`.
pub fn malformed(reason: &str) -> Diagnostic {
    let reason = if reason.trim().is_empty() { "invalid diagnostic fields" } else { reason.trim() };
    create(New {
        scope: "backend",
        operation: "diagnostics",
        code: Some(MALFORMED_DIAGNOSTIC_WIRE.into()),
        summary: "Backend diagnostic payload was malformed",
        detail: Some(sanitize(reason, DETAIL_MAX)),
        severity: Severity::Warning,
        retryable: true,
        recovery: Recovery::Retry("Retry".into()),
        session_id: None,
        repo: None,
        correlation_id: None,
    })
}

/// `sameRoot`.
pub fn same_root(a: &Diagnostic, b: &Diagnostic) -> bool {
    if a.id == b.id {
        return true;
    }
    a.code.is_some() && a.code == b.code && a.scope == b.scope && a.operation == b.operation
}

fn uncertain(d: &Diagnostic) -> bool {
    matches!(d.code.as_deref(), Some(TRANSPORT_UNCERTAIN | TRANSPORT_BUSY))
}

/// `nextDiagnostic`: busy or uncertain transport does not erase a known failure.
pub fn next(current: Option<Diagnostic>, incoming: Option<Diagnostic>) -> Option<Diagnostic> {
    match (current, incoming) {
        (current, None) => current,
        (None, incoming) => incoming,
        (Some(c), Some(i)) if uncertain(&i) && !uncertain(&c) => Some(c),
        (_, incoming) => incoming,
    }
}

/// `resolveRepaired`: a successful retry clears only the diagnostic it repaired.
pub fn resolve_repaired(current: Option<Diagnostic>, repaired: &Diagnostic) -> Option<Diagnostic> {
    current.filter(|c| !same_root(c, repaired))
}

/// `belongsToActiveScope`.
pub fn belongs_to(d: &Diagnostic, session: Option<&str>, repo: Option<&str>) -> bool {
    if d.session_id.as_deref().is_some_and(|s| Some(s) != session) {
        return false;
    }
    if d.repo.as_deref().is_some_and(|r| Some(r) != repo) {
        return false;
    }
    true
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn http_failure_is_an_error_with_retry() {
        let d = from_failure("GET", "/api/sessions?all=1&limit=200", None, "/api/sessions?all=1&limit=200: HTTP 500: bank failed").unwrap();
        assert_eq!(d.severity, Severity::Error);
        assert_eq!(d.summary, "Request failed");
        assert_eq!(d.detail.as_deref(), Some("/api/sessions?all=1&limit=200: bank failed (HTTP 500)"));
        assert_eq!(d.recovery, Recovery::Retry("Retry".into()));
        assert_eq!(d.code.as_deref(), Some(TRANSPORT_HTTP));
        assert!(d.correlation_id.is_none());
    }

    #[test]
    fn body_without_error_uses_path_and_status() {
        let f = Failure::parse("/api/x", r#"/api/x: HTTP 500: {"ok":false}"#);
        assert_eq!(f.message, "/api/x -> 500");
        assert!(!f.has_error_text);
        let f = Failure::parse("/api/x", "/api/x: HTTP 500: [Errno 2] No such file");
        assert_eq!((f.message.as_str(), f.has_error_text), ("[Errno 2] No such file", true));
        let f = Failure::parse("/api/x", "/api/x: HTTP 502: not JSON (bad): <html>");
        assert_eq!((f.status, f.message.as_str(), f.has_error_text), (Some(502), "/api/x -> 502", false));
    }

    #[test]
    fn transient_failure_is_a_warning() {
        let d = from_failure("GET", "/api/x", None, "GET /api/x: io: Connection refused (os error 61)").unwrap();
        assert_eq!(d.severity, Severity::Warning);
        assert_eq!(d.code.as_deref(), Some(TRANSPORT_UNCERTAIN));
        let reset = "GET /api/x: io: An existing connection was forcibly closed by the remote host. (os error 10054)";
        assert_eq!(from_failure("GET", "/api/x", None, reset).unwrap().severity, Severity::Warning);
        assert_eq!(from_failure("POST", "/api/x", None, "POST /api/x: io: Peer disconnected").unwrap().severity, Severity::Warning);
        // The ureq text of a time limit. Before, it published a red "Request failed".
        let d = from_failure("POST", "/api/models/toggle", None, "POST /api/models/toggle: timeout: global").unwrap();
        assert_eq!(d.severity, Severity::Warning);
        assert_eq!(d.code.as_deref(), Some(TRANSPORT_UNCERTAIN));
    }

    #[test]
    fn local_failures_do_not_publish() {
        assert!(from_failure("POST", "/bridge/desktop/pickFolder", None, "x: HTTP 500: no").is_none());
        assert!(from_failure("GET", "/api/x", None, marionette_client::PENDING).is_none());
        assert!(from_failure("POST", "/api/x", None, "/api/x: HTTP 409: session changed or missing").is_none());
        let stale = "/api/jobs/metadata/local?scope=all&view_generation=a";
        assert!(from_failure("GET", stale, None, &format!("{stale}: HTTP 409: not JSON (bad): ")).is_none());
        assert!(from_failure("POST", "/api/jobs/metadata/view/refresh", None, "/api/jobs/metadata/view/refresh: HTTP 500: x").is_none());
        assert!(from_failure("POST", "/api/session/fork", None, "/api/session/fork: HTTP 409: busy").is_none());
        assert!(from_failure("POST", "/api/session/fork", None, "/api/session/fork: HTTP 500: busy").is_some());
        // "Not enough history to compact yet" is a row in the chat, not a failure of the app.
        assert!(from_failure("POST", "/api/session/compact", None, "/api/session/compact: HTTP 409: below_min_compactable").is_none());
        assert!(from_failure("GET", "/api/file/resolve?path=a", None, "/api/file/resolve?path=a: HTTP 404: no").is_none());
    }

    /// An error with a kept body, as the client gives it for a failed reply.
    fn coded(path: &str, body: Value) -> String {
        marionette_client::fixture_frames(path, body).unwrap_err()
    }

    #[test]
    fn backend_codes_keep_input_and_switch_failures_local() {
        let e = coded("/api/chat", json!({"__status": 400, "error": "empty input", "code": "input_empty"}));
        assert!(from_failure("POST", "/api/chat", None, &e).is_none());
        for code in ["session_changed", "view_changed", "input_session_changed"] {
            let e = coded("/api/transcript", json!({"__status": 409, "error": format!("gone {code}"), "code": code}));
            assert!(from_failure("GET", "/api/transcript", None, &e).is_none(), "{code}");
        }
        // A switch code with another status still publishes.
        let e = coded("/api/transcript2", json!({"__status": 500, "error": "x", "code": "session_changed"}));
        assert!(from_failure("GET", "/api/transcript2", None, &e).is_some());
        // Another 409 code still publishes.
        let e = coded("/api/other", json!({"__status": 409, "error": "full", "code": "lease_exhausted"}));
        assert!(from_failure("GET", "/api/other", None, &e).is_some());
        // A queue store fault of the queue action stays local, other 503s publish.
        let e = coded("/api/session/queue", json!({"__status": 503, "error": "disk", "code": "queue_write_failed"}));
        assert!(from_failure("POST", "/api/session/queue", None, &e).is_none());
        let e = coded("/api/session/queue/reorder", json!({"__status": 503, "error": "disk", "code": "other"}));
        assert!(from_failure("POST", "/api/session/queue/reorder", None, &e).is_some());
    }

    #[test]
    fn scope_comes_from_query_or_body() {
        let d = from_failure("GET", "/api/config?session_id=ab%20c", None, "/api/config?session_id=ab%20c: HTTP 500: x").unwrap();
        assert_eq!(d.session_id.as_deref(), Some("ab c"));
        let d = from_failure("POST", "/api/p", Some(&json!({"session_id": "s1", "repo": "/r"})), "/api/p: HTTP 500: x").unwrap();
        assert_eq!((d.session_id.as_deref(), d.repo.as_deref()), (Some("s1"), Some("/r")));
        assert!(belongs_to(&d, Some("s1"), Some("/r")));
        assert!(!belongs_to(&d, Some("s2"), Some("/r")));
    }

    #[test]
    fn next_and_repair() {
        let err = from_failure("GET", "/a", None, "/a: HTTP 500: x").unwrap();
        let warn = from_failure("GET", "/a", None, "GET /a: connection reset").unwrap();
        assert_eq!(next(Some(err.clone()), Some(warn.clone())), Some(err.clone()));
        assert_eq!(next(Some(warn.clone()), Some(err.clone())), Some(err.clone()));
        assert_eq!(next(Some(err.clone()), None), Some(err.clone()));
        assert_eq!(resolve_repaired(Some(err.clone()), &err), None);
        let other = malformed("bad");
        assert_eq!(resolve_repaired(Some(other.clone()), &err), Some(other));
    }

    #[test]
    fn backend_wire() {
        assert_eq!(parse_backend(&Value::Null, ""), Parsed::Absent);
        assert_eq!(parse_backend(&json!({"detail": "x"}), ""), Parsed::Absent);
        assert!(matches!(parse_backend(&json!([1]), ""), Parsed::Invalid(_)));
        assert!(matches!(parse_backend(&json!({"summary": "s", "operation": "o", "scope": "nope", "severity": "error"}), ""), Parsed::Invalid(_)));
        let Parsed::Ok(d) = parse_backend(&json!({"summary": "Driver down", "operation": "driver", "scope": "backend", "severity": "error", "recovery": {"kind": "retry", "label": "Retry"}}), "c-1") else {
            panic!()
        };
        assert_eq!(d.correlation_id.as_deref(), Some("c-1"));
        assert_eq!(d.recovery, Recovery::Retry("Retry".into()));
        let Parsed::Ok(d) = parse_backend(&json!({"summary": "x", "operation": "o", "scope": "backend", "severity": "warning", "correlation_id": "own"}), "c-1") else { panic!() };
        assert_eq!(d.correlation_id.as_deref(), Some("own"));
        assert!(matches!(parse_backend(&json!({"summary": "x", "operation": "o", "scope": "backend", "severity": "error", "retryable": "maybe"}), ""), Parsed::Invalid(_)));
    }

    #[test]
    fn sanitize_redacts_and_cuts() {
        assert_eq!(sanitize("Bearer abc.def ok", 100), "[redacted] ok");
        assert_eq!(sanitize("key sk-abcdefgh1 end", 100), "key [redacted] end");
        assert_eq!(sanitize("abcdef", 4), "abc…");
        for secret in ["api_key: hunter2secret", "X-Harness-Token : hunter2", "authorization=\nhunter2", "Authorization: Bearer hunter2", "sk-ant-api03-AAAA1111BBBB2222"] {
            assert_eq!(sanitize(&format!("refused ({secret} end"), 100), "refused ([redacted] end", "{secret}");
        }
        let plain = "\u{e9} the task-scheduler has no api key";
        assert_eq!(sanitize(plain, 100), plain);
    }
}
