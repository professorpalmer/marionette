//! The file tree of `FileTree.tsx` `buildTree`: one node for each path part, folders first,
//! then names in `localeCompare` order.

use icu_collator::CollatorBorrowed;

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
    // `localeCompare` with no options.
    let order = icu_collator::Collator::try_new(Default::default(), Default::default()).ok();
    sort(&mut root, order.as_ref());
    root
}

fn sort(nodes: &mut [Node], order: Option<&CollatorBorrowed>) {
    nodes.sort_by(|a, b| b.is_dir.cmp(&a.is_dir).then_with(|| order.map_or_else(|| a.name.cmp(&b.name), |o| o.compare(&a.name, &b.name))));
    for n in nodes {
        sort(&mut n.children, order);
    }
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
    fn spaces_punctuation_and_other_scripts() {
        let names = ["my b.md", "my_a.md", "1", "\u{663}", "4", "ςa", "σb", "ſa", "z"];
        let mut mixed = names;
        mixed.reverse();
        let t = build(&mixed, &[]);
        assert_eq!(t.iter().map(|n| n.name.as_str()).collect::<Vec<_>>(), ["1", "\u{663}", "4", "my b.md", "my_a.md", "ſa", "z", "ςa", "σb"]);
    }

    #[test]
    fn paths() {
        assert_eq!(parent_dir("a/b/c.rs"), "a/b");
        assert_eq!(parent_dir("c.rs"), "");
        assert_eq!(join_rel("", "x"), "x");
        assert_eq!(absolute("/Users/dev/work", "a/b.rs"), "/Users/dev/work/a/b.rs");
    }
}
