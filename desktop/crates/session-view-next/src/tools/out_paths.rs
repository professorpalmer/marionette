//! File paths in tool output, as React `lib/clickableOutput.ts` finds them: `PATH_IN_TEXT`
//! for each line, then `pathCandidateValid` (`looksLikeShellCommand`, `looksLikeFilePath` of
//! `lib/agentLinks.ts`). A path that overlaps a URL or a spill URI is not a file link.
//!
//! The predicates copy `marionette_ui::links` (this crate does not depend on it). The pattern is
//! a small backtracking matcher with the same alternatives, order and greedy repeats as the JS
//! regex, so a line gives the same matches.

use std::ops::Range;

/// JS `\w` without the `u` flag.
fn wd(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_'
}
/// `[\w.-]`.
fn wdd(b: u8) -> bool {
    wd(b) || b == b'.' || b == b'-'
}
/// The first character of `PATH_DIR`: `[\w.@-]`.
fn dir(b: u8) -> bool {
    wdd(b) || b == b'@'
}
/// `[\w.@+-]`.
fn dirs(b: u8) -> bool {
    dir(b) || b == b'+'
}
/// `[\w+-]`.
fn whp(b: u8) -> bool {
    wh(b) || b == b'+'
}
/// `[\w.+-]`.
fn wdp(b: u8) -> bool {
    wdd(b) || b == b'+'
}
/// `[\w-]`.
fn wh(b: u8) -> bool {
    wd(b) || b == b'-'
}
fn sep(b: u8) -> bool {
    b == b'/' || b == b'\\'
}
fn quote(b: u8) -> bool {
    b == b'"' || b == b'\''
}
fn alpha(b: u8) -> bool {
    b.is_ascii_alphabetic()
}
fn colon(b: u8) -> bool {
    b == b':'
}
fn slash(b: u8) -> bool {
    b == b'/'
}
fn tilde(b: u8) -> bool {
    b == b'~'
}
fn dot(b: u8) -> bool {
    b == b'.'
}
fn dig(b: u8) -> bool {
    b.is_ascii_digit()
}
fn space(b: u8) -> bool {
    b == b' '
}

