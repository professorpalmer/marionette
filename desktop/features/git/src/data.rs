//! Pure helpers of the Git panel: the staged and unstaged split of `git status --porcelain`,
//! the diff parse and its line cap (React `parseDiffHunks`, `capDiffHunks`), and the query of
//! the read routes (React `gitHttpPath`, which uses `URLSearchParams`).

/// One changed file. `status` is the one letter of its list (`"??"` for an untracked file).
#[derive(Clone, Debug, PartialEq)]
pub struct Changed {
    pub status: String,
    pub path: String,
}

/// The staged and the unstaged list of the `files` of `GET /api/git/status`. A file whose
/// index and work tree both changed (`MM`, `AM`) is in both lists.
pub fn split(files: &[(String, String)]) -> (Vec<Changed>, Vec<Changed>) {
    let mut staged = Vec::new();
    let mut unstaged = Vec::new();
    for (status, path) in files {
        let mut chars = status.chars();
        let x = chars.next();
        let y = chars.next();
        if let Some(x) = x.filter(|x| *x != ' ' && *x != '?') {
            staged.push(Changed { status: x.to_string(), path: path.clone() });
        }
        let untracked = x == Some('?') && y == Some('?');
        if untracked || y.is_some_and(|y| y != ' ') {
            let status = if untracked { "??".to_owned() } else { y.map(String::from).unwrap_or_default() };
            unstaged.push(Changed { status, path: path.clone() });
        }
    }
    (staged, unstaged)
}

/// One hunk: its `@@` line and its lines, the `@@` line first.
#[derive(Clone, Debug, PartialEq)]
pub struct Hunk {
    pub header: String,
    pub lines: Vec<String>,
}

/// A parsed diff (React `parseDiffHunks`).
#[derive(Clone, Debug, PartialEq)]
pub struct Parsed {
    /// The lines before the first hunk (`diff --git`, `index`, `---`, `+++`).
    pub header: Vec<String>,
    pub hunks: Vec<Hunk>,
    /// Every line, for a diff with no hunk (a binary file, the empty text).
    pub plain: Vec<String>,
    /// The body lines of every hunk, or every line of a diff with no hunk.
    pub total: usize,
}

impl Parsed {
    pub fn has_hunks(&self) -> bool {
        !self.hunks.is_empty()
    }
}

pub fn parse(text: &str) -> Parsed {
    let lines: Vec<String> = text.split('\n').map(str::to_owned).collect();
    let Some(first) = lines.iter().position(|l| l.starts_with("@@")) else {
        let total = lines.len();
        return Parsed { header: Vec::new(), hunks: Vec::new(), plain: lines, total };
    };
    let mut hunks: Vec<Hunk> = Vec::new();
    for l in &lines[first..] {
        if l.starts_with("@@") {
            hunks.push(Hunk { header: l.clone(), lines: vec![l.clone()] });
        } else if let Some(h) = hunks.last_mut() {
            h.lines.push(l.clone());
        }
    }
    let total = hunks.iter().map(|h| h.lines.len() - 1).sum();
    Parsed { header: lines[..first].to_vec(), hunks, plain: lines, total }
}

/// Lines painted before "Show more" (React `DIFF_RENDER_LINE_CAP`).
pub const LINE_CAP: usize = 3000;

/// The first hunks up to `cap` body lines; the last one is cut to fit (React `capDiffHunks`).
pub fn cap(hunks: &[Hunk], cap: usize) -> Vec<Hunk> {
    let mut out = Vec::new();
    let mut budget = cap;
    for h in hunks {
        if budget == 0 {
            break;
        }
        let body = h.lines.len() - 1;
        if body <= budget {
            out.push(h.clone());
            budget -= body;
        } else {
            out.push(Hunk { header: h.header.clone(), lines: h.lines[..=budget].to_vec() });
            budget = 0;
        }
    }
    out
}

/// The patch of one hunk for `git apply`: the file header lines, then the hunk (React
/// `handleApplyHunk`).
pub fn patch(header: &[String], hunk: &Hunk) -> String {
    format!("{}\n{}\n", header.join("\n"), hunk.lines.join("\n"))
}

