//! Transcript links to files, as the React chat makes them.
//!
//! React source: `webapp/src/lib/agentLinks.ts` (`looksLikeFilePath`, `looksLikePathInlineCode`,
//! `parseFileHref`, `classifyTranscriptTarget`, `autolinkAgentText`) and the `MarkdownLink` and
//! `MarkdownCode` parts of `components/TranscriptList.tsx`.
//!
//! - [`autolink`] makes each bare path in reply prose a Markdown link `` [`path`](path) ``, as
//!   `autolinkAgentText` does before `ReactMarkdown` reads the text.
//! - [`looks_like_path_inline_code`] is the rule for inline code that is a file link.
//! - [`file_target`] gives the file of a link press (`classifyTranscriptTarget`, kind `file`),
//!   and [`open_request`] the `shell::OPEN_FILE` value of that press (`openAgentFile`).
//!
//! The editor resolves the path on the press (`/api/file/resolve`). A path that does not resolve
//! gives a notice and opens no tab, as `chooseResolvedFilePath` does for an untrusted request.

use serde_json::{Value, json};

/// A file link target: the path as written, and the line and column of a `:line[:col]` tail.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FileHref {
    pub path: String,
    pub line: Option<u64>,
    pub col: Option<u64>,
}

/// JS `\w` without the `u` flag: ASCII letters, digits and `_`.
fn w(c: char) -> bool {
    c.is_ascii_alphanumeric() || c == '_'
}

/// `SHELL_LAUNCHERS`.
const SHELL_LAUNCHERS: &[&str] = &[
    "npm", "npx", "pnpm", "yarn", "pip", "pip3", "pytest", "python", "python3", "node", "git", "curl", "wget", "make",
    "cargo", "go", "docker", "kubectl", "rg", "find", "ls", "cd", "echo", "cmd", "powershell", "pwsh", "bash", "sh", "zsh",
    "brew", "poetry", "uv", "ruby", "perl", "php", "java", "mvn", "gradle", "cmake", "terraform", "ssh", "scp", "rsync",
    "sudo", "env", "cat", "head", "tail", "grep", "sed", "awk", "which", "where", "dir", "type",
];

/// `BARE_EXEC_EXT`: `.cmd`, `.exe`, `.bat`, `.ps1` or `.sh` at the end, any case.
fn strip_exec_ext(t: &str) -> Option<&str> {
    let lower = t.to_ascii_lowercase();
    [".cmd", ".exe", ".bat", ".ps1", ".sh"].iter().find(|e| lower.ends_with(*e)).map(|e| &t[..t.len() - e.len()])
}

/// `/^[A-Za-z]:[\\/]/`.
fn drive_prefix(s: &str) -> bool {
    let b = s.as_bytes();
    b.len() >= 3 && b[0].is_ascii_alphabetic() && b[1] == b':' && matches!(b[2], b'\\' | b'/')
}

/// `/^\.{1,2}[\\/]/`.
fn dot_prefix(s: &str) -> bool {
    let b = s.as_bytes();
    let n = b.iter().take(2).take_while(|&&c| c == b'.').count();
    n >= 1 && matches!(b.get(n), Some(b'\\' | b'/'))
}

/// `hasFilesystemPrefix`: a drive, `/`, `~/`, `./` or `../`.
fn has_filesystem_prefix(clean: &str) -> bool {
    drive_prefix(clean) || clean.starts_with('/') || clean.starts_with("~/") || dot_prefix(clean)
}

/// Removes a `:line[-end][:col]` tail (`/(?::\d+(?:-\d+)?)(?::\d+)?$/`).
fn strip_line_tail(s: &str) -> &str {
    let digits = |t: &str| -> usize { t.bytes().rev().take_while(u8::is_ascii_digit).count() };
    // The optional `:col`, then the required `:line[-end]`; the regex takes the longest tail.
    let try_tail = |t: &str| -> Option<usize> {
        let n = digits(t);
        if n == 0 {
            return None;
        }
        let mut cut = t.len() - n;
        if t[..cut].ends_with('-') {
            let m = digits(&t[..cut - 1]);
            if m > 0 && t[..cut - 1 - m].ends_with(':') {
                return Some(cut - 1 - m - 1);
            }
        }
        if t[..cut].ends_with(':') {
            cut -= 1;
            return Some(cut);
        }
        None
    };
    let Some(first) = try_tail(s) else { return s };
    // `(:line[-end])(:col)`: a second tail before the first makes the first one `:col`.
    match try_tail(&s[..first]) {
        Some(second) if !s[first..].contains('-') => &s[..second],
        _ => &s[..first],
    }
}

/// `hasFilenameExtension`: the last part ends in `.ext`, the extension a letter then up to 7
/// word characters, or `7z`.
fn has_filename_extension(clean: &str) -> bool {
    let without = strip_line_tail(clean);
    let base = without.rsplit(['\\', '/']).next().unwrap_or("");
    let Some(dot) = base.rfind('.') else { return false };
    let ext = &base[dot + 1..];
    ext == "7z" || (!ext.is_empty() && ext.len() <= 12 && ext.as_bytes()[0].is_ascii_alphabetic() && ext.chars().all(w))
}

/// `SCALED_IMAGE`: the end of a retina image name, `logo@2x.png`. `end` is the text after the `@`.
fn scaled_image(end: &str) -> bool {
    let end = end.to_ascii_lowercase();
    let end = end.trim_end_matches(|c: char| c.is_ascii_digit() || c == ':');
    end.strip_prefix(|c: char| c.is_ascii_digit()).and_then(|r| r.strip_prefix("x.")).is_some_and(|e| matches!(e, "png" | "jpg" | "jpeg" | "webp" | "gif" | "avif" | "heic"))
}

