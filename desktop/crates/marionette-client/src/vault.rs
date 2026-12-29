//! The connector vault of the Electron app (`secret-vault.cjs`): `<state>/secret-vault.enc.json`.
//! Each value is a `safeStorage` value (`crate::safe_storage`). At a backend start the secrets of
//! agent "default" go into the backend environment (`injectEnv`).

use std::collections::HashMap;
use std::path::Path;

use base64::Engine;
use base64::engine::general_purpose::STANDARD as B64;
use serde_json::Value;

/// The fixed variables of some connector fields (`ENV_BINDINGS`). `None` takes the value.
const BINDINGS: &[(&str, &[(&str, Option<&str>)])] = &[
    ("pypi::token", &[("TWINE_USERNAME", Some("__token__")), ("TWINE_PASSWORD", None), ("PYPI_TOKEN", None)]),
    ("portable-llm-wiki::WIKI_OWNER_TOKEN", &[("WIKI_OWNER_TOKEN", None)]),
    ("slack::token", &[("SLACK_BOT_TOKEN", None), ("SLACK_TOKEN", None)]),
];

/// The variables of one secret (`envBindingsFor`): the fixed ones, then
/// `<CONNECTOR>_<FIELD>` in capitals with `-` as `_`.
fn bindings(connector: &str, field: &str, value: &str) -> Vec<(String, String)> {
    let (connector, field) = (connector.trim().to_lowercase(), field.trim());
    let key = format!("{connector}::{field}");
    let mut out: Vec<(String, String)> = BINDINGS
        .iter()
        .filter(|(k, _)| *k == key)
        .flat_map(|(_, vars)| vars.iter())
        .map(|(name, lit)| ((*name).to_owned(), lit.unwrap_or(value).to_owned()))
        .collect();
    let generic = format!("{}_{}", connector.to_uppercase().replace('-', "_"), field.to_uppercase());
    if !out.iter().any(|(k, _)| *k == generic) {
        out.push((generic, value.to_owned()));
    }
    out
}

/// One value of the vault (`decryptValue`). An empty string is "no value".
fn decrypt(blob: &Value, open: &mut dyn FnMut(&[u8]) -> Result<Vec<u8>, String>) -> String {
    let Some(data) = blob["data"].as_str().and_then(|d| B64.decode(d).ok()) else { return String::new() };
    let plain = match blob["alg"].as_str() {
        Some("safeStorage") => open(&data).unwrap_or_default(),
        Some("unprotected" | "b64") => data,
        _ => Vec::new(),
    };
    String::from_utf8(plain).unwrap_or_default()
}

/// Puts the secrets of agent "default" of the vault in `state` into `target` (`injectEnv`).
/// A missing or bad vault adds nothing. The key store is read only when the agent has a value.
pub fn inject_env(state: &Path, target: &mut HashMap<String, String>) {
    inject_with(state, target, &mut |blob| crate::safe_storage::decrypt(blob));
}

fn inject_with(state: &Path, target: &mut HashMap<String, String>, open: &mut dyn FnMut(&[u8]) -> Result<Vec<u8>, String>) {
    let Ok(text) = std::fs::read_to_string(state.join("secret-vault.enc.json")) else { return };
    let Ok(store) = serde_json::from_str::<Value>(&text) else { return };
    let Some(agent) = store["agents"]["default"].as_object() else { return };
    for (connector, fields) in agent {
        let Some(fields) = fields.as_object() else { continue };
        for (field, blob) in fields {
            let value = decrypt(blob, open);
            if !value.is_empty() {
                target.extend(bindings(connector, field, &value));
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn the_default_agent_goes_into_the_environment_as_electron_does() {
        let dir = std::env::temp_dir().join(format!("mn-vault-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let store = json!({"v": 1, "agents": {
            "default": {
                "pypi": {"token": {"alg": "safeStorage", "protection": "os", "data": B64.encode(b"SEALED:pypi-value")}},
                "my-tool": {"api_key": {"alg": "unprotected", "protection": "none", "data": B64.encode(b"plain-value")}},
                "broken": {"token": {"alg": "safeStorage", "data": B64.encode(b"other")}},
            },
            "abc123": {"slack": {"token": {"alg": "unprotected", "data": B64.encode(b"not-default")}}},
        }});
        std::fs::write(dir.join("secret-vault.enc.json"), store.to_string()).unwrap();
        let mut env = HashMap::new();
        let mut opened = 0;
        inject_with(&dir, &mut env, &mut |blob| {
            opened += 1;
            blob.strip_prefix(b"SEALED:").map(<[u8]>::to_vec).ok_or_else(|| "does not open".to_owned())
        });
        let _ = std::fs::remove_dir_all(&dir);
        assert_eq!(opened, 2);
        let want: HashMap<String, String> = [
            ("TWINE_USERNAME", "__token__"),
            ("TWINE_PASSWORD", "pypi-value"),
            ("PYPI_TOKEN", "pypi-value"),
            ("MY_TOOL_API_KEY", "plain-value"),
        ]
        .into_iter()
        .map(|(k, v)| (k.to_owned(), v.to_owned()))
        .collect();
        // `PYPI_TOKEN` is both a fixed name and the generic name: it is there one time.
        assert_eq!(env, want);
    }

    #[test]
    fn no_vault_adds_nothing() {
        let mut env = HashMap::new();
        inject_with(Path::new("/nonexistent-mn-vault"), &mut env, &mut |_| panic!("no key read"));
        assert!(env.is_empty());
    }
}
