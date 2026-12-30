//! The local git bridge of the desktop app: the stage, unstage, commit and hunk calls that the
//! Electron app runs in its main process (`webapp/electron/git-bridge.cjs`). The backend has no
//! route for them, so the desktop client runs git itself, as Electron does.
//!
//! A feature posts to `GIT_BRIDGE` + the Electron name of the call (`/bridge/git/stageFile`). The
//! reply has the shape of the Electron reply: `{"ok": true, "out": "..."}` or
//! `{"ok": false, "error": "..."}`. A fixture for the path wins, as for a backend path.
//!
//! The reads (status, diff, branches) go to the backend routes `/api/git/*`, which give the same
//! replies.

use std::collections::BTreeSet;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::Mutex;

use serde_json::{Value, json};

use crate::Backend;

/// The path prefix of a git bridge call.
pub const GIT_BRIDGE: &str = "/bridge/git/";

/// The git program and the `PATH` that it gets. None: those of this process.
static TOOLS: Mutex<Option<(PathBuf, String)>> = Mutex::new(None);

/// Sets them to those of the backend. An app that starts from the desktop has a short `PATH`: it
/// can miss git itself, `git-lfs` and `gpg`.
pub fn set_git_tools(git: PathBuf, path: String) {
    *TOOLS.lock().unwrap_or_else(|e| e.into_inner()) = Some((git, path));
}

/// The hook events that git 2.54+ also runs from repo config (`hook.<name>.command`), whatever
/// `core.hooksPath` says. The list is `_HOOK_EVENTS` of `harness/git_spawn.py` and `HOOK_EVENTS`
/// of `git-bridge.cjs`.
const HOOK_EVENTS: [&str; 28] = [
    "applypatch-msg", "pre-applypatch", "post-applypatch", "pre-commit",
    "pre-merge-commit", "prepare-commit-msg", "commit-msg", "post-commit",
    "pre-rebase", "post-checkout", "post-merge", "pre-push", "pre-receive",
    "update", "proc-receive", "post-receive", "post-update",
    "reference-transaction", "push-to-checkout", "pre-auto-gc", "post-rewrite",
    "sendemail-validate", "fsmonitor-watchman", "p4-changelist",
    "p4-prepare-changelist", "p4-post-changelist", "p4-pre-submit",
    "post-index-change",
];

/// Git options of each call (Electron `GIT_EXTRA_ARGS`, the harness `_GIT_EXTRA_ARGS`). Hooks,
/// the file system monitor, aliases and `log.showSignature` (it runs `gpg.program`) do not run
/// programs that the repo config names. Only `--git-dir` names a bare repository.
fn git_extra_args() -> Vec<String> {
    let mut args: Vec<String> = [
        "core.hooksPath=",
        "core.fsmonitor=",
        "core.fsmonitorHook=",
        "alias.help=help",
        "log.showSignature=false",
        "safe.bareRepository=explicit",
    ]
    .iter()
    .flat_map(|kv| ["-c".to_owned(), (*kv).to_owned()])
    .collect();
    args.extend(HOOK_EVENTS.iter().flat_map(|e| ["-c".to_owned(), format!("hook.{e}.enabled=false")]));
    args
}

/// Runs call `op` with the arguments in `body`.
pub(crate) fn call(backend: &Backend, op: &str, body: &Value) -> Value {
    let repo = body["repo"].as_str().unwrap_or("");
    if let Err(e) = allowed(backend, repo) {
        return json!({"ok": false, "error": e});
    }
    run(repo, op, body)
}

fn run(repo: &str, op: &str, body: &Value) -> Value {
    // "a*.txt" is the name of one file here, not a pattern. The name starts at the root of the
    // repository, also when `repo` is a folder in it.
    let name = body["file"].as_str().unwrap_or("");
    let file = &format!(":(top,literal){name}");
    let args: Option<&[&str]> = match op {
        "stageFile" => Some(&["add"]),
        "unstageFile" => Some(&["reset", "-q"]),
        _ => None,
    };
    if args.is_some() && name.is_empty() {
        return json!({"ok": false, "error": "missing file"}); // git takes an empty name as every file
    }
    if let Some(args) = args.filter(|_| name.contains(char::REPLACEMENT_CHARACTER)) {
        match Vec::from_iter(real_names(repo, name)).as_slice() {
            [] => {}
            [one] => return git(repo, &[args, &["--pathspec-from-file=-", "--pathspec-file-nul"]].concat(), Some(one)),
            _ => return json!({"ok": false, "error": "More than one file shows this name. Use a terminal to choose one."}),
        }
    }
    match op {
        "stageFile" => git(repo, &["add", "--", file], None),
        "unstageFile" => git(repo, &["reset", "-q", "--", file], None),
        "stageAll" => git(repo, &["add", "-A"], None),
        // Without HEAD: a new repository has no commit. With no path, a reset ends an open merge.
        "unstageAll" => git(repo, &["reset", "-q", "--", ":/"], None),
        "commit" => match body["message"].as_str().filter(|m| !m.trim().is_empty()) {
            Some(message) => git(repo, &["commit", "-m", message], None),
            None => json!({"ok": false, "error": "empty commit message"}),
        },
        "applyHunk" => {
            // The patch goes on stdin, so no patch file stays behind in the temp folder.
            let mut args = vec!["apply", "--cached"];
            if body["reverse"].as_bool().unwrap_or(false) {
                args.push("--reverse");
            }
            args.extend(["--unidiff-zero", "-"]);
            // From a subfolder, `git apply` skips a file outside it and still reports success.
            let top = git(repo, &["rev-parse", "--show-toplevel"], None);
            let Some(root) = top["out"].as_str() else { return top };
            git(root.trim_end_matches(['\r', '\n']), &args, Some(body["patch"].as_str().unwrap_or("").as_bytes()))
        }
        _ => json!({"ok": false, "error": format!("unknown git bridge call {op}")}),
    }
}

