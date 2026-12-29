//! The provider lists of first-run onboarding (React `lib/onboardingProviders.ts`) and the
//! detection of `OnboardingOverlay.tsx` (`detectionFrom`, `capabilityLabel`).
//!
//! Pure functions over the rows of `GET /api/providers`. The registry wizard
//! (`features/wizard`) includes this file too (`#[path]`), so the two parts use one copy.

#![allow(dead_code)]

use serde_json::Value;

/// One row of `GET /api/providers` (`ProviderInfo`).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Provider {
    pub name: String,
    pub display_name: String,
    pub env_var: String,
    pub has_key: bool,
    pub has_env: bool,
    pub disconnected: bool,
    /// `full_stack`, `pilot_only`, `platform_worker`, or empty.
    pub worker_capability: String,
}

impl Provider {
    pub fn from_api(v: &Value) -> Option<Self> {
        let s = |k: &str| v.get(k).and_then(Value::as_str).unwrap_or_default().to_owned();
        let b = |k: &str| v.get(k).and_then(Value::as_bool).unwrap_or(false);
        let name = s("name");
        if name.is_empty() {
            return None;
        }
        Some(Self {
            name,
            display_name: s("display_name"),
            env_var: s("env_var"),
            has_key: b("has_key"),
            has_env: b("has_env"),
            disconnected: b("disconnected"),
            worker_capability: s("worker_capability"),
        })
    }

    /// `display_name || name`.
    pub fn label(&self) -> &str {
        if self.display_name.is_empty() { &self.name } else { &self.display_name }
    }
}

/// The rows of a `GET /api/providers` reply (a JSON array). None when the reply is not an array.
pub fn parse(v: &Value) -> Option<Vec<Provider>> {
    Some(v.as_array()?.iter().filter_map(Provider::from_api).collect())
}

/// `ONBOARDING_ORDER`: the first-run tile order. OpenRouter is the keys-only default.
pub const ORDER: &[&str] = &[
    "openrouter",
    "anthropic",
    "openai",
    "gemini",
    "xai",
    "deepseek",
    "opencode-go",
    "opencode-zen",
    "openai-codex",
    "nous",
    "zai",
    "minimax",
    "nvidia",
];

/// `ONBOARDING_SKIP`: too much ceremony for first run. Settings still has them.
const SKIP: &[&str] = &["cursor-cli", "bedrock"];

/// `OnboardingCopy`.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Copy {
    pub tagline: &'static str,
    pub blurb: &'static str,
    pub key_url: Option<&'static str>,
}

/// `ONBOARDING_COPY`.
const COPY: &[(&str, Copy)] = &[
    ("openrouter", Copy { tagline: "one key, many models", blurb: "Hosts hundreds of models behind a single key. Good default for new installs.", key_url: Some("https://openrouter.ai/keys") }),
    ("anthropic", Copy { tagline: "Claude models", blurb: "Direct Anthropic API. Claude for chat and agentic workers.", key_url: Some("https://console.anthropic.com/settings/keys") }),
    ("openai", Copy { tagline: "GPT-class models", blurb: "Official OpenAI API. GPT-class pilots and workers on your key.", key_url: Some("https://platform.openai.com/api-keys") }),
    ("gemini", Copy { tagline: "Gemini models", blurb: "Google AI Studio key. Gemini for chat and swarms.", key_url: Some("https://aistudio.google.com/apikey") }),
    ("xai", Copy { tagline: "Grok models", blurb: "Direct xAI API. Grok for chat and agentic workers.", key_url: Some("https://console.x.ai/") }),
    ("xai-oauth", Copy { tagline: "SuperGrok plan", blurb: "Sign in with SuperGrok. Grok runs chat and workers.", key_url: None }),
    ("deepseek", Copy { tagline: "DeepSeek models", blurb: "Direct DeepSeek API. Strong coding models at API rates.", key_url: Some("https://platform.deepseek.com/api_keys") }),
    ("opencode-go", Copy { tagline: "one subscription, many models", blurb: "OpenCode Go subscription key. Reseller catalog for chat and workers.", key_url: Some("https://opencode.ai/docs/go/") }),
    ("opencode-zen", Copy { tagline: "pay-as-you-go, including Ox Alpha", blurb: "OpenCode Zen catalog, including Ox Alpha Free. Separate from the Go subscription.", key_url: Some("https://opencode.ai/docs/zen/") }),
    ("openai-codex", Copy { tagline: "ChatGPT plan", blurb: "Paste a Codex token, or sign in later in Settings > Accounts. Both run chat and workers.", key_url: Some("https://chatgpt.com") }),
    ("nous", Copy { tagline: "Hermes / Nous Portal", blurb: "Nous Portal key or OAuth token. Hermes-class models for chat and workers.", key_url: Some("https://portal.nousresearch.com") }),
    ("zai", Copy { tagline: "GLM Coding Plan", blurb: "Z.AI Coding Plan or API key. GLM-5.2 runs chat and swarms.", key_url: Some("https://z.ai/manage-apikey/apikey-list") }),
    ("minimax", Copy { tagline: "MiniMax models", blurb: "MiniMax API key. It runs chat and swarms.", key_url: Some("https://www.minimax.io") }),
    ("nvidia", Copy { tagline: "NIM models", blurb: "NVIDIA NIM key. Hosted open models for chat and workers.", key_url: Some("https://build.nvidia.com") }),
];