/// `looksLikePackageSpec`: `@` with no filesystem prefix (`@scope/pkg`, `tar@6.2.1`).
fn looks_like_package_spec(clean: &str) -> bool {
    // `node_modules/@types/node/index.d.ts` is a path, and `logo@2x.png` is an image.
    if clean.split_once('@').is_some_and(|(n, r)| !n.is_empty() && !n.contains(['/', '\\']) && scaled_image(r)) {
        return false;
    }
    clean.split(['\\', '/']).next().is_some_and(|s| s.contains('@')) && !has_filesystem_prefix(clean)
}

/// `/^file:\/\//i` and the quotes `/^["']|["']$/g`, removed.
fn clean_href(text: &str) -> &str {
    let mut t = text;
    if t.get(..7).is_some_and(|p| p.eq_ignore_ascii_case("file://")) {
        t = &t[7..];
    }
    let t = t.strip_prefix(['"', '\'']).unwrap_or(t);
    t.strip_suffix(['"', '\'']).unwrap_or(t)
}

/// `&&`, `||` or one of `|<>;&`.
fn has_shell_operator(t: &str) -> bool {
    t.contains("&&") || t.contains("||") || t.contains(['|', '<', '>', ';', '&'])
}

/// `looksLikeSpacedFilePath`: a path with a space, a directory separator and a filename.
fn looks_like_spaced_file_path(text: &str) -> bool {
    let clean = clean_href(text);
    if clean.is_empty() || !clean.chars().any(char::is_whitespace) || has_shell_operator(clean) {
        return false;
    }
    if !clean.contains(['\\', '/']) || looks_like_package_spec(clean) {
        return false;
    }
    has_filename_extension(clean)
}

/// `looksLikeShellCommand`.
pub fn looks_like_shell_command(text: &str) -> bool {
    let t = text.trim();
    if t.is_empty() {
        return false;
    }
    if has_shell_operator(t) || t.starts_with(['-', '+']) {
        return true;
    }
    if t.chars().any(char::is_whitespace) {
        return !looks_like_spaced_file_path(t);
    }
    let base = strip_exec_ext(t).unwrap_or(t);
    SHELL_LAUNCHERS.contains(&base.to_ascii_lowercase().as_str())
}

/// `isExternalUrl`: `http://` or `https://`, any case.
pub fn is_external_url(href: &str) -> bool {
    let l = href.get(..8).unwrap_or(href).to_ascii_lowercase();
    l.starts_with("http://") || l.starts_with("https://")
}

/// `looksLikeFilePath`.
pub fn looks_like_file_path(href: &str) -> bool {
    let h = href.trim();
    if h.is_empty() || h.starts_with('#') {
        return false;
    }
    let lower = h.to_ascii_lowercase();
    const SCHEMES: &[&str] = &["http:", "https:", "mailto:", "tel:", "data:", "javascript:", "spill:", "artifact:", "job:", "agent:", "conflict:"];
    if SCHEMES.iter().any(|s| lower.starts_with(s)) || looks_like_shell_command(h) {
        return false;
    }
    let clean = clean_href(h);
    if looks_like_package_spec(clean) {
        return false;
    }
    if !clean.contains(['\\', '/']) && strip_exec_ext(clean).is_some() {
        return false;
    }
    has_filesystem_prefix(clean) || has_filename_extension(clean)
}

/// `looksLikePathInlineCode`: inline code that is a file link. A bare `backend.py` is not one:
/// it needs a filesystem prefix or a directory separator.
pub fn looks_like_path_inline_code(text: &str) -> bool {
    let t = text.trim();
    if t.is_empty() || t.contains('\n') || t.encode_utf16().count() > 260 || t.starts_with(['-', '+']) {
        return false;
    }
    if t.chars().any(char::is_whitespace) {
        return looks_like_spaced_file_path(t);
    }
    if looks_like_shell_command(t) || !looks_like_file_path(t) {
        return false;
    }
    let clean = clean_href(t);
    has_filesystem_prefix(clean) || clean.contains(['\\', '/'])
}

/// `decodeURIComponent`: `None` for a bad escape or bytes that are not UTF-8.
fn percent_decode(s: &str) -> Option<String> {
    let b = s.as_bytes();
    let mut out = Vec::with_capacity(b.len());
    let mut i = 0;
    while i < b.len() {
        if b[i] == b'%' {
            let hex = s.get(i + 1..i + 3).filter(|h| h.bytes().all(|c| c.is_ascii_hexdigit()))?;
            out.push(u8::from_str_radix(hex, 16).ok()?);
            i += 3;
        } else {
            out.push(b[i]);
            i += 1;
        }
    }
    String::from_utf8(out).ok()
}

/// `/^(.+\.\w{1,8}):(\d+)(?:-\d+)?(?::(\d+))?$/`: the path, the line and the column.
fn split_line_suffix(raw: &str) -> Option<(&str, u64, Option<u64>)> {
    let is_digits = |t: &str| !t.is_empty() && t.bytes().all(|c| c.is_ascii_digit());
    // `.+` is greedy: the path takes the last colon that leaves a valid tail.
    for (i, _) in raw.match_indices(':').collect::<Vec<_>>().into_iter().rev() {
        let (path, tail) = (&raw[..i], &raw[i + 1..]);
        let Some(dot) = path.rfind('.') else { continue };
        let ext = &path[dot + 1..];
        if dot == 0 || ext.is_empty() || ext.len() > 8 || !ext.chars().all(w) {
            continue;
        }
        let (line_part, col) = match tail.split_once(':') {
            Some((l, c)) if is_digits(c) => (l, Some(c)),
            Some(_) => continue,
            None => (tail, None),
        };
        let line = match line_part.split_once('-') {
            Some((l, e)) if is_digits(e) => l,
            Some(_) => continue,
            None => line_part,
        };
        if !is_digits(line) {
            continue;
        }
        return Some((path, line.parse().ok()?, col.and_then(|c| c.parse().ok())));
    }
    None
}

