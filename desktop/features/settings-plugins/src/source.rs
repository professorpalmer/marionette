//! The port of `lib/pluginSourceUrls.ts`: an install source is an absolute path, a git URL, an
//! https URL, or a GitHub source. `install_payload` is the body that React posts.

use marionette_ui::links::percent_decode;
use serde_json::{Map, Value, json};

/// A source that React refuses, with the React message.
#[derive(Debug, PartialEq)]
pub struct SourceError(pub String);

fn err(m: &str) -> SourceError {
    SourceError(m.to_owned())
}

const SHAPE: &str = "plugin source must be an absolute path, git URL, https URL, or GitHub source";

fn is_absolute(raw: &str) -> bool {
    let b = raw.as_bytes();
    raw.starts_with('/') || (b.len() >= 3 && b[0].is_ascii_alphabetic() && b[1] == b':' && (b[2] == b'/' || b[2] == b'\\'))
}

fn is_git_ssh(raw: &str) -> bool {
    let l = raw.to_lowercase();
    l.starts_with("git@") || l.starts_with("ssh://git@") || l.starts_with("git://")
}

fn name_char(c: char) -> bool {
    c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | '-')
}

/// `parseGitRemote`: the last two path parts of a clone URL.
fn git_remote(clone: &str) -> (Option<String>, Option<String>) {
    let t = clone.trim_end_matches('/');
    let t = t.strip_suffix(".git").unwrap_or(t);
    let mut parts = t.rsplitn(2, '/');
    let repo = parts.next().unwrap_or("");
    let rest = parts.next().unwrap_or("");
    let owner = rest.rsplit([':', '/']).next().unwrap_or("");
    let before = &rest[..rest.len() - owner.len()];
    if repo.is_empty() || owner.is_empty() || !repo.chars().all(name_char) || !owner.chars().all(name_char) || !(before.ends_with(':') || before.ends_with('/')) {
        // A remote with one path part and a colon (`host:owner/repo`) also matches in React.
        return (None, None);
    }
    (Some(owner.to_owned()), Some(repo.to_owned()))
}

/// The ref after `#`. A ref with a bad escape stays as it is.
fn decode_ref(hash: &str) -> String {
    percent_decode(hash).unwrap_or_else(|| hash.to_owned())
}

fn split_hash(raw: &str) -> (String, String) {
    match raw.rfind('#') {
        Some(i) if i > 0 => (raw[..i].to_owned(), decode_ref(&raw[i + 1..])),
        _ => (raw.to_owned(), String::new()),
    }
}

fn obj(pairs: Vec<(&str, Option<String>)>) -> Value {
    let mut m = Map::new();
    for (k, v) in pairs {
        if let Some(v) = v {
            m.insert(k.to_owned(), json!(v));
        }
    }
    Value::Object(m)
}

/// `resolvePluginSource`.
pub fn resolve(input: &str) -> Result<Value, SourceError> {
    let raw = input.trim();
    if raw.is_empty() {
        return Err(err("plugin source is required"));
    }
    let scheme = raw.split(':').next().unwrap_or("").to_lowercase();
    if matches!(scheme.as_str(), "file" | "javascript" | "data" | "ftp") {
        return Err(err("unsupported plugin source scheme"));
    }
    let s = |v: &str| Some(v.to_owned());
    if is_absolute(raw) {
        return Ok(obj(vec![("kind", s("path")), ("raw", s(raw)), ("path", s(raw))]));
    }
    if is_git_ssh(raw) {
        let (base, r) = split_hash(raw);
        let (owner, repo) = git_remote(&base);
        return Ok(obj(vec![("kind", s("git")), ("raw", s(raw)), ("cloneUrl", Some(base)), ("ref", Some(r)), ("owner", owner), ("repo", repo)]));
    }
    let lower = raw.to_lowercase();
    if lower.starts_with("http://") || lower.starts_with("https://") {
        return http(raw);
    }
    if raw.contains('\\') || raw.starts_with('.') || raw.split('/').count() != 2 {
        return Err(err(SHAPE));
    }
    let body = raw.strip_prefix("github:").unwrap_or(raw);
    let (owner, rest) = body.split_once('/').ok_or_else(|| err(SHAPE))?;
    let (repo_part, r) = match rest.find(['@', '#']) {
        Some(i) => (&rest[..i], rest[i + 1..].to_owned()),
        None => (rest, String::new()),
    };
    let owner_ok = !owner.is_empty()
        && owner.chars().all(name_char)
        && owner.chars().next().is_some_and(|c| c.is_ascii_alphanumeric())
        && owner.chars().last().is_some_and(|c| c.is_ascii_alphanumeric());
    let repo = repo_part.strip_suffix(".git").unwrap_or(repo_part);
    if !owner_ok || repo.is_empty() || !repo_part.chars().all(name_char) || (rest.contains(['@', '#']) && r.is_empty()) {
        return Err(err(SHAPE));
    }
    Ok(obj(vec![
        ("kind", s("github")),
        ("raw", s(raw)),
        ("owner", s(owner)),
        ("repo", s(repo)),
        ("ref", Some(r)),
        ("cloneUrl", Some(format!("https://github.com/{owner}/{repo}.git"))),
    ]))
}