const FALLBACK: Copy = Copy { tagline: "API key", blurb: "One API key runs chat and swarms. No other install.", key_url: None };

fn copy_of(name: &str) -> Option<Copy> {
    COPY.iter().find(|(n, _)| *n == name).map(|(_, c)| *c)
}

/// `onboardingCopy`.
pub fn copy(name: &str) -> Copy {
    copy_of(name).unwrap_or(FALLBACK)
}

/// `isOnboardableProvider`.
pub fn is_onboardable(p: &Provider) -> bool {
    if SKIP.contains(&p.name.as_str()) {
        return false;
    }
    match p.worker_capability.as_str() {
        "full_stack" => true,
        "" => copy_of(&p.name).is_some(),
        _ => false,
    }
}

fn rank(name: &str) -> usize {
    ORDER.iter().position(|n| *n == name).unwrap_or(99)
}

/// `onboardableProviders`: a stable sort by `ORDER` (an unknown name last).
pub fn onboardable(list: &[Provider]) -> Vec<Provider> {
    let mut v: Vec<Provider> = list.iter().filter(|p| is_onboardable(p)).cloned().collect();
    v.sort_by_key(|p| rank(&p.name));
    v
}

/// `defaultOnboardingProvider`.
pub fn default_name(list: &[Provider]) -> String {
    let v = onboardable(list);
    if v.iter().any(|p| p.name == "openrouter") {
        return "openrouter".into();
    }
    v.first().map(|p| p.name.clone()).unwrap_or_default()
}

/// `FEATURED_OAUTH_ORDER` with `FEATURED_LABELS` and the env var of `FEATURED_SYNTH`.
pub const FEATURED: &[(&str, &str, &str)] = &[
    ("openai-codex", "ChatGPT Codex", "OPENAI_CODEX_TOKEN"),
    ("anthropic", "Claude Max", "ANTHROPIC_API_KEY"),
    ("xai-oauth", "xAI SuperGrok", "XAI_OAUTH_TOKEN"),
    ("nous", "Nous Portal", "NOUS_API_KEY"),
];

pub fn is_featured(name: &str) -> bool {
    FEATURED.iter().any(|(n, _, _)| *n == name)
}

/// `featuredOAuthKind`.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum OAuthKind {
    Device,
    Pkce,
}

pub fn oauth_kind(name: &str) -> Option<OAuthKind> {
    if name == "anthropic" {
        Some(OAuthKind::Pkce)
    } else if is_featured(name) {
        Some(OAuthKind::Device)
    } else {
        None
    }
}

/// `featuredOnboardingProviders`: always the four wired OAuth providers, with the featured label.
pub fn featured(list: &[Provider]) -> Vec<Provider> {
    FEATURED
        .iter()
        .map(|(name, label, env)| match list.iter().find(|p| p.name == *name) {
            Some(p) => Provider { display_name: (*label).into(), ..p.clone() },
            None => Provider { name: (*name).into(), display_name: (*label).into(), env_var: (*env).into(), worker_capability: "full_stack".into(), ..Provider::default() },
        })
        .collect()
}

/// `keyOnboardingProviders`: onboardable providers that are not featured OAuth.
pub fn key_rows(list: &[Provider]) -> Vec<Provider> {
    onboardable(list).into_iter().filter(|p| !is_featured(&p.name)).collect()
}

/// `capabilityLabel`: plain words for `worker_capability`.
pub fn capability_label(p: &Provider) -> &'static str {
    match p.worker_capability.as_str() {
        "full_stack" => "Chat and workers",
        "pilot_only" => "Chat only",
        "platform_worker" => "Workers only",
        _ => "",
    }
}