/// `parseFileHref`: the path and the `:line[:col]` tail of a file link, `None` when it is not one.
pub fn parse_file_href(href: &str) -> Option<FileHref> {
    if !looks_like_file_path(href) {
        return None;
    }
    let t = href.trim();
    let t = t.strip_prefix(['"', '\'']).unwrap_or(t);
    let mut raw = t.strip_suffix(['"', '\'']).unwrap_or(t).to_owned();
    let (mut line, mut col) = (None, None);
    if let Some((p, l, c)) = split_line_suffix(&raw) {
        (line, col) = (Some(l), c);
        raw = p.to_owned();
    }
    if raw.get(..5).is_some_and(|p| p.eq_ignore_ascii_case("file:")) {
        // `new URL(raw)`: a local host only, no query, no fragment, no encoded separator.
        let rest = raw[5..].strip_prefix("//")?;
        let (host, path) = rest.split_at(rest.find('/').unwrap_or(rest.len()));
        if !(host.is_empty() || host.eq_ignore_ascii_case("localhost")) || path.contains(['?', '#']) {
            return None;
        }
        let lower = path.to_ascii_lowercase();
        if lower.contains("%2f") || lower.contains("%5c") {
            return None;
        }
        raw = percent_decode(path)?;
    } else if let Some(colon) = raw.find(':')
        && colon > 0
        && raw.as_bytes()[0].is_ascii_alphabetic()
        && raw[1..colon].bytes().all(|c| c.is_ascii_alphanumeric() || matches!(c, b'+' | b'.' | b'-'))
        && !drive_prefix(&raw)
    {
        return None;
    }
    if raw.chars().any(|c| (c as u32) < 0x20 || c as u32 == 0x7f) {
        return None;
    }
    let b = raw.as_bytes();
    if b.len() >= 4 && b[0] == b'/' && drive_prefix(&raw[1..]) {
        raw.remove(0);
    }
    if raw.is_empty() {
        return None;
    }
    Some(FileHref { path: raw, line, col })
}

/// `looksLikeSpillUri`.
fn looks_like_spill_uri(t: &str) -> bool {
    let ok = |p: &str| !p.is_empty() && p.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'));
    t.len() <= 200 && t.strip_prefix("spill://").and_then(|r| r.split_once('/')).is_some_and(|(a, b)| ok(a) && ok(b))
}

/// `looksLikeJobId`.
fn looks_like_job_id(t: &str) -> bool {
    if t.is_empty() || t.len() > 80 || t.contains(['\\', '/']) || t.chars().any(char::is_whitespace) {
        return false;
    }
    let alnum = |s: &str| s.bytes().all(|c| c.is_ascii_alphanumeric());
    if let Some(h) = t.strip_prefix("job_") {
        return h.len() == 12 && h.bytes().all(|c| c.is_ascii_hexdigit());
    }
    let Some(rest) = t.strip_prefix("local-") else { return false };
    for kind in ["swarm-", "cmd-", "cmdbatch-"] {
        if let Some(id) = rest.strip_prefix(kind)
            && id.as_bytes().first().is_some_and(u8::is_ascii_alphanumeric)
            && id.bytes().all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'-'))
        {
            return true;
        }
    }
    (1..=32).contains(&rest.len()) && alnum(rest)
}

/// `classifyTranscriptTarget`, kind `file`: the file that a press on a link of the transcript
/// opens, `None` for a URL, a spill, a job, a command or text that is not a path.
pub fn file_target(href: &str) -> Option<String> {
    let h = href.trim();
    if h.is_empty() || is_external_url(h) || looks_like_spill_uri(h) || looks_like_job_id(h) || h.starts_with("#command/") {
        return None;
    }
    if let Some(enc) = h.strip_prefix("#file/") {
        return percent_decode(enc).filter(|p| !p.is_empty() && looks_like_file_path(p));
    }
    looks_like_path_inline_code(h).then(|| h.to_owned())
}

/// `looksLikeSpillUri`, public for the link router.
pub fn is_spill_uri(href: &str) -> bool {
    looks_like_spill_uri(href.trim())
}

/// `looksLikeJobId`, public for the link router.
pub fn is_job_id(href: &str) -> bool {
    looks_like_job_id(href.trim())
}

/// `classifyTranscriptTarget(href).kind != "none"` for the kinds that this client opens: a URL,
/// a spill, a job and a file. React has no command index here either, so a `#command/` link
/// that names no live command is kind `none`.
pub fn link_opens(href: &str) -> bool {
    let h = href.trim();
    !h.is_empty() && (is_external_url(h) || looks_like_spill_uri(h) || looks_like_job_id(h) || file_target(h).is_some())
}

/// What a press on the goal of a tool row opens (`AgentLinkKind`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum GoalKind {
    None,
    File,
    Url,
    Command,
    Image,
    Workspace,
    Job,
    Spill,
}

/// `classifyActionGoal` (`lib/agentLinks.ts`): what the goal `goal` of a call of tool `kind` is.
/// `kind` is the Marionette name of the tool ("read_file").
pub fn goal_kind(kind: &str, goal: &str) -> GoalKind {
    let (k, g) = (kind.to_lowercase(), goal.trim());
    if g.is_empty() {
        return GoalKind::None;
    }
    match k.as_str() {
        "view_image" => return GoalKind::Image,
        "open_project" => return GoalKind::Workspace,
        "read_file" | "write_file" | "edit_file" | "hash_edit" => return GoalKind::File,
        "web_fetch" => return GoalKind::Url,
        // The query of a search is text, also when it looks like a command. The goal of a batch is
        // a count, and a job of workers belongs in the Jobs card.
        "web_search" | "query_wiki" | "run_command_batch" | "run_implement" | "run_parallel" | "run_swarm" | "route_task" => return GoalKind::None,
        "run_command" | "run_ipython" | "shell" | "bash" | "execute" => return GoalKind::Command,
        _ if k.contains("codegraph") || k.starts_with("search_") => return GoalKind::None,
        _ => {}
    }
    if is_external_url(g) {
        GoalKind::Url
    } else if k == "spill" || looks_like_spill_uri(g) {
        GoalKind::Spill
    } else if k == "job" || looks_like_job_id(g) {
        GoalKind::Job
    } else if looks_like_shell_command(g) {
        if k.is_empty() || k == "run_terminal" { GoalKind::Command } else { GoalKind::None }
    } else if looks_like_file_path(g) {
        GoalKind::File
    } else {
        GoalKind::None
    }
}

