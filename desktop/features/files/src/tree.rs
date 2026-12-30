//! The file tree of `FileTree.tsx` `buildTree`: one node for each path part, folders first,
//! then names in `localeCompare` order.

use icu_normalizer::DecomposingNormalizerBorrowed;

#[derive(Clone, Debug, PartialEq)]
pub struct Node {
    pub name: String,
    /// The workspace-relative path, with `/` between parts.
    pub path: String,
    pub is_dir: bool,
    pub children: Vec<Node>,
}

/// `buildTree(paths)`, and `folders` for the ones that are empty. A backslash also splits a
/// path (Windows backends). A part that is a file in one path and a folder in a later path stays
/// as it came first, as in React.
pub fn build(files: &[&str], folders: &[&str]) -> Vec<Node> {
    let mut root: Vec<Node> = Vec::new();
    for (path, folder) in files.iter().map(|p| (p, false)).chain(folders.iter().map(|p| (p, true))) {
        let parts: Vec<&str> = path.split(['/', '\\']).collect();
        let mut level = &mut root;
        let mut current = String::new();
        for (i, part) in parts.iter().enumerate() {
            if !current.is_empty() {
                current.push('/');
            }
            current.push_str(part);
            let last = i + 1 == parts.len();
            let at = match level.iter().position(|n| n.path == current) {
                Some(at) => at,
                None => {
                    level.push(Node { name: (*part).to_owned(), path: current.clone(), is_dir: folder || !last, children: Vec::new() });
                    level.len() - 1
                }
            };
            if !level[at].is_dir {
                break;
            }
            level = &mut level[at].children;
        }
    }
    sort(&mut root);
    root
}

fn sort(nodes: &mut [Node]) {
    nodes.sort_by_cached_key(|n| (!n.is_dir, locale_key(&n.name)));
    for n in nodes {
        sort(&mut n.children);
    }
}

/// The punctuation order of the ICU root collation, which `localeCompare` uses. White
/// space sorts before punctuation, then come the digits, then the letters.
const PUNCT: &str = "_-,;:!?.'\"()[]{}@*/\\&#%`^+<=>|~$";

/// The value of a decimal digit of any script. Each script has its ten digits in a row.
fn digit(c: char) -> Option<u32> {
    use icu_properties::{CodePointMapData, props::GeneralCategory};
    let kinds = CodePointMapData::<GeneralCategory>::new();
    let before = (0..=c as u32).rev().take_while(|&n| kinds.get32(n) == GeneralCategory::DecimalNumber).count() as u32;
    before.checked_sub(1).map(|n| n % 10)
}

/// The primary weight of one character: its class, then its rank in the class.
fn primary(c: char) -> (u8, u32) {
    if c.is_whitespace() {
        (0, 0)
    } else if let Some(i) = PUNCT.find(c) {
        (0, 1 + i as u32)
    } else if let Some(n) = digit(c) {
        (1, n)
    } else if c.is_alphabetic() {
        (2, c.to_lowercase().next().unwrap_or(c) as u32)
    } else {
        (0, 64 + c as u32)
    }
}

/// The weights of a name in the order of `localeCompare` with no options: letters compare without
/// accent and case first, then a letter with no accent comes first, then a lower case letter.
type LocaleKey = (Vec<(u8, u32)>, Vec<u32>, Vec<(bool, char)>);

fn locale_key(name: &str) -> LocaleKey {
    let mut wide = String::with_capacity(name.len());
    for c in name.chars() {
        // These letters have no decomposition, but ICU sorts them with their base letters.
        match c {
            'ø' => wide.push_str("o\u{338}"),
            'Ø' => wide.push_str("O\u{338}"),
            'ł' => wide.push_str("l\u{338}"),
            'Ł' => wide.push_str("L\u{338}"),
            'đ' => wide.push_str("d\u{338}"),
            'Đ' => wide.push_str("D\u{338}"),
            'æ' => wide.push_str("a\u{338}e"),
            'Æ' => wide.push_str("A\u{338}E"),
            'œ' => wide.push_str("o\u{338}e"),
            'Œ' => wide.push_str("O\u{338}E"),
            'ß' => wide.push_str("s\u{338}s"),
            _ => wide.push(c),
        }
    }
    let nfd = DecomposingNormalizerBorrowed::new_nfd().normalize(&wide);
    // The Cyrillic short i is a letter of its own.
    let nfd = nfd.replace("и\u{306}", "й").replace("И\u{306}", "Й");
    let mark = |c: &char| ('\u{300}'..='\u{36F}').contains(c);
    (
        nfd.chars().filter(|c| !mark(c)).map(primary).collect(),
        nfd.chars().map(|c| if mark(&c) { c as u32 } else { 0 }).collect(),
        nfd.chars().map(|c| (!c.is_lowercase(), c)).collect(),
    )
}