/// `n` with a comma between each group of three digits (`toLocaleString()` in en-US).
pub fn grouped(n: usize) -> String {
    let s = n.to_string();
    let mut out = String::new();
    for (i, c) in s.chars().enumerate() {
        if i > 0 && (s.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(c);
    }
    out
}

/// One value of a query, as `URLSearchParams` writes it (`application/x-www-form-urlencoded`).
pub fn encode(v: &str) -> String {
    let mut out = String::new();
    for b in v.bytes() {
        match b {
            b'a'..=b'z' | b'A'..=b'Z' | b'0'..=b'9' | b'*' | b'-' | b'.' | b'_' => out.push(b as char),
            b' ' => out.push('+'),
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

/// The read route of a diff: `nativeGit.diff` or `nativeGit.diffStaged` over HTTP. The
/// parameter order is the one of React (`repo`, then `staged`, then `file`).
pub fn diff_path(file: &str, staged: bool) -> String {
    let staged = if staged { "&staged=1" } else { "" };
    format!("/api/git/diff?repo=.{staged}&file={}", encode(file))
}

/// The last part of a path (React `getFileName`).
pub fn file_name(path: &str) -> &str {
    path.rsplit(['/', '\\']).next().filter(|s| !s.is_empty()).unwrap_or(path)
}

/// The text of an error as the browser lays it out: each run of white space is one space.
pub fn one_line(s: &str) -> String {
    s.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// The `err.message` of a failed request: the backend `error` after `HTTP <status>: `, or the
/// whole text of a transport error.
pub fn error_message(e: &str) -> String {
    let msg = match e.find("HTTP ") {
        Some(i) => e[i..].split_once(": ").map_or(e, |(_, m)| m),
        None => e,
    };
    msg.trim().to_owned()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn files(v: &[(&str, &str)]) -> Vec<(String, String)> {
        v.iter().map(|(s, p)| (s.to_string(), p.to_string())).collect()
    }

    #[test]
    fn split_puts_each_side_in_its_list() {
        let (staged, unstaged) = split(&files(&[("M ", "a"), ("MM", "b"), (" D", "c"), ("??", "d"), ("AM", "e")]));
        let s: Vec<(&str, &str)> = staged.iter().map(|c| (c.status.as_str(), c.path.as_str())).collect();
        let u: Vec<(&str, &str)> = unstaged.iter().map(|c| (c.status.as_str(), c.path.as_str())).collect();
        assert_eq!(s, [("M", "a"), ("M", "b"), ("A", "e")]);
        assert_eq!(u, [("M", "b"), ("D", "c"), ("??", "d"), ("M", "e")]);
    }

    #[test]
    fn parse_and_cap_follow_react() {
        let p = parse("diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n@@ -5 +5 @@\n c\n");
        assert_eq!(p.header.len(), 3);
        assert_eq!(p.hunks.len(), 2);
        assert_eq!(p.hunks[1].lines, ["@@ -5 +5 @@", " c", ""]);
        assert_eq!(p.total, 4);
        let c = cap(&p.hunks, 3);
        assert_eq!(c.len(), 2);
        assert_eq!(c[1].lines, ["@@ -5 +5 @@", " c"]);
        assert_eq!(patch(&p.header, &p.hunks[0]), "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n");
        let plain = parse("Binary files a/x and b/x differ");
        assert!(!plain.has_hunks());
        assert_eq!(plain.total, 1);
    }

    #[test]
    fn query_and_numbers() {
        assert_eq!(diff_path("a b/c.ts", true), "/api/git/diff?repo=.&staged=1&file=a+b%2Fc.ts");
        assert_eq!(diff_path("x", false), "/api/git/diff?repo=.&file=x");
        assert_eq!(grouped(1234567), "1,234,567");
        assert_eq!(grouped(999), "999");
        assert_eq!(file_name("a/b/c.tsx"), "c.tsx");
        assert_eq!(one_line("a\n\n  b"), "a b");
        assert_eq!(error_message("/bridge/git/x: HTTP 409: busy"), "busy");
    }
}