/// `resolveHttpSource`, for the URL shapes that a user types.
fn http(raw: &str) -> Result<Value, SourceError> {
    let s = |v: &str| Some(v.to_owned());
    let (scheme, rest) = raw.split_once("://").ok_or_else(|| err("invalid plugin source URL"))?;
    let (rest, hash) = match rest.split_once('#') {
        Some((a, b)) => (a, decode_ref(b)),
        None => (rest, String::new()),
    };
    let (rest, search) = match rest.split_once('?') {
        Some((a, b)) => (a, format!("?{b}")),
        None => (rest, String::new()),
    };
    let (authority, path) = match rest.find('/') {
        Some(i) => (&rest[..i], rest[i..].to_owned()),
        None => (rest, "/".to_owned()),
    };
    // The user name and the token before the `@` keep their case.
    let (user, host) = authority.split_at(authority.rfind('@').map_or(0, |i| i + 1));
    if host.is_empty() {
        return Err(err("invalid plugin source URL"));
    }
    let host_l = host.to_lowercase();
    if host_l == "github.com" || host_l == "www.github.com" {
        let parts: Vec<&str> = path.trim_matches('/').split('/').filter(|p| !p.is_empty()).collect();
        if parts.len() < 2 {
            return Err(err("GitHub source must be owner/repo"));
        }
        let owner = parts[0];
        let repo = parts[1].strip_suffix(".git").unwrap_or(parts[1]);
        let mut r = hash.clone();
        if (parts.get(2) == Some(&"tree") || parts.get(2) == Some(&"commit")) && parts.len() > 3 && r.is_empty() {
            r = parts[3].to_owned();
        }
        return Ok(obj(vec![
            ("kind", s("github")),
            ("raw", s(raw)),
            ("owner", s(owner)),
            ("repo", s(repo)),
            ("ref", Some(r)),
            ("cloneUrl", Some(format!("https://github.com/{owner}/{repo}.git"))),
        ]));
    }
    let origin = format!("{}://{user}{host_l}", scheme.to_lowercase());
    let kind = if path.to_lowercase().ends_with(".git") { "git" } else { "https" };
    let (owner, repo) = git_remote(&format!("{origin}{path}"));
    Ok(obj(vec![("kind", s(kind)), ("raw", s(raw)), ("cloneUrl", Some(format!("{origin}{path}{search}"))), ("ref", Some(hash)), ("owner", owner), ("repo", repo)]))
}

/// `pluginInstallPayload`: `{source}`, plus `path` for a folder.
pub fn install_payload(input: &str) -> Result<Value, SourceError> {
    let source = resolve(input)?;
    let mut body = json!({"source": source});
    if source["kind"] == "path" {
        body["path"] = source["path"].clone();
    }
    Ok(body)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sources_resolve_as_in_react() {
        assert_eq!(resolve("/Users/dev/kit").unwrap()["kind"], "path");
        assert_eq!(install_payload("/Users/dev/kit").unwrap()["path"], "/Users/dev/kit");
        let gh = resolve("example/new-kit").unwrap();
        assert_eq!((gh["kind"].as_str(), gh["cloneUrl"].as_str()), (Some("github"), Some("https://github.com/example/new-kit.git")));
        assert_eq!(resolve("https://github.com/o/r/tree/main").unwrap()["ref"], "main");
        assert_eq!(resolve("git@github.com:o/r.git#v1").unwrap()["owner"], "o");
        for url in ["https://github.com/o/r#feature%2Fx", "git@github.com:o/r.git#feature%2Fx"] {
            assert_eq!(resolve(url).unwrap()["ref"], "feature/x");
        }
        assert_eq!(resolve("https://example.com/x/kit.git").unwrap()["kind"], "git");
        assert_eq!(resolve("https://user:AbC123@Example.com/x/kit.git").unwrap()["cloneUrl"], "https://user:AbC123@example.com/x/kit.git");
        assert_eq!(resolve("https://AbC123@github.com/o/r").unwrap()["cloneUrl"], "https://github.com/o/r.git");
        assert_eq!(resolve("not-a-source"), Err(err(SHAPE)));
        assert_eq!(resolve("./kit"), Err(err(SHAPE)));
        assert_eq!(resolve("file:///x"), Err(err("unsupported plugin source scheme")));
        assert_eq!(resolve("  "), Err(err("plugin source is required")));
        assert_eq!(resolve("https://github.com/o"), Err(err("GitHub source must be owner/repo")));
    }
}