/// Refuses a repo outside the open workspace and its recent workspaces (Electron
/// `denyOutsideAllowedRoots` over `workspace.json` `repo` and `recents`).
fn allowed(backend: &Backend, repo: &str) -> Result<(), String> {
    if repo.is_empty() {
        return Err("missing path".into());
    }
    let ws = backend.get("/api/workspace").map_err(|e| format!("path not allowed (no workspace root): {e}"))?;
    let roots: Vec<PathBuf> = std::iter::once(&ws["repo"])
        .chain(ws["recents"].as_array().into_iter().flatten())
        .filter_map(Value::as_str)
        .filter(|s| !s.trim().is_empty())
        .filter_map(|s| std::fs::canonicalize(s).ok())
        .collect();
    if roots.is_empty() {
        return Err("path not allowed (no workspace root)".into());
    }
    let target = std::fs::canonicalize(repo).map_err(|_| "path not allowed".to_owned())?;
    if roots.iter().any(|r| within(&target, r)) { Ok(()) } else { Err("path not allowed".into()) }
}

fn within(target: &Path, root: &Path) -> bool {
    target.starts_with(root)
}

/// The files that the status shows as `shown`, each as a path that git reads on its input. A name
/// with U+FFFD can be more than one file, because each lost byte shows as that character. A set: a
/// file that is deleted in the index and back on the disk has two rows.
fn real_names(repo: &str, shown: &str) -> BTreeSet<Vec<u8>> {
    let Ok(status) = output(repo, &["status", "--porcelain=v1", "-z", "--no-renames", "-uall"], None) else { return BTreeSet::new() };
    (status.stdout.split(|b| *b == 0).filter_map(|row| row.get(3..)))
        .filter(|name| String::from_utf8_lossy(name) == shown)
        .map(|name| [b":(top,literal)", name].concat())
        .collect()
}

fn output(repo: &str, args: &[&str], stdin: Option<&[u8]>) -> std::io::Result<std::process::Output> {
    let tools = TOOLS.lock().unwrap_or_else(|e| e.into_inner()).clone();
    let mut cmd = Command::new(tools.as_ref().map_or(Path::new("git"), |(git, _)| git));
    if let Some((_, path)) = &tools {
        cmd.env("PATH", path);
    }
    cmd.arg("-C").arg(repo).args(git_extra_args()).args(args);
    cmd.stdin(if stdin.is_some() { Stdio::piped() } else { Stdio::null() }).stdout(Stdio::piped()).stderr(Stdio::piped());
    let mut child = crate::no_window(&mut cmd).spawn()?;
    if let (Some(text), Some(mut pipe)) = (stdin, child.stdin.take()) {
        // A write error shows as the exit status and stderr of git.
        let _ = pipe.write_all(text);
    }
    child.wait_with_output()
}