/// `openAgentFile`: the `shell::OPEN_FILE` value of a press on a file link. It is not trusted:
/// a path that does not resolve gives a notice and opens no tab.
pub fn open_request(target: &str) -> Option<Value> {
    let f = parse_file_href(target)?;
    let mut req = json!({ "path": f.path });
    if let Some(l) = f.line {
        req["line"] = json!(l);
    }
    if let Some(c) = f.col {
        req["col"] = json!(c);
    }
    Some(req)
}

/// The inline code spans of `src` outside fenced code (each content as written, and trimmed).
/// The timeline asks for this set to know which inline code is a link.
pub fn inline_code_paths(src: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut code = CodeLines::new();
    for line in src.split('\n') {
        if code.is_code(line) {
            continue;
        }
        let b = line.as_bytes();
        let mut i = 0;
        while i < b.len() {
            if b[i] != b'`' {
                i += 1;
                continue;
            }
            let n = b[i..].iter().take_while(|&&c| c == b'`').count();
            let start = i + n;
            let mut j = start;
            let mut close = None;
            while j < b.len() {
                if b[j] == b'`' {
                    let m = b[j..].iter().take_while(|&&c| c == b'`').count();
                    if m == n {
                        close = Some(j);
                        break;
                    }
                    j += m;
                } else {
                    j += 1;
                }
            }
            let Some(end) = close else {
                i = start;
                continue;
            };
            let body = &line[start..end];
            for code in [body, body.trim()] {
                if looks_like_path_inline_code(code) && !out.iter().any(|c| c == code) {
                    out.push(code.to_owned());
                }
            }
            i = end + n;
        }
    }
    out
}

// ---- `autolinkAgentText` ----

/// A node of the `BARE_PATH` pattern. [`Pat::m`] matches it as JavaScript does: alternatives in
/// order, greedy and lazy repeats with backtracking, so the same text gives the same link.
enum Pat {
    Set(fn(char) -> bool),
    Lit(char),
    Seq(Vec<Pat>),
    Alt(Vec<Pat>),
    Rep(Box<Pat>, usize, Option<usize>, bool),
    /// A lookahead: the rest of the line holds a space.
    SpaceAhead,
    /// The end lookahead `(?=[\s).,]|$)`.
    EndAhead,
}

/// The work limit of one line. A line that needs more steps gets no links (the regex of React
/// would finish, but a pathological line must not stall a frame).
const STEP_LIMIT: usize = 200_000;

/// The longest path in chars. The matcher calls itself for each char, so this bounds its stack.
const PATH_MAX: usize = 512;

struct Run<'a> {
    s: &'a [char],
    steps: std::cell::Cell<usize>,
    /// Where the match that runs now ends at the latest.
    end: std::cell::Cell<usize>,
}

impl Pat {
    fn m(&self, r: &Run, i: usize, k: &mut dyn FnMut(usize) -> bool) -> bool {
        let n = r.steps.get() + 1;
        r.steps.set(n);
        if n > STEP_LIMIT || i > r.end.get() {
            return false;
        }
        let s = r.s;
        match self {
            Pat::Set(f) => i < s.len() && f(s[i]) && k(i + 1),
            Pat::Lit(c) => i < s.len() && s[i] == *c && k(i + 1),
            Pat::Seq(v) => seq(v, r, i, k),
            Pat::Alt(v) => v.iter().any(|a| a.m(r, i, k)),
            Pat::Rep(p, min, max, greedy) => rep(p, *min, *max, *greedy, r, i, 0, k),
            Pat::SpaceAhead => s[i..].contains(&' ') && k(i),
            Pat::EndAhead => (i == s.len() || s[i].is_whitespace() || matches!(s[i], ')' | '.' | ',')) && k(i),
        }
    }
}

fn seq(v: &[Pat], r: &Run, i: usize, k: &mut dyn FnMut(usize) -> bool) -> bool {
    match v.split_first() {
        None => k(i),
        Some((first, rest)) => first.m(r, i, &mut |j| seq(rest, r, j, &mut *k)),
    }
}

#[allow(clippy::too_many_arguments)]
fn rep(p: &Pat, min: usize, max: Option<usize>, greedy: bool, r: &Run, i: usize, count: usize, k: &mut dyn FnMut(usize) -> bool) -> bool {
    let more = max.is_none_or(|m| count < m);
    let again = |k: &mut dyn FnMut(usize) -> bool| more && p.m(r, i, &mut |j| j != i && rep(p, min, max, greedy, r, j, count + 1, &mut *k));
    if greedy {
        again(k) || (count >= min && k(i))
    } else {
        (count >= min && k(i)) || again(k)
    }
}

fn plus(p: Pat) -> Pat {
    Pat::Rep(Box::new(p), 1, None, true)
}
fn star(p: Pat) -> Pat {
    Pat::Rep(Box::new(p), 0, None, true)
}
fn word_dot_dash(c: char) -> bool {
    w(c) || c == '.' || c == '-'
}
fn word_dash(c: char) -> bool {
    w(c) || c == '-'
}
fn sep(c: char) -> bool {
    c == '\\' || c == '/'
}

/// `(?:[A-Za-z]:[\\/]|\/|\.{1,2}[\\/])`.
fn prefix() -> Pat {
    Pat::Alt(vec![
        Pat::Seq(vec![Pat::Set(|c| c.is_ascii_alphabetic()), Pat::Lit(':'), Pat::Set(sep)]),
        Pat::Lit('/'),
        Pat::Seq(vec![Pat::Rep(Box::new(Pat::Lit('.')), 1, Some(2), true), Pat::Set(sep)]),
    ])
}

