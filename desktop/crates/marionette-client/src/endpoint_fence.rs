//! The endpoint fence of the device routes (React `lib/deviceAccess.ts` `DeviceAccessClient`).
//!
//! React sends `X-Harness-Protocol: 1` on `GET /api/endpoint` and on each `/api/devices` request.
//! After the endpoint reply it also sends `X-Harness-Endpoint` and `X-Harness-Boot`, so a request
//! after a backend restart gets HTTP 409 `boot_mismatch` (backend `harness/api/endpoint.py`), and
//! the page asks the user to open it again. Here the pin is kept for each backend base URL. The
//! discovery request (`GET /api/endpoint`) never sends the pin, as a new React client does not, so
//! a page that opens again pins the new boot.

use std::collections::HashMap;
use std::sync::{Mutex, OnceLock};

use serde_json::Value;

/// The discovery path.
pub const ENDPOINT: &str = "/api/endpoint";
/// The fenced routes.
const DEVICES: &str = "/api/devices";

/// The endpoint and boot ids of each backend base URL.
fn pins() -> &'static Mutex<HashMap<String, (String, String)>> {
    static PINS: OnceLock<Mutex<HashMap<String, (String, String)>>> = OnceLock::new();
    PINS.get_or_init(Mutex::default)
}

/// The path without its query.
fn route(path: &str) -> &str {
    path.split(['?', '#']).next().unwrap_or(path)
}

/// Is `path` a fenced device route?
fn fenced(path: &str) -> bool {
    let r = route(path);
    r == ENDPOINT || r == DEVICES || r.starts_with("/api/devices/")
}

/// The fence headers of a request to `path` on backend `base`.
pub fn headers(base: &str, path: &str) -> Vec<(&'static str, String)> {
    if !fenced(path) {
        return Vec::new();
    }
    let mut out = vec![("X-Harness-Protocol", "1".to_owned())];
    if route(path) != ENDPOINT
        && let Some((endpoint, boot)) = pins().lock().ok().and_then(|p| p.get(base).cloned())
    {
        out.push(("X-Harness-Endpoint", endpoint));
        out.push(("X-Harness-Boot", boot));
    }
    out
}

/// Keeps the pin of a good `GET /api/endpoint` reply (React `connect`: protocol 1, the two ids
/// and the `endpoint_fence_v1` capability). Another reply leaves the pin as it is.
pub fn learn(base: &str, path: &str, reply: &Value) {
    if route(path) != ENDPOINT {
        return;
    }
    let id = |k: &str| reply[k].as_str().filter(|s| !s.is_empty()).map(str::to_owned);
    let fence = reply["capabilities"].as_array().is_some_and(|c| c.iter().any(|v| v == "endpoint_fence_v1"));
    if reply["protocol_version"] == 1
        && fence
        && let (Some(endpoint), Some(boot)) = (id("endpoint_id"), id("boot_id"))
        && let Ok(mut p) = pins().lock()
    {
        p.insert(base.to_owned(), (endpoint, boot));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn names(h: &[(&str, String)]) -> Vec<String> {
        h.iter().map(|(k, v)| format!("{k}={v}")).collect()
    }

    #[test]
    fn other_routes_get_no_fence() {
        assert!(headers("http://a", "/api/sessions").is_empty());
        assert!(headers("http://a", "/api/devicesx").is_empty());
    }

    #[test]
    fn devices_send_the_pin_after_discovery_and_discovery_never_does() {
        let base = "http://fence-test";
        // Before discovery: the protocol header only.
        assert_eq!(names(&headers(base, "/api/devices")), ["X-Harness-Protocol=1"]);
        let reply = json!({"ok": true, "protocol_version": 1, "endpoint_id": "e1", "boot_id": "b1", "capabilities": ["endpoint_fence_v1"]});
        learn(base, "/api/endpoint", &reply);
        assert_eq!(names(&headers(base, "/api/devices/abc/revoke")), ["X-Harness-Protocol=1", "X-Harness-Endpoint=e1", "X-Harness-Boot=b1"]);
        assert_eq!(names(&headers(base, "/api/devices?x=1")), ["X-Harness-Protocol=1", "X-Harness-Endpoint=e1", "X-Harness-Boot=b1"]);
        // Discovery sends no pin, so a new boot can pin again.
        assert_eq!(names(&headers(base, "/api/endpoint")), ["X-Harness-Protocol=1"]);
        learn(base, "/api/endpoint", &json!({"protocol_version": 1, "endpoint_id": "e1", "boot_id": "b2", "capabilities": ["endpoint_fence_v1"]}));
        assert_eq!(names(&headers(base, "/api/devices")), ["X-Harness-Protocol=1", "X-Harness-Endpoint=e1", "X-Harness-Boot=b2"]);
        // A reply without the fence capability changes nothing.
        learn(base, "/api/endpoint", &json!({"protocol_version": 1, "endpoint_id": "e9", "boot_id": "b9", "capabilities": []}));
        assert_eq!(names(&headers(base, "/api/devices")), ["X-Harness-Protocol=1", "X-Harness-Endpoint=e1", "X-Harness-Boot=b2"]);
        // Another backend has its own pin.
        assert_eq!(names(&headers("http://other", "/api/devices")), ["X-Harness-Protocol=1"]);
    }
}