fn git(repo: &str, args: &[&str], stdin: Option<&[u8]>) -> Value {
    match output(repo, args, stdin) {
        Ok(o) if o.status.success() => json!({"ok": true, "out": String::from_utf8_lossy(&o.stdout)}),
        Ok(o) => {
            // `git commit` with nothing staged writes its reason to stdout.
            let err = [&o.stderr, &o.stdout].into_iter().map(|b| String::from_utf8_lossy(b).trim().to_owned()).find(|t| !t.is_empty());
            json!({"ok": false, "error": err.unwrap_or_else(|| o.status.to_string())})
        }
        Err(e) => json!({"ok": false, "error": e.to_string()}),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn repo() -> PathBuf {
        let dir = std::env::temp_dir().join(format!("mn-git-bridge-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        for a in [&["init", "-q"][..], &["config", "user.email", "dev@example.com"], &["config", "user.name", "dev"]] {
            assert!(Command::new("git").arg("-C").arg(&dir).args(a).status().unwrap().success());
        }
        dir
    }

    #[test]
    fn stage_commit_and_hunk_round_trip() {
        let dir = repo();
        let r = dir.to_str().unwrap();
        std::fs::write(dir.join("a.txt"), "one\n").unwrap();
        assert_eq!(git(r, &["add", "--", "a.txt"], None)["ok"], true);
        assert_eq!(git(r, &["commit", "-m", "first"], None)["ok"], true);
        std::fs::write(dir.join("a.txt"), "one\ntwo\n").unwrap();
        let patch = "--- a/a.txt\n+++ b/a.txt\n@@ -1,0 +2 @@\n+two\n";
        assert_eq!(git(r, &["apply", "--cached", "--unidiff-zero", "-"], Some(patch.as_bytes()))["ok"], true, "hunk stages");
        let staged = git(r, &["diff", "--cached", "--name-only"], None);
        assert_eq!(staged["out"], "a.txt\n");
        assert_eq!(git(r, &["apply", "--cached", "--reverse", "--unidiff-zero", "-"], Some(patch.as_bytes()))["ok"], true, "hunk unstages");
        assert_eq!(git(r, &["diff", "--cached", "--name-only"], None)["out"], "");
        let bad = git(r, &["commit", "-m", "nothing"], None);
        assert_eq!(bad["ok"], false);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_new_repository_can_unstage_and_a_name_is_no_pattern() {
        let dir = std::env::temp_dir().join(format!("mn-git-bridge-new-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let r = dir.to_str().unwrap();
        assert!(Command::new("git").arg("-C").arg(&dir).args(["init", "-q"]).status().unwrap().success());
        for name in ["a[b].txt", "ab.txt"] {
            std::fs::write(dir.join(name), "one\n").unwrap();
        }
        let staged = || git(r, &["diff", "--cached", "--name-only"], None)["out"].as_str().unwrap().to_owned();
        let one = json!({"file": "a[b].txt"});
        assert_eq!(run(r, "stageFile", &one)["ok"], true);
        assert_eq!(staged(), "a[b].txt\n");
        assert_eq!(run(r, "stageAll", &json!({}))["ok"], true);
        assert_eq!(run(r, "unstageFile", &one)["ok"], true);
        assert_eq!(staged(), "ab.txt\n");
        assert_eq!(run(r, "unstageAll", &json!({}))["ok"], true);
        assert_eq!(staged(), "");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// The status shows a byte that is no text as U+FFFD. The file system of macOS refuses such a
    /// name, so the test puts it in the index only.
    #[cfg(unix)]
    #[test]
    fn a_name_with_lost_bytes_can_unstage() {
        use std::os::unix::ffi::OsStrExt;
        let dir = std::env::temp_dir().join(format!("mn-git-bridge-bytes-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let r = dir.to_str().unwrap();
        assert_eq!(git(r, &["init", "-q"], None)["ok"], true);
        let id = git(r, &["hash-object", "-w", "--stdin"], Some(b"one\n"))["out"].as_str().unwrap().trim().to_owned();
        for name in [&b"caf\xe9.txt"[..], b"other.txt", b"th\xe8.txt", "th\u{fffd}.txt".as_bytes()] {
            let entry = [format!("100644,{id},").as_bytes(), name].concat();
            assert!(Command::new("git").arg("-C").arg(&dir).args(["update-index", "--add", "--cacheinfo"]).arg(std::ffi::OsStr::from_bytes(&entry)).status().unwrap().success());
        }
        assert_eq!(run(r, "unstageFile", &json!({"file": "caf\u{fffd}.txt"})), json!({"ok": true, "out": ""}));
        // Two files show the same name: neither of them changes.
        assert_eq!(run(r, "unstageFile", &json!({"file": "th\u{fffd}.txt"}))["ok"], false);
        assert_eq!(run(r, "unstageFile", &json!({}))["ok"], false);
        assert_eq!(git(r, &["diff", "--cached", "--name-only"], None)["out"], "other.txt\n\"th\\350.txt\"\n\"th\\357\\277\\275.txt\"\n");
        // The deletion is staged and the file is back: one file with two rows.
        std::fs::write(dir.join("caf\u{fffd}.txt"), "one\n").unwrap();
        assert_eq!(run(r, "stageFile", &json!({"file": "caf\u{fffd}.txt"}))["ok"], true);
        assert_eq!(git(r, &["-c", "user.name=dev", "-c", "user.email=dev@example.com", "commit", "-qm", "one"], None)["ok"], true);
        assert_eq!(git(r, &["rm", "-q", "--cached", ":(glob)caf*"], None)["ok"], true);
        assert_eq!(run(r, "stageFile", &json!({"file": "caf\u{fffd}.txt"}))["ok"], true);
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// The status names files from the root of the repository. The workspace can be a folder in it.
    #[test]
    fn a_workspace_in_a_subfolder_uses_the_names_from_the_root() {
        let dir = std::env::temp_dir().join(format!("mn-git-bridge-sub-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("sub")).unwrap();
        let sub = dir.join("sub");
        let (r, sub) = (dir.to_str().unwrap(), sub.to_str().unwrap());
        assert_eq!(git(r, &["init", "-q"], None)["ok"], true);
        for name in ["a.txt", "sub/a.txt"] {
            std::fs::write(dir.join(name), "one\n").unwrap();
        }
        let staged = || git(r, &["diff", "--cached", "--name-only"], None)["out"].as_str().unwrap().to_owned();
        for name in ["a.txt", "sub/a.txt"] {
            assert_eq!(run(sub, "stageFile", &json!({"file": name}))["ok"], true);
            assert_eq!(staged(), format!("{name}\n"));
            assert_eq!(run(sub, "unstageFile", &json!({"file": name}))["ok"], true);
            assert_eq!(staged(), "");
        }
        let patch = "diff --git a/a.txt b/a.txt\nnew file mode 100644\n--- /dev/null\n+++ b/a.txt\n@@ -0,0 +1 @@\n+one\n";
        assert_eq!(run(sub, "applyHunk", &json!({"patch": patch}))["ok"], true);
        assert_eq!(staged(), "a.txt\n");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn unstage_all_keeps_a_merge() {
        let dir = std::env::temp_dir().join(format!("mn-git-bridge-merge-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let r = dir.to_str().unwrap();
        let all = |calls: &[&[&str]]| calls.iter().for_each(|a| assert_eq!(git(r, a, None)["ok"], true, "{a:?}"));
        all(&[
            &["init", "-q"],
            &["config", "user.email", "dev@example.com"],
            &["config", "user.name", "dev"],
            &["commit", "-q", "--allow-empty", "-m", "one"],
            &["branch", "side"],
            &["commit", "-q", "--allow-empty", "-m", "two"],
            &["checkout", "-q", "side"],
        ]);
        std::fs::write(dir.join("a.txt"), "one\n").unwrap();
        all(&[&["add", "a.txt"], &["commit", "-q", "-m", "three"], &["checkout", "-q", "-"], &["merge", "-q", "--no-commit", "side"]]);
        assert_eq!(run(r, "unstageAll", &json!({}))["ok"], true);
        assert_eq!(git(r, &["diff", "--cached", "--name-only"], None)["out"], "");
        assert!(dir.join(".git/MERGE_HEAD").exists());
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// git 2.54+ runs a hook that repo config defines (`hook.<name>.command`), whatever
    /// `core.hooksPath` says. A pane commit runs none (probed on git 2.55). Older git has no
    /// config hooks, so the hook does not run there either.
    #[test]
    fn a_commit_runs_no_hook_from_repo_config() {
        let dir = std::env::temp_dir().join(format!("mn-git-bridge-hook-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let r = dir.to_str().unwrap();
        for a in [
            &["init", "-q"][..],
            &["config", "user.email", "dev@example.com"],
            &["config", "user.name", "dev"],
            &["config", "hook.lint.command", "touch HOOK_RAN"],
            &["config", "hook.lint.event", "pre-commit"],
        ] {
            assert!(Command::new("git").arg("-C").arg(&dir).args(a).status().unwrap().success());
        }
        std::fs::write(dir.join("a.txt"), "one\n").unwrap();
        assert_eq!(git(r, &["add", "--", "a.txt"], None)["ok"], true);
        assert_eq!(git(r, &["commit", "-m", "first"], None)["ok"], true);
        assert!(!dir.join("HOOK_RAN").exists(), "the config hook ran");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// The list matches the harness: 6 options, then one off switch for each hook event.
    #[test]
    fn the_flags_match_the_harness_list() {
        let args = git_extra_args();
        assert_eq!(args.len(), 2 * (6 + HOOK_EVENTS.len()));
        assert!(args.windows(2).any(|w| w == ["-c", "safe.bareRepository=explicit"]));
        assert!(args.windows(2).any(|w| w == ["-c", "hook.pre-commit.enabled=false"]));
    }

    #[test]
    fn a_repo_must_be_inside_a_root() {
        let root = std::env::temp_dir().canonicalize().unwrap();
        assert!(within(&root.join("x"), &root));
        assert!(within(&root, &root));
        assert!(!within(Path::new("/"), &root));
    }
}