/// `\.\w{1,8}(?::\d+){0,2}`.
fn ext_tail() -> Vec<Pat> {
    vec![
        Pat::Lit('.'),
        Pat::Rep(Box::new(Pat::Set(w)), 1, Some(8), true),
        Pat::Rep(Box::new(Pat::Seq(vec![Pat::Lit(':'), plus(Pat::Set(|c| c.is_ascii_digit()))])), 0, Some(2), true),
    ]
}

/// `BARE_PATH` after its lead: the three forms in React's order, each with the end lookahead.
fn bare_path() -> Pat {
    // `[\w.-]+(?: [\w-]+)*` and `[\w-]+(?: [\w-]+)*`.
    let spaced = |first: fn(char) -> bool| Pat::Seq(vec![plus(Pat::Set(first)), star(Pat::Seq(vec![Pat::Lit(' '), plus(Pat::Set(word_dash))]))]);
    let mut a = vec![prefix(), Pat::SpaceAhead, plus(Pat::Seq(vec![spaced(word_dot_dash), Pat::Set(sep)])), spaced(word_dash)];
    a.extend(ext_tail());
    let mut b = vec![prefix(), Pat::Rep(Box::new(Pat::Set(|c| !c.is_whitespace() && !matches!(c, '`' | '"' | '\'' | '<' | '>' | ']' | '|'))), 1, None, false)];
    b.extend(ext_tail());
    let mut c = vec![plus(Pat::Seq(vec![plus(Pat::Set(word_dot_dash)), Pat::Lit('/')])), plus(Pat::Set(word_dot_dash))];
    c.extend(ext_tail());
    Pat::Alt([a, b, c].into_iter().map(|mut v| {
        v.push(Pat::EndAhead);
        Pat::Seq(v)
    }).collect())
}

/// Finds the code blocks of a Markdown text, one line after the other.
struct CodeLines {
    /// The fence that is open: its char, its length and its quote depth.
    fence: Option<(char, usize, usize)>,
    quotes: usize,
    /// Can an indented code block start or go on at the next line?
    indent: bool,
    /// The content column of each open list item, the outer one first.
    list: Vec<usize>,
}

impl CodeLines {
    fn new() -> Self {
        Self { fence: None, quotes: 0, indent: true, list: Vec::new() }
    }

    /// Is `line`, the next one, code or a fence?
    fn is_code(&mut self, line: &str) -> bool {
        let (mut text, mut quotes) = (line.trim_end(), 0);
        while self.fence.is_none_or(|f| quotes < f.2)
            && let Some(rest) = text.trim_start_matches(' ').strip_prefix('>')
        {
            (text, quotes) = (rest.strip_prefix(' ').unwrap_or(rest), quotes + 1);
        }
        if let Some((c, n, _)) = self.fence.filter(|f| quotes == f.2) {
            let t = text.trim_start();
            if run(t, c) >= n && t.chars().all(|x| x == c) {
                (self.fence, self.indent) = (None, true);
            }
            return true;
        }
        // The end of a quote ends its fence.
        self.fence = None;
        let mut t = text.trim_start();
        // Only spaces and tabs are an indent.
        let inset = columns(&text[..text.len() - text.trim_start_matches([' ', '\t']).len()]);
        if quotes > self.quotes {
            self.indent = true;
            self.list.clear();
        }
        self.quotes = quotes;
        if t.is_empty() {
            self.indent = true;
            return false;
        }
        let item = list_item(t);
        if self.indent || item.is_some() || heading(t) {
            while self.list.last().is_some_and(|&c| inset < c) {
                self.list.pop();
            }
        }
        if self.indent && inset >= self.list.last().unwrap_or(&0) + 4 {
            return true;
        }
        if let Some(rest) = item {
            let mark = &text[..text.len() - rest.len()];
            let (end, content) = (columns(mark.trim_end()), columns(mark));
            // More than four spaces after the mark: the item starts with an indented code block.
            self.list.push(if content > end + 4 { end + 1 } else { content });
            t = rest;
        }
        // A heading does not stay open, so code can follow it at once.
        self.indent = heading(t);
        let c = if t.starts_with('~') { '~' } else { '`' };
        let n = run(t, c);
        if n < 3 || (c == '`' && t[n..].contains('`')) {
            return false;
        }
        self.fence = Some((c, n, quotes));
        true
    }
}

/// How many `c` are at the start of `t`?
fn run(t: &str, c: char) -> usize {
    t.chars().take_while(|x| *x == c).count()
}

/// Is `t` a heading (`# Title`)?
fn heading(t: &str) -> bool {
    matches!(run(t, '#'), n @ 1..=6 if t[n..].is_empty() || t[n..].starts_with([' ', '\t']))
}

/// The width of `t`, where a tab goes to the next multiple of four.
fn columns(t: &str) -> usize {
    t.chars().fold(0, |n, c| if c == '\t' { n / 4 * 4 + 4 } else { n + 1 })
}

/// The text of a list item after its mark (`- `, `* `, `+ `, `1. `, `1) `).
fn list_item(t: &str) -> Option<&str> {
    let digits = t.bytes().take_while(u8::is_ascii_digit).count();
    let rest = if digits > 0 { t[digits..].strip_prefix(['.', ')']) } else { t.strip_prefix(['-', '*', '+']) }?;
    rest.starts_with([' ', '\t']).then(|| rest.trim_start())
}

/// `autolinkAgentText`: each bare path of the prose becomes `` [`path`](path) `` (a path with a
/// space gets `<path>` as its destination). Fenced code, inline code and links stay as they are.
/// Bare URLs stay: the Markdown reader links them itself.
pub fn autolink(text: &str) -> String {
    let pat = bare_path();
    let mut code = CodeLines::new();
    let line = |l: &str| if code.is_code(l) { l.to_owned() } else { autolink_line(&pat, l) };
    text.split('\n').map(line).collect::<Vec<_>>().join("\n")
}

