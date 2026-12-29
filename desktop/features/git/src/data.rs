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
/// index and work tree both changed (`MM`, `AM`) is in both lists. A conflict is only unstaged,
/// as `U`: to unstage it would drop its conflict stages.
pub fn split(files: &[(String, String)]) -> (Vec<Changed>, Vec<Changed>) {
    let mut staged = Vec::new();
    let mut unstaged = Vec::new();
    for (status, path) in files {
        if status.contains('U') || status == "AA" || status == "DD" {
            unstaged.push(Changed { status: "U".into(), path: path.clone() });
            continue;
        }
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
    /// The lines before the first hunk of its section (`diff --git`, `index`, `---`, `+++`). A
    /// file that became a link has two sections.
    pub file: Vec<String>,
    pub header: String,
    pub lines: Vec<String>,
}

/// A parsed diff (React `parseDiffHunks`).
#[derive(Clone, Debug, PartialEq)]
pub struct Parsed {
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

    /// The patch of hunk `i` for `git apply`. A file that became a link, or a link that became a
    /// file, is a delete section and a create section for one path. git takes only both together.
    pub fn patch(&self, i: usize, staged: bool) -> Option<String> {
        let hunk = &self.hunks[i];
        let Some(name) = hunk.file.first().filter(|l| l.starts_with("diff --git ")) else { return patch(hunk, staged) };
        if self.plain.iter().filter(|l| *l == name).count() < 2 {
            return patch(hunk, staged);
        }
        let mut same = false;
        let mut text = String::new();
        for l in &self.plain {
            if l.starts_with("diff --git ") {
                same = l == name;
            }
            if same {
                text.push_str(l);
                text.push('\n');
            }
        }
        (!text.contains('\u{FFFD}')).then_some(text)
    }
}

pub fn parse(text: &str) -> Parsed {
    let lines: Vec<String> = text.split('\n').map(str::to_owned).collect();
    let mut hunks: Vec<Hunk> = Vec::new();
    let mut file: Vec<String> = Vec::new();
    let mut in_file = true;
    for l in &lines {
        if l.starts_with("diff --git ") {
            file.clear();
            in_file = true;
        }
        if l.starts_with("@@") {
            in_file = false;
            hunks.push(Hunk { file: file.clone(), header: l.clone(), lines: vec![l.clone()] });
        } else if in_file {
            file.push(l.clone());
        } else if let Some(h) = hunks.last_mut() {
            h.lines.push(l.clone());
        }
    }
    let total = if hunks.is_empty() { lines.len() } else { hunks.iter().map(|h| h.lines.len() - 1).sum() };
    Parsed { hunks, plain: lines, total }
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
            out.push(Hunk { file: h.file.clone(), header: h.header.clone(), lines: h.lines[..=budget].to_vec() });
            budget = 0;
        }
    }
    out
}