/// `OnboardingDetection`: what first launch found before the user chooses anything.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Detection {
    /// Keys saved or in the shell environment (a disconnected env key can be turned on).
    pub keys: Vec<Provider>,
    /// The Claude Code CLI is installed but not signed in.
    pub claude_cli_installed: bool,
    /// Local model servers: `(id, label)`.
    pub local_endpoints: Vec<(String, String)>,
}

/// `detectionFrom`: the providers plus the two optional probes, each of which may fail (None).
pub fn detection(list: &[Provider], claude_cli: Option<&Value>, local: Option<&Value>) -> Detection {
    let keys = list.iter().filter(|p| p.has_key || (p.has_env && p.disconnected)).cloned().collect();
    let claude_cli_installed = claude_cli.is_some_and(|c| truthy(&c["installed"]) && !truthy(&c["authenticated"]));
    let externals = local.and_then(|l| l.get("externals")).and_then(Value::as_array).cloned().unwrap_or_default();
    let local_endpoints = externals
        .iter()
        .filter_map(|row| {
            let id = row.get("id").and_then(Value::as_str).filter(|s| !s.is_empty())?;
            let name = match (row.get("name").and_then(Value::as_str), row.get("vendor").and_then(Value::as_str)) {
                (Some(n), _) if !n.is_empty() => n.to_owned(),
                (_, Some(v)) => v.to_owned(),
                _ => "Local server".to_owned(),
            };
            let url = row.get("base_url").and_then(Value::as_str).unwrap_or_default();
            Some((id.to_owned(), if url.is_empty() { name } else { format!("{name} at {url}") }))
        })
        .collect();
    Detection { keys, claude_cli_installed, local_endpoints }
}

/// A JavaScript truthy test for the JSON values that the probes give.
fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|f| f != 0.0),
        Value::String(s) => !s.is_empty(),
        _ => true,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn p(name: &str, cap: &str) -> Provider {
        Provider { name: name.into(), display_name: name.to_uppercase(), worker_capability: cap.into(), ..Provider::default() }
    }

    #[test]
    fn order_skip_and_default() {
        let list = vec![p("cursor-cli", "pilot_only"), p("nous", "full_stack"), p("anthropic", "full_stack"), p("claude-code", "pilot_only"), p("zzz", "full_stack"), p("gemini", "")];
        let names: Vec<_> = onboardable(&list).into_iter().map(|p| p.name).collect();
        assert_eq!(names, ["anthropic", "gemini", "nous", "zzz"]);
        assert_eq!(default_name(&list), "anthropic");
        let mut with_or = list.clone();
        with_or.push(p("openrouter", "full_stack"));
        assert_eq!(default_name(&with_or), "openrouter");
        let keys: Vec<_> = key_rows(&with_or).into_iter().map(|p| p.name).collect();
        assert_eq!(keys, ["openrouter", "gemini", "zzz"]);
        assert_eq!(default_name(&[]), "");
    }

    #[test]
    fn featured_rows_are_always_four() {
        let f = featured(&[p("anthropic", "full_stack")]);
        assert_eq!(f.iter().map(|p| p.label()).collect::<Vec<_>>(), ["ChatGPT Codex", "Claude Max", "xAI SuperGrok", "Nous Portal"]);
        assert_eq!(oauth_kind("anthropic"), Some(OAuthKind::Pkce));
        assert_eq!(oauth_kind("nous"), Some(OAuthKind::Device));
        assert_eq!(oauth_kind("openai"), None);
    }

    #[test]
    fn detection_reads_each_probe() {
        let mut env = p("openai", "full_stack");
        env.has_env = true;
        env.disconnected = true;
        let list = vec![env, p("anthropic", "full_stack")];
        let local = json!({"externals": [{"id": "a", "name": "Ollama", "base_url": "http://127.0.0.1:11434"}, {"id": "", "name": "x"}, {"id": "b", "vendor": "LM Studio"}, {"id": "c"}]});
        let d = detection(&list, Some(&json!({"installed": true, "authenticated": false})), Some(&local));
        assert_eq!(d.keys.len(), 1);
        assert!(d.claude_cli_installed);
        assert_eq!(d.local_endpoints, vec![("a".into(), "Ollama at http://127.0.0.1:11434".into()), ("b".into(), "LM Studio".into()), ("c".into(), "Local server".into())]);
        let none = detection(&list, None, Some(&json!({"externals": "no"})));
        assert!(!none.claude_cli_installed && none.local_endpoints.is_empty());
    }
}
