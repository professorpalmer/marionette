// Ported from anomalyco/opencode-rune `features/updater/src/feed.rs` (rev 11c2b78), macOS parts
// only, and changed for Marionette.
//
// MIT License
//
// Copyright (c) 2026 Anomaly
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

//! The update feed: where it is, what it says, and how the updater reads it.
//!
//! The feed is one JSON object:
//!
//! ```json
//! {"version": "0.0.2", "url": "Marionette-Rune-0.0.2.zip", "sha256": "<64 hex>", "size": 123, "notes": "..."}
//! ```
//!
//! `url` is the zip of the app (`ditto -c -k --keepParent`). A relative `url` is relative to the
//! folder of the feed.
//!
//! `MARIONETTE_UPDATE_FEED` sets the feed. Without it, the feed is the one that the build baked in
//! (env `MARIONETTE_UPDATE_FEED_DEFAULT` at compile time, from the `rune-mac` repo variable
//! `RUNE_UPDATE_FEED`). A build with neither has no feed. The accepted feeds:
//!
//! | Feed | Kind |
//! | --- | --- |
//! | `https://...` | real feed |
//! | `http://127.0.0.1:<port>/...` | test mode (loopback) |
//! | `file:///...` | test mode (a local file) |
//!
//! Any other URL (plain `http` to another host, `localhost`, a bare path) is refused.

use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use crate::json::{self, Json};

/// The env var that sets the feed.
pub const FEED_ENV: &str = "MARIONETTE_UPDATE_FEED";

/// The largest feed text that the updater reads.
const MAX_FEED_BYTES: u64 = 64 * 1024;
/// The time limit of a feed read.
const FEED_TIMEOUT: Duration = Duration::from_secs(30);
/// The time limit of a package download.
const DOWNLOAD_TIMEOUT: Duration = Duration::from_secs(30 * 60);

/// One release in the feed.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Feed {
    pub version: String,
    pub url: String,
    /// 64 lowercase hex digits.
    pub sha256: String,
    pub size: u64,
    pub notes: String,
}

/// Reads the feed text.
pub fn parse(text: &str) -> Result<Feed, String> {
    let v = json::parse(text).map_err(|e| format!("the feed is not JSON: {e}"))?;
    if !matches!(v, Json::Obj(_)) {
        return Err("the feed is not a JSON object".into());
    }
    let field = |k: &str| v.get(k).and_then(Json::as_str).map(str::trim).filter(|s| !s.is_empty()).map(str::to_owned);
    let version = field("version").ok_or("the feed has no version")?;
    if parse_version(&version).is_none() {
        return Err(format!("the feed version {version:?} is not a dotted number"));
    }
    let url = field("url").ok_or("the feed has no url")?;
    let sha256 = field("sha256").ok_or("the feed has no sha256")?.to_ascii_lowercase();
    if sha256.len() != 64 || !sha256.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err("the feed sha256 is not 64 hex digits".into());
    }
    let size = v.get("size").and_then(Json::as_f64).ok_or("the feed has no size")?;
    if !(size >= 1.0 && size.fract() == 0.0 && size <= 1e15) {
        return Err("the feed size is not a positive whole number".into());
    }
    let notes = v.get("notes").and_then(Json::as_str).unwrap_or("").to_owned();
    Ok(Feed { version, url, sha256, size: size as u64, notes })
}

/// A version as numbers (`v1.2.3` and `1.2.3` are `[1, 2, 3]`).
pub fn parse_version(v: &str) -> Option<Vec<u64>> {
    let v = v.trim();
    let v = v.strip_prefix(['v', 'V']).unwrap_or(v);
    v.split('.').map(|p| if p.is_empty() || !p.bytes().all(|b| b.is_ascii_digit()) { None } else { p.parse().ok() }).collect()
}

/// True when `candidate` is a newer version than `current`. A version that does not parse is
/// never newer.
pub fn is_newer(candidate: &str, current: &str) -> bool {
    let (Some(mut a), Some(mut b)) = (parse_version(candidate), parse_version(current)) else { return false };
    let n = a.len().max(b.len());
    a.resize(n, 0);
    b.resize(n, 0);
    a > b
}

