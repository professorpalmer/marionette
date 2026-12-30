//! The URL rules of `BrowserPane.tsx`: `normalize` (the URL field) and the tab title fallback
//! (`new URL(url).hostname`).

/// React `DEFAULT_URL`: the page of a new tab.
pub const DEFAULT_URL: &str = "https://duckduckgo.com";

/// React `normalize(raw)`: an empty field keeps `current`, an `http(s)://` URL stays as it is, a
/// text that starts like a domain gets `https://`, and any other text is a DuckDuckGo search.
pub fn normalize(raw: &str, current: &str) -> String {
    let v = raw.trim();
    if v.is_empty() {
        return current.to_owned();
    }
    let lower = v.to_ascii_lowercase();
    if lower.starts_with("http://") || lower.starts_with("https://") {
        return v.to_owned();
    }
    if looks_like_domain(v) {
        return format!("https://{v}");
    }
    format!("https://duckduckgo.com/?q={}", encode_component(v))
}

/// `/^[\w-]+(\.[\w-]+)+/`: a word, then one or more `.word` parts, at the start.
fn looks_like_domain(v: &str) -> bool {
    let word = |c: char| c.is_ascii_alphanumeric() || c == '_' || c == '-';
    let mut chars = v.chars().peekable();
    let mut first = 0;
    while chars.peek().is_some_and(|&c| word(c)) {
        chars.next();
        first += 1;
    }
    if first == 0 || chars.next() != Some('.') {
        return false;
    }
    chars.next().is_some_and(word)
}

/// JavaScript `encodeURIComponent`: UTF-8 bytes, all but `A-Z a-z 0-9 - _ . ! ~ * ' ( )`
/// escaped.
fn encode_component(v: &str) -> String {
    let mut out = String::with_capacity(v.len());
    for b in v.bytes() {
        if b.is_ascii_alphanumeric() || b"-_.!~*'()".contains(&b) {
            out.push(b as char);
        } else {
            out.push_str(&format!("%{b:02X}"));
        }
    }
    out
}

/// `new URL(url).hostname`: the host without the port, in lower case. None for a text that is
/// not an absolute URL with a host.
pub fn hostname(url: &str) -> Option<String> {
    let (scheme, rest) = url.split_once("://")?;
    if scheme.is_empty() || !scheme.chars().all(|c| c.is_ascii_alphanumeric() || "+-.".contains(c)) {
        return None;
    }
    let auth = rest.split(['/', '?', '#']).next().unwrap_or("");
    let host = auth.rsplit_once('@').map_or(auth, |(_, h)| h);
    let host = if host.starts_with('[') {
        host.split_inclusive(']').next().unwrap_or(host)
    } else {
        host.split(':').next().unwrap_or(host)
    };
    (!host.is_empty()).then(|| host.to_ascii_lowercase())
}

/// Chromium's title of a page with no title (`webview.getTitle()`): the URL without `http://` or
/// `https://` and without the user name, and without the `/` of a bare host.
pub fn title_for_display(url: &str) -> String {
    let lower = url.to_ascii_lowercase();
    let rest = ["http://", "https://"].iter().find(|p| lower.starts_with(**p)).map_or(url, |p| &url[p.len()..]);
    let (auth, path) = rest.find(['/', '?', '#']).map_or((rest, ""), |i| rest.split_at(i));
    let host = auth.rsplit_once('@').map_or(auth, |(_, h)| h);
    let path = if path == "/" { "" } else { path };
    format!("{host}{path}")
}

/// The title of a tab in the strip: a title that is empty, `New Tab` or `DEFAULT_URL` shows the
/// hostname of the URL, else `New Tab`.
pub fn display_title(title: &str, url: &str) -> String {
    if title.is_empty() || title == "New Tab" || title == DEFAULT_URL {
        return hostname(url).unwrap_or_else(|| "New Tab".into());
    }
    title.to_owned()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalize_follows_the_react_rule() {
        let cur = "http://127.0.0.1:5293/";
        assert_eq!(normalize("  ", cur), cur);
        assert_eq!(normalize("http://127.0.0.1:5293/second.html", cur), "http://127.0.0.1:5293/second.html");
        assert_eq!(normalize("HTTPS://Example.com", cur), "HTTPS://Example.com");
        assert_eq!(normalize("127.0.0.1:5293/second.html", cur), "https://127.0.0.1:5293/second.html");
        assert_eq!(normalize("example.com/a", cur), "https://example.com/a");
        assert_eq!(normalize("rust lang", cur), "https://duckduckgo.com/?q=rust%20lang");
        assert_eq!(normalize("a.", cur), "https://duckduckgo.com/?q=a.");
        assert_eq!(normalize("é&x", cur), "https://duckduckgo.com/?q=%C3%A9%26x");
    }

    #[test]
    fn title_falls_back_to_the_hostname() {
        assert_eq!(display_title("New Tab", DEFAULT_URL), "duckduckgo.com");
        assert_eq!(display_title("", "http://127.0.0.1:5293/"), "127.0.0.1");
        assert_eq!(display_title("Parity test page", "http://127.0.0.1:5293/"), "Parity test page");
        assert_eq!(display_title("New Tab", "not a url"), "New Tab");
        assert_eq!(hostname("https://user@Example.COM:8080/x?y"), Some("example.com".into()));
        assert_eq!(hostname("http://[::1]:80/"), Some("[::1]".into()));
    }

    #[test]
    fn untitled_pages_show_the_url_as_chromium_does() {
        assert_eq!(title_for_display("http://127.0.0.1:5299/"), "127.0.0.1:5299");
        assert_eq!(title_for_display("https://127.0.0.1:5293/second.html"), "127.0.0.1:5293/second.html");
        assert_eq!(title_for_display("http://u:p@example.com/?q=1"), "example.com/?q=1");
        assert_eq!(title_for_display("file:///work/a.html"), "file:///work/a.html");
    }
}