/// `parentDir`: the path without its last part.
pub fn parent_dir(path: &str) -> String {
    let norm = path.replace('\\', "/");
    let mut parts: Vec<&str> = norm.split('/').filter(|p| !p.is_empty()).collect();
    parts.pop();
    parts.join("/")
}

/// `joinRel`: the parts that are not empty, joined with `/`.
pub fn join_rel(dir: &str, name: &str) -> String {
    [dir, name].iter().filter(|p| !p.is_empty()).copied().collect::<Vec<_>>().join("/")
}

/// `toAbsoluteWorkspacePath(repoRoot, relOrAbs)` of `lib/transport.ts`.
pub fn absolute(root: &str, rel: &str) -> String {
    let raw = rel.trim();
    if raw.is_empty() {
        return root.to_owned();
    }
    if looks_absolute(raw) {
        return raw.to_owned();
    }
    let sep = if root.contains('\\') { '\\' } else { '/' };
    let root = root.trim_end_matches(['/', '\\']);
    let rel: String = raw.trim_start_matches(['/', '\\']).chars().map(|c| if c == '/' || c == '\\' { sep } else { c }).collect();
    let mut rel_one = String::with_capacity(rel.len());
    for c in rel.chars() {
        if c == sep && rel_one.ends_with(sep) {
            continue;
        }
        rel_one.push(c);
    }
    format!("{root}{sep}{rel_one}")
}

fn looks_absolute(p: &str) -> bool {
    let b = p.as_bytes();
    if b.len() >= 3 && b[0].is_ascii_alphabetic() && b[1] == b':' && (b[2] == b'/' || b[2] == b'\\') {
        return true;
    }
    p.starts_with("\\\\") || p.starts_with("//") || p.starts_with('/')
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn folders_first_then_locale_order() {
        let t = build(&["b.md", "AGENTS.md", ".gitignore", "a/x.rs", "Cargo.toml", "architecture.md", "CLAUDE.md", "clippy.toml"], &["a", "empty"]);
        let names: Vec<&str> = t.iter().map(|n| n.name.as_str()).collect();
        assert_eq!(names, ["a", "empty", ".gitignore", "AGENTS.md", "architecture.md", "b.md", "Cargo.toml", "CLAUDE.md", "clippy.toml"]);
        assert_eq!(t[0].children[0].path, "a/x.rs");
    }

    #[test]
    fn an_accented_letter_sorts_with_its_base_letter() {
        let t = build(&["zebra", "école", "Eb", "ed", "é.md", "e\u{301}a", "E.md", "f.md", "e.md", "øl", "p", "йб", "ия"], &[]);
        let names: Vec<&str> = t.iter().map(|n| n.name.as_str()).collect();
        assert_eq!(names, ["e.md", "E.md", "é.md", "e\u{301}a", "Eb", "école", "ed", "f.md", "øl", "p", "zebra", "ия", "йб"]);
    }

    #[test]
    fn a_space_sorts_before_punctuation() {
        assert!(locale_key("my b.md") < locale_key("my_a.md"));
        // Digits of each script sort by their value.
        assert!(locale_key("1") < locale_key("\u{663}") && locale_key("\u{663}") < locale_key("4"));
    }

    #[test]
    fn paths() {
        assert_eq!(parent_dir("a/b/c.rs"), "a/b");
        assert_eq!(parent_dir("c.rs"), "");
        assert_eq!(join_rel("", "x"), "x");
        assert_eq!(absolute("/Users/dev/work", "a/b.rs"), "/Users/dev/work/a/b.rs");
    }
}