/// Where a feed or a package is.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Source {
    /// A real feed.
    Https(String),
    /// Test mode: a loopback server (`http://127.0.0.1`).
    Loopback(String),
    /// Test mode: a local file.
    File(PathBuf),
}

impl Source {
    /// Reads a URL. Only the forms in the table of this module are accepted.
    pub fn parse(url: &str) -> Result<Source, String> {
        let url = url.trim();
        if url.chars().any(|c| c.is_control() || c == ' ') {
            return Err(format!("the update URL {url:?} has a space or a control character"));
        }
        if let Some(rest) = url.strip_prefix("https://") {
            if host_of(rest).is_empty() {
                return Err(format!("the update URL {url:?} has no valid host and port"));
            }
            return Ok(Source::Https(url.to_owned()));
        }
        if let Some(rest) = url.strip_prefix("http://") {
            if host_of(rest) == "127.0.0.1" {
                return Ok(Source::Loopback(url.to_owned()));
            }
            return Err(format!("the update URL {url:?} is plain http, and not http://127.0.0.1:<port>"));
        }
        if let Some(rest) = url.strip_prefix("file://") {
            let mut path = percent_decode(rest)?;
            // `file:///C:/feed.json`: a Windows path starts at its drive.
            if cfg!(windows) && path.starts_with('/') && path.as_bytes().get(2) == Some(&b':') {
                path.remove(0);
            }
            let path = PathBuf::from(path);
            if !path.is_absolute() {
                return Err(format!("the update URL {url:?} is not an absolute file URL"));
            }
            return Ok(Source::File(path));
        }
        Err(format!("the update URL {url:?} is not https, a loopback http URL or a file URL"))
    }

    /// True for the two test mode sources.
    pub fn is_test(&self) -> bool {
        !matches!(self, Source::Https(_))
    }

    /// The source of `url` (from the feed), relative to this feed. A test source is accepted
    /// only from a test feed.
    pub fn join(&self, url: &str) -> Result<Source, String> {
        let url = url.trim();
        let absolute = url.contains("://");
        let joined = if absolute {
            Source::parse(url)?
        } else {
            if url.starts_with('/') || url.split('/').any(|p| p == "..") {
                return Err(format!("the package URL {url:?} leaves the feed folder"));
            }
            match self {
                Source::Https(base) | Source::Loopback(base) => {
                    let dir = base.split(['?', '#']).next().unwrap_or(base);
                    // The host starts after "://". A URL with no path is its own folder.
                    let host = dir.find("://").map_or(0, |i| i + 3);
                    let dir = dir[host..].rfind('/').map_or(dir, |i| &dir[..host + i]);
                    Source::parse(&format!("{dir}/{}",percent_encode_path(url)))?
                }
                Source::File(path) => Source::File(path.parent().unwrap_or(Path::new("/")).join(url)),
            }
        };
        if joined.is_test() && !self.is_test() {
            return Err("a real feed points to a test package".into());
        }
        Ok(joined)
    }

    /// Reads the feed text.
    pub fn read_text(&self) -> Result<String, String> {
        let bytes = match self {
            Source::File(path) => {
                let len = std::fs::metadata(path).map_err(|e| format!("could not read the feed {}: {e}", path.display()))?.len();
                if len > MAX_FEED_BYTES {
                    return Err("the feed is too large".into());
                }
                std::fs::read(path).map_err(|e| format!("could not read the feed {}: {e}", path.display()))?
            }
            Source::Https(url) | Source::Loopback(url) => {
                let out = self.fetch(url, None, MAX_FEED_BYTES, Some(FEED_TIMEOUT)).output().map_err(|e| format!("could not run curl: {e}"))?;
                if !out.status.success() {
                    return Err(format!("could not read the feed: {}", String::from_utf8_lossy(&out.stderr).trim()));
                }
                out.stdout
            }
        };
        String::from_utf8(bytes).map_err(|_| "the feed is not UTF-8".into())
    }