/// One item of the pattern.
enum It {
    /// One byte of a class.
    C(fn(u8) -> bool),
    /// A greedy repeat, `min` to `max` times.
    Rep(&'static [It], usize, usize),
    /// The first alternative that lets the rest match.
    Alt(&'static [&'static [It]]),
    Seq(&'static [It]),
    /// `(?:^|(?<=[\s(\[{]))`.
    Boundary,
    /// `(?=[^\n]* )`: a space later on the line.
    SpaceAhead,
    /// `(?!\w)`.
    WordEnd,
}

use It::*;

const MAX: usize = usize::MAX;
/// The most folders of one path. The matcher recurses for each folder, so this bounds the
/// stack. JS has no limit: a deeper path links only its last folders.
const DIRS: usize = 128;
/// `(?:[A-Za-z]:[\\/]|~?\/|\.{1,2}[\\/])`.
const PREFIX: &[&[It]] = &[&[C(alpha), C(colon), C(sep)], &[Rep(&[C(tilde)], 0, 1), C(slash)], &[Rep(&[C(dot)], 1, 2), C(sep)]];
/// `(?: [\w+-]+)*`, at most 64 words: each word is one more level of recursion.
const WORDS: It = Rep(&[C(space), Rep(&[C(whp)], 1, MAX)], 0, 64);
const SPACES: It = Rep(&[C(space), Rep(&[C(wh)], 1, MAX)], 1, 64);
/// `PATH_SEG` and the separator after it.
const SEG_SEP: &[It] = &[Alt(&[&[Rep(&[C(wh)], 1, MAX), SPACES], DIR]), C(sep)];
/// `PATH_DIR`.
const DIR: &[It] = &[C(dir), Rep(&[C(dirs)], 0, MAX)];
/// `(?:\.[\w+-]+)*`: `app.test`.
const DOTS: It = Rep(&[C(dot), Rep(&[C(whp)], 1, MAX)], 0, 16);
/// `(?:@\dx)?`: `logo@2x.png`.
const SCALE: It = Rep(&[C(|b| b == b'@'), C(dig), C(|b| b == b'x')], 0, 1);
/// `PATH_FILE`. With no quotes, a file name has no space.
const FILE: &[It] = &[C(wh), Rep(&[C(whp)], 0, MAX), WORDS, DOTS, SCALE];
const PLAIN_FILE: &[It] = &[C(wh), Rep(&[C(whp)], 0, MAX), DOTS, SCALE];
/// `\.\w{1,8}(?!\w)(?::\d+){0,2}`.
const TAIL: &[It] = &[C(dot), Rep(&[C(wd)], 1, 8), WordEnd, Rep(&[C(colon), Rep(&[C(dig)], 1, MAX)], 0, 2)];
const QUOTED: &[It] = &[C(quote), Alt(PREFIX), Rep(SEG_SEP, 0, DIRS), Seq(FILE), Seq(TAIL), C(quote)];
const SPACED: &[It] = &[Boundary, Alt(PREFIX), SpaceAhead, Rep(SEG_SEP, 1, DIRS), Seq(PLAIN_FILE), Seq(TAIL)];
const CLASSIC: &[It] = &[
    Rep(&[Alt(PREFIX)], 0, 1),
    Rep(&[Seq(DIR), C(sep)], 0, DIRS),
    C(wdd),
    Rep(&[C(wdp)], 0, MAX),
    SCALE,
    C(dot),
    Rep(&[C(wd)], 1, 12),
    WordEnd,
    Rep(&[C(colon), Rep(&[C(dig)], 1, MAX)], 0, 2),
];
const PATH_IN_TEXT: &[It] = &[Alt(&[QUOTED, SPACED, CLASSIC])];

type K<'a> = &'a mut dyn FnMut(usize) -> Option<usize>;

/// Matches `items` at `i`, then calls `k` with the end. `None` when nothing matches.
fn m(items: &[It], s: &[u8], i: usize, k: K) -> Option<usize> {
    let Some((first, rest)) = items.split_first() else { return k(i) };
    match first {
        C(f) => {
            if i < s.len() && f(s[i]) { m(rest, s, i + 1, k) } else { None }
        }
        Seq(body) => m(body, s, i, &mut |j| m(rest, s, j, k)),
        Alt(alts) => alts.iter().find_map(|a| m(a, s, i, &mut |j| m(rest, s, j, k))),
        Rep(body, min, max) => rep(body, *min, *max, 0, rest, s, i, k),
        Boundary => {
            let ok = i == 0 || matches!(s[i - 1], b' ' | b'\t' | b'\x0b' | b'\x0c' | b'\r' | b'(' | b'[' | b'{');
            if ok { m(rest, s, i, k) } else { None }
        }
        SpaceAhead => {
            if s[i..].contains(&b' ') { m(rest, s, i, k) } else { None }
        }
        WordEnd => {
            if s.get(i).is_some_and(|b| wd(*b)) { None } else { m(rest, s, i, k) }
        }
    }
}

/// A greedy repeat. A repeat of one class counts its run first, so a long run does not recurse.
#[allow(clippy::too_many_arguments)]
fn rep(body: &[It], min: usize, max: usize, count: usize, rest: &[It], s: &[u8], i: usize, k: K) -> Option<usize> {
    if let [C(f)] = body {
        let run = s[i..].iter().take(max.saturating_sub(count)).take_while(|b| f(**b)).count();
        let need = min.saturating_sub(count);
        return (need..=run).rev().find_map(|n| m(rest, s, i + n, k));
    }
    if count < max
        && let Some(end) = m(body, s, i, &mut |j| if j == i { None } else { rep(body, min, max, count + 1, rest, s, j, k) })
    {
        return Some(end);
    }
    if count >= min { m(rest, s, i, k) } else { None }
}

/// The longest line that [`candidates`] scans.
const LINE_MAX: usize = 4096;

/// The candidate `PATH_IN_TEXT` matches of one line, in order (JS `exec` with `g`).
fn candidates(line: &[u8]) -> Vec<Range<usize>> {
    let mut out = Vec::new();
    // Each alternative needs a `.` before its extension. The matcher recurses once for each
    // path segment, so a line over `LINE_MAX` bytes gets no path links (React has no limit).
    if line.len() > LINE_MAX || !line.contains(&b'.') {
        return out;
    }
    let mut i = 0;
    while i < line.len() {
        match m(PATH_IN_TEXT, line, i, &mut Some) {
            Some(end) if end > i => {
                out.push(i..end);
                i = end;
            }
            _ => i += 1,
        }
    }
    out
}

/// `unwrapPathToken`: the token without its wrapping quotes, a `:line[:col]` after the
/// closing quote kept.
pub fn unwrap_path_token(t: &str) -> String {
    let b = t.as_bytes();
    if b.len() >= 2 && quote(b[0]) && b[b.len() - 1] == b[0] {
        return t[1..t.len() - 1].to_owned();
    }
    // `/^["'](.+)["']((?::\d+){0,2})$/`: the greedy `.+` takes the last closing quote that a
    // whole tail follows.
    if b.first().copied().is_some_and(quote) {
        for p in (2..b.len()).rev() {
            let after = &t[p + 1..];
            if quote(b[p]) && line_tail_len(after, 2) == after.len() {
                return format!("{}{after}", &t[1..p]);
            }
        }
    }
    t.to_owned()
}

/// The byte length of a `(?::\d+){1,max}` tail at the end of `t`.
fn line_tail_len(t: &str, max: usize) -> usize {
    let mut end = t.len();
    for _ in 0..max {
        let digits = t[..end].bytes().rev().take_while(u8::is_ascii_digit).count();
        if digits == 0 || !t[..end - digits].ends_with(':') {
            break;
        }
        end -= digits + 1;
    }
    t.len() - end
}

/// `pathCandidateValid`.
fn candidate_valid(raw: &str) -> bool {
    let unwrapped = unwrap_path_token(raw);
    let bare = &unwrapped[..unwrapped.len() - line_tail_len(&unwrapped, 2)];
    !bare.is_empty() && !looks_like_shell_command(bare) && looks_like_file_path(bare)
}

/// `inEmail`: is `r` a part of an address such as `john.doe+tag@example.com`?
fn in_email(line: &str, r: &Range<usize>) -> bool {
    // A slash stays outside, and so does each mark of a sentence.
    let end = |c: char| !(c.is_ascii_alphanumeric() || "_.%+@-".contains(c));
    let from = line[..r.start].rfind(end).map_or(0, |i| i + line[i..].chars().next().map_or(1, char::len_utf8));
    let to = line[r.end..].find(end).map_or(line.len(), |i| r.end + i);
    let word = &line[from..to];
    word.split_once('@').is_some_and(|(a, b)| !scaled_image(b.trim_end_matches(['.', '_', '-'])) && !a.is_empty() && !a.contains(['/', '\\']) && !b.is_empty() && !b.contains('@'))
}

/// The file paths of `text` (`kind: "file"` segments of `tokenizeClickableOutput`): the byte
/// range of each, and the path to open (quotes off, `:line[:col]` kept). `taken` are the URL
/// and spill ranges: a path that overlaps one is not a link.
pub fn files(text: &str, taken: &[Range<usize>]) -> Vec<(Range<usize>, String)> {
    let mut out: Vec<(Range<usize>, String)> = Vec::new();
    let mut at = 0;
    for line in text.split('\n') {
        for r in candidates(line.as_bytes()) {
            let (a, b) = (at + r.start, at + r.end);
            // Every matched byte is ASCII, so the range is on char boundaries.
            let mail = in_email(line, &r);
            let tok = &line[r];
            if mail || !candidate_valid(tok) || taken.iter().any(|t| a < t.end && b > t.start) {
                continue;
            }
            out.push((a..b, unwrap_path_token(tok)));
        }
        at += line.len() + 1;
    }
    out
}

// The predicates below copy `marionette_ui::links` (React `lib/agentLinks.ts`).

const SHELL_LAUNCHERS: &[&str] = &[
    "npm", "npx", "pnpm", "yarn", "pip", "pip3", "pytest", "python", "python3", "node", "git", "curl", "wget", "make",
    "cargo", "go", "docker", "kubectl", "rg", "find", "ls", "cd", "echo", "cmd", "powershell", "pwsh", "bash", "sh", "zsh",
    "brew", "poetry", "uv", "ruby", "perl", "php", "java", "mvn", "gradle", "cmake", "terraform", "ssh", "scp", "rsync",
    "sudo", "env", "cat", "head", "tail", "grep", "sed", "awk", "which", "where", "dir", "type",
];

/// `BARE_EXEC_EXT`.
fn strip_exec_ext(t: &str) -> Option<&str> {
    let lower = t.to_ascii_lowercase();
    [".cmd", ".exe", ".bat", ".ps1", ".sh"].iter().find(|e| lower.ends_with(*e)).map(|e| &t[..t.len() - e.len()])
}

fn has_filesystem_prefix(clean: &str) -> bool {
    let b = clean.as_bytes();
    let drive = b.len() >= 3 && b[0].is_ascii_alphabetic() && b[1] == b':' && sep(b[2]);
    let dots = b.iter().take(2).take_while(|&&c| c == b'.').count();
    let rel = dots >= 1 && b.get(dots).copied().is_some_and(sep);
    drive || clean.starts_with('/') || clean.starts_with("~/") || rel
}

/// Removes a `:line[-end][:col]` tail (`/(?::\d+(?:-\d+)?)(?::\d+)?$/`).
fn strip_line_tail(s: &str) -> &str {
    let digits = |t: &str| -> usize { t.bytes().rev().take_while(u8::is_ascii_digit).count() };
    let try_tail = |t: &str| -> Option<usize> {
        let n = digits(t);
        if n == 0 {
            return None;
        }
        let cut = t.len() - n;
        if t[..cut].ends_with('-') {
            let m = digits(&t[..cut - 1]);
            if m > 0 && t[..cut - 1 - m].ends_with(':') {
                return Some(cut - 1 - m - 1);
            }
        }
        t[..cut].ends_with(':').then_some(cut - 1)
    };
    let Some(first) = try_tail(s) else { return s };
    match try_tail(&s[..first]) {
        Some(second) if !s[first..].contains('-') => &s[..second],
        _ => &s[..first],
    }
}

fn has_filename_extension(clean: &str) -> bool {
    let without = strip_line_tail(clean);
    let base = without.rsplit(['\\', '/']).next().unwrap_or("");
    let Some(dot) = base.rfind('.') else { return false };
    let ext = &base[dot + 1..];
    ext == "7z" || (!ext.is_empty() && ext.len() <= 12 && ext.as_bytes()[0].is_ascii_alphabetic() && ext.bytes().all(wd))
}

/// `SCALED_IMAGE`: the end of a retina image name, `logo@2x.png`. `end` is the text after the `@`.
fn scaled_image(end: &str) -> bool {
    let end = end.to_ascii_lowercase();
    let end = end.trim_end_matches(|c: char| c.is_ascii_digit() || c == ':');
    end.strip_prefix(|c: char| c.is_ascii_digit()).and_then(|r| r.strip_prefix("x.")).is_some_and(|e| matches!(e, "png" | "jpg" | "jpeg" | "webp" | "gif" | "avif" | "heic"))
}

fn looks_like_package_spec(clean: &str) -> bool {
    // `node_modules/@types/node/index.d.ts` is a path, and `logo@2x.png` is an image.
    if clean.split_once('@').is_some_and(|(n, r)| !n.is_empty() && !n.contains(['/', '\\']) && scaled_image(r)) {
        return false;
    }
    clean.split(['\\', '/']).next().is_some_and(|s| s.contains('@')) && !has_filesystem_prefix(clean)
}

fn clean_href(text: &str) -> &str {
    let mut t = text;
    if t.len() >= 7 && t.is_char_boundary(7) && t[..7].eq_ignore_ascii_case("file://") {
        t = &t[7..];
    }
    let t = t.strip_prefix(['"', '\'']).unwrap_or(t);
    t.strip_suffix(['"', '\'']).unwrap_or(t)
}

fn has_shell_operator(t: &str) -> bool {
    t.contains("&&") || t.contains("||") || t.contains(['|', '<', '>', ';', '&'])
}

fn looks_like_spaced_file_path(text: &str) -> bool {
    let clean = clean_href(text);
    if clean.is_empty() || !clean.chars().any(char::is_whitespace) || has_shell_operator(clean) {
        return false;
    }
    clean.contains(['\\', '/']) && !looks_like_package_spec(clean) && has_filename_extension(clean)
}

/// `looksLikeShellCommand`.
fn looks_like_shell_command(text: &str) -> bool {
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

/// `looksLikeFilePath`.
fn looks_like_file_path(href: &str) -> bool {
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
    if looks_like_package_spec(clean) || (!clean.contains(['\\', '/']) && strip_exec_ext(clean).is_some()) {
        return false;
    }
    has_filesystem_prefix(clean) || has_filename_extension(clean)
}

#[cfg(test)]
mod tests {
    use super::files;

    fn found(line: &str) -> Vec<String> {
        files(line, &[]).into_iter().map(|(r, path)| format!("{}={path}", &line[r])).collect()
    }

    #[test]
    fn finds_paths_with_line_tails() {
        assert_eq!(found("FAILED tests/test_x.py:42 - assert"), ["tests/test_x.py:42=tests/test_x.py:42"]);
        assert_eq!(found("  File \"/Users/dev/work/app.py\", line 3"), ["\"/Users/dev/work/app.py\"=/Users/dev/work/app.py"]);
        assert_eq!(found("see ./src/main.rs:10:4 and C:\\dev\\a.ts"), ["./src/main.rs:10:4=./src/main.rs:10:4", "C:\\dev\\a.ts=C:\\dev\\a.ts"]);
        assert_eq!(found("x C:\\a.ts y"), ["C:\\a.ts=C:\\a.ts"]);
        // A `:line` after the closing quote is not part of the quoted match.
        assert_eq!(found("'/x/y.rs':12 q"), ["'/x/y.rs'=/x/y.rs"]);
        // Two kinds of quote: `unwrapPathToken` takes both off.
        assert_eq!(found("mixed \"/a/b c/d.py' end"), ["\"/a/b c/d.py'=/a/b c/d.py"]);
        assert_eq!(found("wrote README.md"), ["README.md=README.md"]);
    }

    #[test]
    fn a_spaced_path_needs_a_boundary_and_a_separator() {
        assert_eq!(found("open /Users/dev/My Work/app.ts now"), ["/Users/dev/My Work/app.ts=/Users/dev/My Work/app.ts"]);
        // `app.ts and more.txt` does not glue into one token.
        assert_eq!(found("app.ts and more.txt"), ["app.ts=app.ts", "more.txt=more.txt"]);
        assert_eq!(found("cd /tmp/work then run app.py"), ["app.py=app.py"]);
        assert_eq!(found("at /Users/dev/My Projects/app.test.ts:12 now"), ["/Users/dev/My Projects/app.test.ts:12=/Users/dev/My Projects/app.test.ts:12"]);
        assert_eq!(found("in ./node_modules/@types/node/index.d.ts"), ["./node_modules/@types/node/index.d.ts=./node_modules/@types/node/index.d.ts"]);
        assert_eq!(found("in node_modules/.pnpm/a@1.2.0/b.js"), ["node_modules/.pnpm/a@1.2.0/b.js=node_modules/.pnpm/a@1.2.0/b.js"]);
        assert_eq!(found("wrote logo@2x.png and assets/logo@3x.png"), ["logo@2x.png=logo@2x.png", "assets/logo@3x.png=assets/logo@3x.png"]);
        assert_eq!(found("+a.ts and src/foo+bar.ts:3"), ["a.ts=a.ts", "src/foo+bar.ts:3=src/foo+bar.ts:3"]);
        assert_eq!(found("I drew `logo@2x.png`."), ["logo@2x.png=logo@2x.png"]);
        assert_eq!(found("{logo@2x.png}"), ["logo@2x.png=logo@2x.png"]);
        assert_eq!(found("logo@2x.png\u{2014}done, src/application.properties"), ["logo@2x.png=logo@2x.png", "src/application.properties=src/application.properties"]);
        assert!(found("from bob@2x.com").is_empty());
        assert!(found("mail john.doe+tag@example.com").is_empty());
    }

    #[test]
    fn rejects_versions_packages_launchers_and_bare_words() {
        assert!(found("tar@6.2.1 installed").is_empty());
        assert!(found("@scope/pkg.js").is_empty());
        assert!(found("version 1.2.3 ok").is_empty());
        assert!(found("run.sh").is_empty());
        assert!(found("no dot here / at all").is_empty());
    }

    #[test]
    fn skips_a_path_inside_a_url_and_keeps_ranges_per_line() {
        let text = "get https://example.com/a.py\nedit lib/b.rs";
        let url = text.find("https").unwrap()..text.find('\n').unwrap();
        let got = files(text, &[url]);
        assert_eq!(got.len(), 1);
        assert_eq!(&text[got[0].0.clone()], "lib/b.rs");
        assert_eq!(got[0].1, "lib/b.rs");
    }

    #[test]
    fn a_very_long_line_of_segments_does_not_overflow() {
        let line = format!("{}x.py", "a/".repeat(20_000));
        assert!(files(&line, &[]).is_empty());
        // Under the line limit: one link, found with a bounded stack.
        let deep = format!("{}x.py", "a/".repeat(1_500));
        assert_eq!(files(&deep, &[]).len(), 1);
        let words = format!("/{}/x.py q", "w ".repeat(1_500).trim_end());
        let _ = files(&words, &[]);
        let path = format!("{}x.py", "a/".repeat(20));
        assert_eq!(files(&path, &[]), [(0..path.len(), path.clone())]);
    }

    #[test]
    fn a_long_run_with_no_path_ends_fast() {
        let line = format!("{}.", "a-".repeat(1500));
        let t = std::time::Instant::now();
        let _ = files(&line, &[]);
        assert!(t.elapsed().as_secs_f32() < 2.0);
    }
}