/// `MarkdownLink` with kind `none` draws its label as plain text (`<span>{children}</span>`).
/// Each such link of the prose becomes its label, so the Markdown draws no link for it. This
/// Images (`![alt](src)`), fenced code and inline code stay as they are.
pub fn unlink_dead(text: &str) -> String {
    let mut code = CodeLines::new();
    let line = |l: &str| if code.is_code(l) || !l.contains("](") { l.to_owned() } else { unlink_line(l) };
    text.split('\n').map(line).collect::<Vec<_>>().join("\n")
}

/// The destination of a Markdown link as the reader gives it: `<a b>` loses its brackets, and a
/// title after the destination is not part of it.
fn link_dest(raw: &str) -> &str {
    let t = raw.trim();
    if let Some(inner) = t.strip_prefix('<').and_then(|r| r.split_once('>')).map(|(a, _)| a) {
        return inner;
    }
    t.split_whitespace().next().unwrap_or("")
}

fn unlink_line(line: &str) -> String {
    let mut slots = Vec::new();
    let work = protect(line, &mut slots, code_span);
    let mut out = String::with_capacity(work.len());
    let mut i = 0;
    while i < work.len() {
        let image = work[..i].ends_with('!');
        if !image && let Some((close, n)) = md_link(&work[i..]) {
            let link = &work[i..i + n];
            let dest = restore(&link[close + 2..n - 1], &slots);
            if link_opens(link_dest(&dest)) {
                out.push_str(link);
            } else {
                out.push_str(&link[1..close]);
            }
            i += n;
            continue;
        }
        let c = work[i..].chars().next().unwrap_or(' ');
        out.push(c);
        i += c.len_utf8();
    }
    restore(&out, &slots)
}

/// Replaces each match of `find` (a function that gives the end of a match at a start) with a
/// placeholder slot, as `line.replace(re, protect)` does.
fn protect(work: &str, slots: &mut Vec<String>, find: impl Fn(&str) -> Option<usize>) -> String {
    let mut out = String::with_capacity(work.len());
    let mut i = 0;
    while i < work.len() {
        if let Some(n) = find(&work[i..]) {
            out.push_str(&format!("\u{0}{}\u{0}", slots.len()));
            slots.push(work[i..i + n].to_owned());
            i += n;
        } else {
            let c = work[i..].chars().next().unwrap_or(' ');
            out.push(c);
            i += c.len_utf8();
        }
    }
    out
}

/// `` /`[^`\n]+`/ ``.
fn code_span(t: &str) -> Option<usize> {
    let rest = t.strip_prefix('`')?;
    let n = rest.find('`')?;
    (n > 0).then_some(n + 2)
}

/// A link `[label](dest)` at the start of `t`: the place of its `]` and its length. The label and
/// the destination can hold brackets in pairs, as in `app/(home)/page.tsx`.
fn md_link(t: &str) -> Option<(usize, usize)> {
    let close = 1 + closing(t.strip_prefix('[')?, '[', ']')?;
    let after = t[close + 1..].strip_prefix('(')?;
    // Brackets in `<dest>` need no pair.
    let from = if after.starts_with('<') { after.find('>')? } else { 0 };
    let n = match title_end(&after[from..]) {
        Some(n) => from + n,
        None => from + closing(&after[from..], '(', ')')?,
    };
    (n > 0).then_some((close, close + 2 + n + 1))
}

/// The place of the `)` after a quoted title. The brackets in the title need no pair.
fn title_end(t: &str) -> Option<usize> {
    let open = t.find([' ', '\t'])?;
    let title = t[open..].trim_start();
    let at = t.len() - title.len();
    let quote = title.chars().next().filter(|c| matches!(c, '"' | '\''))?;
    if closing(&t[..at], '(', ')').is_some() {
        return None;
    }
    let end = at + 1 + closing(&title[1..], quote, quote)? + 1;
    let rest = t[end..].trim_start();
    rest.starts_with(')').then_some(t.len() - rest.len())
}

/// The place of the `close` that has no `open` before it in `t`. A `\` takes the next char out.
fn closing(t: &str, open: char, close: char) -> Option<usize> {
    let (mut depth, mut escaped) = (0usize, false);
    for (i, c) in t.char_indices() {
        if escaped {
            escaped = false;
        } else if c == '\\' {
            escaped = true;
        } else if c == close {
            if depth == 0 {
                return Some(i);
            }
            depth -= 1;
        } else if c == open {
            depth += 1;
        }
    }
    None
}

/// `/<https?:\/\/[^>]+>/`.
fn angle_url(t: &str) -> Option<usize> {
    let rest = t.strip_prefix('<')?;
    let body = rest.strip_prefix("https://").or_else(|| rest.strip_prefix("http://"))?;
    let n = body.find('>')?;
    (n > 0).then_some(1 + (rest.len() - body.len()) + n + 1)
}

fn autolink_line(pat: &Pat, line: &str) -> String {
    let mut slots = Vec::new();
    let work = protect(line, &mut slots, code_span);
    let work = protect(&work, &mut slots, |t| md_link(t).map(|l| l.1));
    let work = protect(&work, &mut slots, angle_url);
    let chars: Vec<char> = work.chars().collect();
    let run = Run { s: &chars, steps: std::cell::Cell::new(0), end: std::cell::Cell::new(0) };
    let mut out = String::with_capacity(work.len());
    let (mut i, mut done) = (0usize, 0usize);
    // `(?:^|[\s(])(...)`: a path starts at the line start or after a space or `(`.
    while i <= chars.len() {
        let start = if i == 0 { Some(0) } else if chars[i - 1].is_whitespace() || chars[i - 1] == '(' { Some(i) } else { None };
        let mut end = None;
        if let Some(st) = start
            && st < chars.len()
        {
            run.end.set(st + PATH_MAX);
            pat.m(&run, st, &mut |e| {
                end = Some(e);
                true
            });
        }
        if run.steps.get() > STEP_LIMIT {
            return line.to_owned();
        }
        match (start, end) {
            (Some(st), Some(e)) => {
                let path: String = chars[st..e].iter().collect();
                if !is_external_url(&path) && looks_like_file_path(&path) {
                    out.extend(&chars[done..st]);
                    // Markdown takes the `\` of `\_` away.
                    let dest = path.replace('\\', "\\\\");
                    let dest = if path.chars().any(char::is_whitespace) { format!("<{dest}>") } else { dest };
                    out.push_str(&format!("[`{path}`]({dest})"));
                    done = e;
                }
                // `lastIndex` moves to the end of the match whether or not it was replaced.
                i = e.max(st + 1);
            }
            _ => i += 1,
        }
    }
    out.extend(&chars[done.min(chars.len())..]);
    restore(&out, &slots)
}