    /// Downloads the package to `dest`. `progress` gets the bytes so far and `size`. The
    /// download stops at `size` bytes plus one, so a larger file fails the size check.
    pub fn download(&self, dest: &Path, size: u64, progress: &dyn Fn(u64, u64)) -> Result<(), String> {
        match self {
            Source::File(path) => {
                use std::io::{Read, Write};
                let src = std::fs::File::open(path).map_err(|e| format!("could not open the package {}: {e}", path.display()))?;
                let mut out = std::fs::File::create(dest).map_err(|e| format!("could not write {}: {e}", dest.display()))?;
                let mut src = src.take(size.saturating_add(1));
                let mut buf = vec![0u8; 1 << 16];
                let mut done = 0u64;
                loop {
                    let n = src.read(&mut buf).map_err(|e| format!("could not read the package: {e}"))?;
                    if n == 0 {
                        break;
                    }
                    out.write_all(&buf[..n]).map_err(|e| format!("could not write {}: {e}", dest.display()))?;
                    done += n as u64;
                    progress(done.min(size), size);
                }
                Ok(())
            }
            Source::Https(url) | Source::Loopback(url) => {
                let mut child = self
                    .fetch(url, Some(dest), size.saturating_add(1), None)
                    .stdout(Stdio::null())
                    .stderr(Stdio::piped())
                    .spawn()
                    .map_err(|e| format!("could not run curl: {e}"))?;
                let start = Instant::now();
                loop {
                    if let Some(status) = child.try_wait().map_err(|e| e.to_string())? {
                        if !status.success() {
                            let mut err = String::new();
                            if let Some(mut e) = child.stderr.take() {
                                use std::io::Read;
                                e.read_to_string(&mut err).ok();
                            }
                            return Err(format!("could not download the update: {}", err.trim()));
                        }
                        let done = std::fs::metadata(dest).map(|m| m.len()).unwrap_or(0);
                        progress(done.min(size), size);
                        return Ok(());
                    }
                    if start.elapsed() > DOWNLOAD_TIMEOUT {
                        child.kill().ok();
                        child.wait().ok();
                        return Err("the download took too long".into());
                    }
                    let done = std::fs::metadata(dest).map(|m| m.len()).unwrap_or(0);
                    progress(done.min(size), size);
                    std::thread::sleep(Duration::from_millis(100));
                }
            }
        }
    }

    /// The command that reads `url` to `dest` (none: to stdout), at most `most` bytes: https only
    /// for a real feed, no redirect for a loopback feed. It is `curl`, or `wget` on a Linux system
    /// that has no `curl` (a new Ubuntu desktop).
    fn fetch(&self, url: &str, dest: Option<&Path>, most: u64, limit: Option<Duration>) -> Command {
        let real = matches!(self, Source::Https(_));
        let curl = curl_path();
        if cfg!(target_os = "linux") && !on_path("curl") && on_path("wget") {
            let mut c = Command::new("wget");
            c.args(["--no-verbose", "--tries=1", "--timeout=15", if real { "--max-redirect=5" } else { "--max-redirect=0" }]);
            c.arg("-O").arg(dest.unwrap_or(Path::new("-"))).arg("--").arg(url).stdin(Stdio::null());
            return c;
        }
        let mut c = Command::new(curl);
        #[cfg(windows)]
        std::os::windows::process::CommandExt::creation_flags(&mut c, 0x0800_0000);
        c.args(["--fail", "--silent", "--show-error", "--connect-timeout", "15", "--max-filesize", &most.to_string()]);
        if let Some(t) = limit {
            c.args(["--max-time", &t.as_secs().to_string()]);
        }
        if real {
            c.args(["--proto", "=https", "--location", "--proto-redir", "=https", "--max-redirs", "5"]);
        } else {
            c.args(["--proto", "=http"]);
        }
        if let Some(dest) = dest {
            c.arg("-o").arg(dest);
        }
        c.arg("--").arg(url).stdin(Stdio::null());
        c
    }
}

/// Is the program `name` in a folder of `PATH`?
fn on_path(name: &str) -> bool {
    std::env::var_os("PATH").is_some_and(|p| std::env::split_paths(&p).any(|d| d.join(name).is_file()))
}

/// The `curl` of the system: macOS and Windows 10 or later have one.
fn curl_path() -> PathBuf {
    if cfg!(windows) {
        let root = std::env::var_os("SystemRoot").map_or_else(|| PathBuf::from(r"C:\Windows"), PathBuf::from);
        root.join("System32").join("curl.exe")
    } else if cfg!(target_os = "macos") {
        PathBuf::from("/usr/bin/curl")
    } else {
        PathBuf::from("curl")
    }
}

