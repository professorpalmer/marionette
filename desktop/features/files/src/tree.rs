//! The file tree of `FileTree.tsx` `buildTree`: one node for each path part, folders first,
//! then names in `localeCompare` order.

use std::cmp::Ordering;

#[derive(Clone, Debug, PartialEq)]
pub struct Node {
    pub name: String,
    /// The workspace-relative path, with `/` between parts.
    pub path: String,
    pub is_dir: bool,
    pub children: Vec<Node>,
}

/// `buildTree(paths)`, and `folders` for the ones that hold no file. A backslash also splits a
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
    nodes.sort_by(|a, b| match (a.is_dir, b.is_dir) {
        (true, false) => Ordering::Less,
        (false, true) => Ordering::Greater,
        _ => locale_compare(&a.name, &b.name),
    });
    for n in nodes {
        sort(&mut n.children);
    }
}

/// The punctuation order of the ICU root collation, which `localeCompare` uses. Punctuation
/// sorts before digits, and digits before letters.
const PUNCT: &str = "_-,;:!?.'\"()[]{}@*/\\&#%`^+<=>|~$";

/// The primary weight of one character: its class, then its rank in the class.
fn primary(c: char) -> (u8, u32) {
    if let Some(i) = PUNCT.find(c) {
        (0, i as u32)
    } else if c.is_whitespace() {
        (0, 0)
    } else if c.is_ascii_digit() {
        (1, c as u32)
    } else if c.is_alphabetic() {
        (2, c.to_lowercase().next().unwrap_or(c) as u32)
    } else {
        (0, 64 + c as u32)
    }
}

/// `a.localeCompare(b)` with no options: letters compare without case first, then a lower
/// case letter comes before the same letter in upper case.
pub fn locale_compare(a: &str, b: &str) -> Ordering {
    let pa = a.chars().map(primary);
    let pb = b.chars().map(primary);
    match pa.cmp(pb) {
        Ordering::Equal => {}
        o => return o,
    }
    for (x, y) in a.chars().zip(b.chars()) {
        if x != y {
            return match (x.is_lowercase(), y.is_lowercase()) {
                (true, false) => Ordering::Less,
                (false, true) => Ordering::Greater,
                _ => x.cmp(&y),
            };
        }
    }
    Ordering::Equal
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
    fn paths() {
        assert_eq!(parent_dir("a/b/c.rs"), "a/b");
        assert_eq!(parent_dir("c.rs"), "");
        assert_eq!(join_rel("", "x"), "x");
        assert_eq!(absolute("/Users/dev/work", "a/b.rs"), "/Users/dev/work/a/b.rs");
    }
}