/// The patch of one hunk for `git apply` (`--reverse` when `staged`): the file header lines, then
/// the hunk (React `handleApplyHunk`). git looks first at the line number of the side that it
/// makes, so that number must not count the other hunks. None when the hunk cannot apply: a merge
/// conflict (`@@@`), or bytes that are not UTF-8, which the backend replaced with U+FFFD.
fn patch(hunk: &Hunk, staged: bool) -> Option<String> {
    let (old, rest) = hunk.header.strip_prefix("@@ -")?.split_once(" +")?;
    let (new, rest) = rest.split_once(" @@")?;
    let range = |r: &str| -> Option<(usize, String, usize)> {
        let (start, count) = r.split_once(',').unwrap_or((r, "1"));
        // A side with no line names the line before it.
        Some((start.parse().ok()?, count.to_owned(), usize::from(count == "0")))
    };
    let ((mut a, a_count, a_none), (mut b, b_count, b_none)) = (range(old)?, range(new)?);
    if staged {
        a = (b + b_none).checked_sub(a_none)?;
    } else {
        b = (a + a_none).checked_sub(b_none)?;
    }
    let text = format!("{}\n@@ -{a},{a_count} +{b},{b_count} @@{rest}\n{}\n", hunk.file.join("\n"), hunk.lines[1..].join("\n"));
    (!text.contains('\u{FFFD}')).then_some(text)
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
        let (staged, unstaged) = split(&files(&[("M ", "a"), ("MM", "b"), (" D", "c"), ("??", "d"), ("AM", "e"), ("UU", "f"), ("AA", "g"), ("DU", "h")]));
        let s: Vec<(&str, &str)> = staged.iter().map(|c| (c.status.as_str(), c.path.as_str())).collect();
        let u: Vec<(&str, &str)> = unstaged.iter().map(|c| (c.status.as_str(), c.path.as_str())).collect();
        assert_eq!(s, [("M", "a"), ("M", "b"), ("A", "e")]);
        assert_eq!(u, [("M", "b"), ("D", "c"), ("??", "d"), ("M", "e"), ("U", "f"), ("U", "g"), ("U", "h")]);
    }

    #[test]
    fn parse_and_cap_follow_react() {
        let p = parse("diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n@@ -5 +5 @@\n c\n");
        assert_eq!(p.hunks.len(), 2);
        assert_eq!(p.hunks[1].lines, ["@@ -5 +5 @@", " c", ""]);
        assert_eq!(p.total, 4);
        let c = cap(&p.hunks, 3);
        assert_eq!(c.len(), 2);
        assert_eq!(c[1].lines, ["@@ -5 +5 @@", " c"]);
        assert_eq!(patch(&p.hunks[0], false).unwrap(), "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1,1 +1,1 @@\n-a\n+b\n");
        // Text that was not UTF-8 cannot go back to git.
        assert_eq!(patch(&parse("@@ -1 +1 @@\n-a\n+\u{FFFD}\n").hunks[0], false), None);
        let plain = parse("Binary files a/x and b/x differ");
        assert!(!plain.has_hunks());
        assert_eq!(plain.total, 1);
    }

    /// One hunk of a diff goes to its own place, also when the file has the same lines twice.
    #[test]
    fn one_hunk_applies_at_its_own_place() {
        let dir = std::env::temp_dir().join(format!("mn-git-hunk-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let git = |args: &[&str], stdin: &str| {
            use std::io::Write;
            use std::process::{Command, Stdio};
            let mut c = Command::new("git");
            c.arg("-C").arg(&dir).args(["-c", "core.autocrlf=false", "-c", "diff.context=3", "-c", "commit.gpgsign=false"]).args(args);
            let mut c = c.stdin(Stdio::piped()).stdout(Stdio::piped()).spawn().unwrap();
            c.stdin.take().unwrap().write_all(stdin.as_bytes()).unwrap();
            let out = c.wait_with_output().unwrap();
            assert!(out.status.success(), "{args:?}");
            String::from_utf8(out.stdout).unwrap()
        };
        let lines = |tag: &str, n: usize| (0..n).map(|i| format!("{tag}{i}\n")).collect::<String>();
        let block = "{\na\nb\nold\nc\nd\n}\n";
        let changed = block.replace("old", "new");
        // The second block is 30 lines after the first one, and the first hunk adds 30 lines.
        let (top, head, mid, tail) = (lines("n", 30), lines("h", 9), lines("m", 23), lines("t", 9));
        let last = |text: &str, staged: bool| {
            let p = parse(text);
            assert_eq!(p.hunks.len(), 2);
            patch(&p.hunks[1], staged).unwrap()
        };
        let apply = ["apply", "--cached", "--unidiff-zero", "-"];
        let undo = ["apply", "--cached", "--reverse", "--unidiff-zero", "-"];

        git(&["init", "-q"], "");
        std::fs::write(dir.join("f"), format!("{head}{block}{mid}{block}{tail}")).unwrap();
        git(&["add", "f"], "");
        std::fs::write(dir.join("f"), format!("{top}{head}{changed}{mid}{block}{tail}")).unwrap();
        git(&apply, &last(&git(&["diff", "f"], ""), false));
        let stage = git(&["show", ":f"], "") == format!("{head}{changed}{mid}{block}{tail}");

        // The mirror: the first staged hunk removes the 30 lines, and only the second one goes back.
        std::fs::write(dir.join("f"), format!("{top}{head}{block}{mid}{changed}{tail}")).unwrap();
        git(&["add", "f"], "");
        git(&["-c", "user.name=dev", "-c", "user.email=dev@example.com", "commit", "-qm", "x"], "");
        std::fs::write(dir.join("f"), format!("{head}{changed}{mid}{changed}{tail}")).unwrap();
        git(&["add", "f"], "");
        git(&undo, &last(&git(&["diff", "--cached", "f"], ""), true));
        let unstage = git(&["show", ":f"], "") == format!("{head}{block}{mid}{changed}{tail}");
        let _ = std::fs::remove_dir_all(&dir);
        assert_eq!((stage, unstage), (true, true));
    }

    /// A file that became a link is two sections for one path. Each button moves both.
    #[test]
    fn a_file_that_became_a_link_stages_and_unstages() {
        let dir = std::env::temp_dir().join(format!("mn-git-link-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let git = |args: &[&str], stdin: &str| {
            use std::io::Write;
            use std::process::{Command, Stdio};
            let mut c = Command::new("git").arg("-C").arg(&dir).args(args).stdin(Stdio::piped()).stdout(Stdio::piped()).spawn().unwrap();
            c.stdin.take().unwrap().write_all(stdin.as_bytes()).unwrap();
            let out = c.wait_with_output().unwrap();
            assert!(out.status.success(), "{args:?} {stdin}");
            String::from_utf8(out.stdout).unwrap()
        };
        git(&["init", "-q"], "");
        // The blobs and modes go in the index directly, because Windows can refuse to make a link.
        let blob = |text: &str| git(&["hash-object", "-w", "--stdin"], text).trim().to_owned();
        let set = |entry: &str| git(&["update-index", "--add", "--cacheinfo", entry], "");
        let tree = || git(&["write-tree"], "").trim().to_owned();
        let link = format!("120000,{},x", blob("target"));
        for old in ["", "a\nb\n"] {
            let file = format!("100644,{},x", blob(old));
            set(&link);
            let after = tree();
            set(&file);
            let before = tree();
            let p = parse(&git(&["diff", "--no-ext-diff", &before, &after], ""));
            assert!(p.has_hunks());
            for i in 0..p.hunks.len() {
                git(&["apply", "--cached", "--unidiff-zero", "-"], &p.patch(i, false).unwrap());
                assert_eq!(tree(), after);
                git(&["apply", "--cached", "--reverse", "--unidiff-zero", "-"], &p.patch(i, true).unwrap());
                assert_eq!(tree(), before);
            }
        }
        let _ = std::fs::remove_dir_all(&dir);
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