/// The feed that the build baked in (`MARIONETTE_UPDATE_FEED_DEFAULT` at compile time), if any.
const BAKED_FEED: Option<&str> = option_env!("MARIONETTE_UPDATE_FEED_DEFAULT");

/// The feed of this process: `MARIONETTE_UPDATE_FEED`, else the baked feed. `None`: no feed.
pub fn configured() -> Option<Result<Source, String>> {
    pick(std::env::var(FEED_ENV).ok().as_deref(), BAKED_FEED).map(Source::parse)
}

/// The page of the newest release beside the baked feed of a GitHub release, if there is one.
pub fn release_page() -> Option<String> {
    BAKED_FEED.and_then(page_of)
}

fn page_of(feed: &str) -> Option<String> {
    let (repo, _) = feed.split_once("/releases/latest/download/")?;
    repo.starts_with("https://github.com/").then(|| format!("{repo}/releases/latest"))
}

/// The env value wins over the baked value. A blank value counts as not set.
fn pick<'a>(env: Option<&'a str>, baked: Option<&'a str>) -> Option<&'a str> {
    let set = |v: &&str| !v.trim().is_empty();
    env.filter(set).or(baked.filter(set))
}

/// The host of the text after `scheme://`, without its port. It is empty for a user part (which can
/// hide the real host), a bad port, or a bracket that is not around an IPv6 address.
fn host_of(rest: &str) -> &str {
    let auth = rest.split(['/', '?', '#']).next().unwrap_or("");
    // The colons of an IPv6 address are not before a port.
    let (host, port) = auth.split_at(auth.find(']').map_or_else(|| auth.find(':').unwrap_or(auth.len()), |end| end + 1));
    let host_ok = match host.strip_prefix('[').and_then(|h| h.strip_suffix(']')) {
        Some(ip) => ip.parse::<std::net::Ipv6Addr>().is_ok(),
        None => !host.contains(['[', ']', '@']),
    };
    let port_ok = port.is_empty() || port.strip_prefix(':').is_some_and(|p| p.bytes().all(|b| b.is_ascii_digit()) && p.parse::<u16>().is_ok());
    if host_ok && port_ok { host } else { "" }
}

fn percent_decode(s: &str) -> Result<String, String> {
    let b = s.as_bytes();
    let mut out = Vec::with_capacity(b.len());
    let mut i = 0;
    while i < b.len() {
        if b[i] == b'%' {
            let hex = b.get(i + 1..i + 3).filter(|h| h.iter().all(u8::is_ascii_hexdigit)).and_then(|h| std::str::from_utf8(h).ok()).and_then(|h| u8::from_str_radix(h, 16).ok()).ok_or("bad % escape in a file URL")?;
            out.push(hex);
            i += 3;
        } else {
            out.push(b[i]);
            i += 1;
        }
    }
    String::from_utf8(out).map_err(|_| "a file URL is not UTF-8".into())
}

fn percent_encode_path(s: &str) -> String {
    s.bytes()
        .map(|b| if b.is_ascii_alphanumeric() || b"-._~/".contains(&b) { (b as char).to_string() } else { format!("%{b:02X}") })
        .collect()
}

#[cfg(test)]
mod tests {
    #[test]
    fn the_release_page_is_beside_the_feed() {
        let feed = "https://github.com/professorpalmer/marionette/releases/latest/download/feed-macos-arm64.json";
        assert_eq!(page_of(feed).as_deref(), Some("https://github.com/professorpalmer/marionette/releases/latest"));
        assert_eq!(page_of("http://127.0.0.1:8905/feed.json"), None);
        assert_eq!(page_of("https://example.com/releases/latest/download/feed.json"), None);
    }

    #[test]
    fn the_env_feed_wins_over_the_baked_feed() {
        use super::pick;
        let baked = Some("https://example.com/feed.json");
        assert_eq!(pick(Some("http://127.0.0.1:8765/feed.json"), baked), Some("http://127.0.0.1:8765/feed.json"));
        assert_eq!(pick(None, baked), baked);
        assert_eq!(pick(Some("  "), baked), baked);
        assert_eq!(pick(None, Some("")), None);
        assert_eq!(pick(None, None), None);
    }

    use super::*;

    const SHA: &str = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad";