/// Puts the protected text back (`/\u0000(\d+)\u0000/g`).
fn restore(work: &str, slots: &[String]) -> String {
    let mut out = String::with_capacity(work.len());
    let mut rest = work;
    while let Some(a) = rest.find('\u{0}') {
        out.push_str(&rest[..a]);
        let tail = &rest[a + 1..];
        match tail.find('\u{0}').filter(|&b| b > 0 && tail[..b].bytes().all(|c| c.is_ascii_digit())) {
            Some(b) => {
                // The text of a slot can hold a slot that is older: a link with code as its label.
                if let Some((n, text)) = tail[..b].parse::<usize>().ok().and_then(|n| Some((n, slots.get(n)?))) {
                    out.push_str(&restore(text, &slots[..n]));
                }
                rest = &tail[b + 1..];
            }
            None => {
                out.push('\u{0}');
                rest = tail;
            }
        }
    }
    out.push_str(rest);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_goal_of_a_call_is_what_react_says() {
        use GoalKind::*;
        for (kind, goal, want) in [
            ("read_file", "Makefile", File),
            ("run_command", "ls | wc", Command),
            ("run_command_batch", "command batch (3 commands)", None),
            ("search_files", "a|b", None),
            ("web_fetch", "example.com", Url),
            ("list_files", "https://example.com", Url),
            ("read_output", "spill://f3caa9860da7/call_7", Spill),
            ("wait", "job_0123456789ab", Job),
            ("list_files", "src/lib.rs", File),
            ("open_project", "/Users/dev/work", Workspace),
            ("view_image", "a.png", Image),
            ("grep", "TODO|FIXME", None),
            ("read_file", " ", None),
        ] {
            assert_eq!(goal_kind(kind, goal), want, "{kind} {goal}");
        }
    }

    #[test]
    fn file_paths() {
        assert!(looks_like_file_path("webapp/src/App.tsx"));
        assert!(looks_like_file_path("C:\\a\\b.py"));
        assert!(looks_like_file_path("./foo/bar.py:12"));
        assert!(!looks_like_file_path("https://x.com"));
        assert!(!looks_like_file_path("mailto:a@b.c"));
        assert!(!looks_like_file_path("npm.cmd"));
        assert!(!looks_like_file_path("pytest -q"));
        assert!(!looks_like_file_path("python setup.py"));
        assert!(looks_like_file_path("/Users/me/My Projects/app.ts"));
        assert!(looks_like_file_path("\"/Users/me/My Projects/app.ts\""));
        assert!(!looks_like_file_path("anysphere/ui"));
        assert!(looks_like_file_path("package.json"));
        assert!(looks_like_file_path("/tmp/@scope/pkg/index.ts"));
        for spec in ["@anysphere/ui", "@cursor/july@0.1.40", "tar@6.2.1", "@/lib/utils"] {
            assert!(!looks_like_file_path(spec), "{spec}");
            assert!(!looks_like_path_inline_code(spec), "{spec}");
        }
    }

    #[test]
    fn inline_code() {
        assert!(looks_like_path_inline_code("harness/server.py"));
        assert!(!looks_like_path_inline_code("foo.py:3"));
        assert!(looks_like_path_inline_code("src/foo.py:3"));
        assert!(!looks_like_path_inline_code("--flag"));
        assert!(!looks_like_path_inline_code("npm install"));
        assert!(looks_like_path_inline_code("/Users/me/My Projects/app.ts"));
        assert!(looks_like_path_inline_code("/Users/me/My Projects/app.ts:12"));
        assert!(!looks_like_path_inline_code("backend.py"));
        assert!(!looks_like_path_inline_code("job_thread_id"));
        assert!(!looks_like_path_inline_code("package.json"));
        assert!(looks_like_path_inline_code("~/Downloads/security-assessment-report.md"));
        assert!(looks_like_path_inline_code("~/Projects/Puppetmaster/puppetmaster/router.py"));
    }

    #[test]
    fn hrefs() {
        let f = |p: &str, l: Option<u64>, c: Option<u64>| Some(FileHref { path: p.into(), line: l, col: c });
        assert_eq!(parse_file_href("/Users/me/My Projects/app.ts:12"), f("/Users/me/My Projects/app.ts", Some(12), None));
        assert_eq!(parse_file_href("\"/Users/me/My Projects/app.ts\""), f("/Users/me/My Projects/app.ts", None, None));
        assert_eq!(parse_file_href("src/main.py:10"), f("src/main.py", Some(10), None));
        assert_eq!(parse_file_href("src/main.py:10:4"), f("src/main.py", Some(10), Some(4)));
        assert_eq!(parse_file_href("src/main.py:165-210"), f("src/main.py", Some(165), None));
        assert_eq!(parse_file_href("file:///C:/proj/a.ts"), f("C:/proj/a.ts", None, None));
        assert_eq!(parse_file_href("file:///tmp/space%20%2520.txt:12:3"), f("/tmp/space %20.txt", Some(12), Some(3)));
        assert_eq!(parse_file_href("file://localhost/tmp/a%23b.txt").map(|h| h.path), Some("/tmp/a#b.txt".into()));
        assert_eq!(parse_file_href("/tmp/literal%20.txt").map(|h| h.path), Some("/tmp/literal%20.txt".into()));
        assert_eq!(parse_file_href("file://server/share/a.txt"), None);
        assert_eq!(parse_file_href("file:///tmp/%00.txt"), None);
        assert_eq!(parse_file_href("file:///tmp/a.txt%3A12").map(|h| h.path), Some("/tmp/a.txt:12".into()));
    }

    #[test]
    fn targets() {
        assert_eq!(file_target("harness/compaction_residual.py").as_deref(), Some("harness/compaction_residual.py"));
        assert_eq!(file_target("#file/src%2Fa.ts").as_deref(), Some("src/a.ts"));
        assert_eq!(file_target("backend.py"), None);
        assert_eq!(file_target("https://example.com/a.py"), None);
        assert_eq!(file_target("spill://s/c"), None);
        assert_eq!(file_target("job_abcdef012345"), None);
        assert_eq!(open_request("src/a.py:3:2"), Some(json!({"path": "src/a.py", "line": 3, "col": 2})));
    }

    #[test]
    fn autolinks() {
        let out = autolink("See https://example.com/docs and webapp/src/App.tsx please.");
        assert!(out.contains("[`webapp/src/App.tsx`](webapp/src/App.tsx)"), "{out}");
        assert!(out.contains("https://example.com/docs and"), "{out}");
        let out = autolink("Open /Users/me/My Projects/app.ts next.");
        assert!(out.contains("[`/Users/me/My Projects/app.ts`](</Users/me/My Projects/app.ts>)"), "{out}");
        let src = "The critical tar@6.2.1 finding and @anysphere/ui stay plain.";
        assert_eq!(autolink(src), src);
        let src = "```\npath/to/x.py\n```\nAlready [ok](src/a.ts) and `keep/me.py`.";
        assert_eq!(autolink(src), src);
        let src = "Starting Plan Steps Done job_thread_id backend.py PROGRESS.";
        assert_eq!(autolink(src), src);
        let src = "Dispatched job_abcdef012345 and local-swarm-a1 already.";
        assert_eq!(autolink(src), src);
        assert_eq!(autolink("Edit ~/Projects/x/router.py now"), "Edit ~/Projects/x/router.py now");
        assert_eq!(autolink("(see harness/a.py:12, then b/c.rs)"), "(see [`harness/a.py:12`](harness/a.py:12), then [`b/c.rs`](b/c.rs))");
    }

    #[test]
    fn dead_links() {
        assert_eq!(unlink_dead(&autolink("see src/a.py now")), autolink("see src/a.py now"));
        assert_eq!(unlink_dead("[x](bare.py)"), "x");
        assert_eq!(unlink_dead("[x](src/a.py)"), "[x](src/a.py)");
        assert_eq!(unlink_dead("[x](https://e.com/a)"), "[x](https://e.com/a)");
        assert_eq!(unlink_dead("[x](job_0123456789ab)"), "[x](job_0123456789ab)");
        assert_eq!(unlink_dead("[x](#command/abc)"), "x");
        assert_eq!(unlink_dead("![x](bare.png)"), "![x](bare.png)");
        assert_eq!(unlink_dead("`[x](bare.py)`"), "`[x](bare.py)`");
        assert_eq!(unlink_dead("```\n[x](bare.py)\n```"), "```\n[x](bare.py)\n```");
        assert_eq!(unlink_dead("[`a b.py`](<src/a b.py>)"), "[`a b.py`](<src/a b.py>)");
        assert_eq!(unlink_dead("[x](src/a.py \"title\")"), "[x](src/a.py \"title\")");
        for src in ["[page.tsx](app/(dashboard)/page.tsx)", "[![b](x.png)](https://e.com/a)", "[`foo.py`](src/foo.py)", "[x](src/a.py \"smile :(\")"] {
            assert_eq!(unlink_dead(&autolink(src)), src);
        }
    }

    #[test]
    fn a_code_block_has_no_links() {
        let code = "handlers[name](args) src/a.py";
        for src in [
            format!("~~~\n{code}\n~~~"),
            format!("> ```\n> {code}\n> ```"),
            format!("````\n```\n{code}\n```\n{code}\n````"),
            format!("text\n\n    {code}\n\n    {code}"),
            format!("- ```\n  {code}\n  ```"),
        ] {
            assert_eq!(autolink(&src), src);
            assert_eq!(unlink_dead(&src), src);
        }
        for before in ["> ```\n> a", "- item\n\n    more", "```a``` b\n", "~~~\na\n~~~"] {
            let out = autolink(&format!("{before}\nsee src/a.py"));
            assert!(out.ends_with("[`src/a.py`](src/a.py)"), "{out}");
        }
        assert!(autolink("- item\n\n    src/a.py").contains("]("), "a paragraph of a list item is no code");
        for before in ["## Run\n    ", "- item\n\n        ", "- a\n  - b\n\n        ", "- a\n  - b\n\n  c\n\n      "] {
            let src = format!("{before}{code}");
            assert_eq!(unlink_dead(&autolink(&src)), src);
        }
        assert!(autolink("\n\u{3000}\u{3000}\u{6587} src/a.py").contains("]("), "a wide space is no indent");
    }

    /// Markdown reads `\_` as `_`, so the link doubles each backslash.
    #[test]
    fn a_windows_path_keeps_its_backslashes() {
        let out = autolink(r"see C:\proj\_x\a.py now");
        assert_eq!(out, r"see [`C:\proj\_x\a.py`](C:\\proj\\_x\\a.py) now");
        assert_eq!(unlink_dead(&out), out);
    }

    #[test]
    fn a_very_long_word_does_not_overflow_the_stack() {
        let src = "a".repeat(100_000);
        assert_eq!(autolink(&src), src);
    }

    #[test]
    fn code_spans() {
        let src = "Read `harness/compaction_residual.py` and `backend.py`.\n```\n`in/fence.py`\n```\n`` a/b.rs ``";
        assert_eq!(inline_code_paths(src), vec!["harness/compaction_residual.py".to_owned(), " a/b.rs ".to_owned(), "a/b.rs".to_owned()]);
    }
}