    #[test]
    fn a_feed_parses() {
        let f = parse(&format!(r#"{{"version": "0.0.2", "url": "a.zip", "sha256": "{}", "size": 10, "notes": "Fixes"}}"#, SHA.to_uppercase())).unwrap();
        assert_eq!(f, Feed { version: "0.0.2".into(), url: "a.zip".into(), sha256: SHA.into(), size: 10, notes: "Fixes".into() });
        let no_notes = parse(&format!(r#"{{"version": "1.0", "url": "a.zip", "sha256": "{SHA}", "size": 1}}"#)).unwrap();
        assert_eq!(no_notes.notes, "");
    }

    #[test]
    fn a_bad_feed_is_refused() {
        let ok = |v: &str, sha: &str, size: &str| format!(r#"{{"version": "{v}", "url": "a.zip", "sha256": "{sha}", "size": {size}}}"#);
        for bad in [
            "[]".to_owned(),
            "not json".to_owned(),
            ok("", SHA, "1"),
            ok("1.x", SHA, "1"),
            ok("1.0", "abc", "1"),
            ok("1.0", &"g".repeat(64), "1"),
            ok("1.0", SHA, "0"),
            ok("1.0", SHA, "1.5"),
            ok("1.0", SHA, "-3"),
            ok("1.0", SHA, "\"7\""),
            format!(r#"{{"version": "1.0", "sha256": "{SHA}", "size": 1}}"#),
        ] {
            assert!(parse(&bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn versions_compare_as_numbers() {
        assert!(is_newer("0.0.2", "0.0.1"));
        assert!(is_newer("0.10.0", "0.9.9"));
        assert!(is_newer("v1.0.1", "1.0"));
        assert!(!is_newer("1.0", "1.0.0"));
        assert!(!is_newer("0.0.1", "0.0.2"));
        assert!(!is_newer("1.0-beta", "0.1"));
    }

    #[test]
    fn only_the_three_sources_are_accepted() {
        assert_eq!(Source::parse("https://example.com/feed.json"), Ok(Source::Https("https://example.com/feed.json".into())));
        assert!(Source::parse("http://127.0.0.1:8123/feed.json").unwrap().is_test());
        assert_eq!(Source::parse("file:///Users/dev/feed%20dir/feed.json"), Ok(Source::File("/Users/dev/feed dir/feed.json".into())));
        for bad in ["http://example.com/feed.json", "http://localhost:80/f", "http://127.0.0.1.example.com/f", "http://u@127.0.0.1/f", "https://u@x/f", "/Users/dev/feed.json", "file://rel/feed.json", "ftp://x/f", "https:///f", "http://127.0.0.1:abc/f", "https://example.com:99999/f", "https://example.com:80:90/f", "https://example.com:80]/f", "https://[::1/f", "https://[x]/f", "https://[::1]80/f", "file:///a%+fb"] {
            assert!(Source::parse(bad).is_err(), "{bad}");
        }
        for ok in ["https://example.com/f", "https://[::1]/f", "https://[::1]:8443/f"] {
            assert!(!Source::parse(ok).unwrap().is_test(), "{ok}");
        }
    }

    #[test]
    fn a_package_url_joins_the_feed_folder() {
        let lo = Source::parse("http://127.0.0.1:8123/feed/feed.json").unwrap();
        assert_eq!(lo.join("Marionette Rune.zip"), Ok(Source::Loopback("http://127.0.0.1:8123/feed/Marionette%20Rune.zip".into())));
        let file = Source::parse("file:///Users/dev/feed/feed.json").unwrap();
        assert_eq!(file.join("a.zip"), Ok(Source::File("/Users/dev/feed/a.zip".into())));
        assert!(file.join("../a.zip").is_err());
        assert!(file.join("/etc/a.zip").is_err());
        let real = Source::parse("https://example.com/feed.json").unwrap();
        assert!(real.join("http://127.0.0.1:1/a.zip").is_err());
        assert!(real.join("file:///Users/dev/a.zip").is_err());
        assert_eq!(real.join("a.zip"), Ok(Source::Https("https://example.com/a.zip".into())));
        assert_eq!(Source::parse("https://example.com").unwrap().join("a.zip"), Ok(Source::Https("https://example.com/a.zip".into())));
    }
}
