//! What each system shares: the facts of the running app, the names of stage folders, and the
//! clean-up of old ones.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

/// The id of the packaged app (`tools/package`).
pub const BUNDLE_ID: &str = "gg.puppetmaster.marionette-rune";

static SEQ: AtomicU64 = AtomicU64::new(1);

/// A unique number in this process, for the names of stage and swap folders.
pub(crate) fn next_seq() -> u64 {
    SEQ.fetch_add(1, Ordering::Relaxed)
}

/// The facts of an app.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct BundleInfo {
    /// The `.app` folder (macOS), the AppImage file (Linux), or the install folder (Windows).
    pub path: PathBuf,
    pub id: String,
    pub version: String,
    /// The signing team (macOS). `None`: ad-hoc signed or not signed.
    pub team: Option<String>,
}

/// True when process `pid` runs (or when that is not known).
#[cfg(unix)]
fn pid_alive(pid: u32) -> bool {
    use std::process::{Command, Stdio};
    if pid == std::process::id() {
        return true;
    }
    match Command::new("/bin/kill").args(["-0", &pid.to_string()]).stderr(Stdio::piped()).output() {
        Ok(out) if out.status.success() => true,
        Ok(out) => String::from_utf8_lossy(&out.stderr).contains("Operation not permitted"),
        Err(_) => true,
    }
}

/// Windows: only this process counts. The app runs one time, and a stage that an installer still
/// uses cannot be removed (its file is open), so a later start removes it.
#[cfg(windows)]
fn pid_alive(pid: u32) -> bool {
    pid == std::process::id()
}

/// Removes the `stage-<pid>-<n>` folders of processes that do not run.
pub fn sweep_old_stages(root: &Path) {
    let Ok(entries) = std::fs::read_dir(root) else { return };
    for entry in entries.flatten() {
        let name = entry.file_name();
        let Some(rest) = name.to_str().and_then(|n| n.strip_prefix("stage-")) else { continue };
        let live = rest.split_once('-').and_then(|(pid, _)| pid.parse::<u32>().ok()).is_some_and(pid_alive);
        let real_dir = std::fs::symlink_metadata(entry.path()).is_ok_and(|m| m.is_dir());
        if !live && real_dir {
            std::fs::remove_dir_all(entry.path()).ok();
        }
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    #[test]
    fn old_stages_of_dead_processes_go() {
        let root = crate::testkit::temp("sweep");
        let mine = root.join(format!("stage-{}-1", std::process::id()));
        // No process has this pid (the macOS pid limit is far lower).
        let dead = root.join("stage-999999999-1");
        std::fs::create_dir_all(&mine).unwrap();
        std::fs::create_dir_all(&dead).unwrap();
        sweep_old_stages(&root);
        assert!(mine.exists());
        assert!(!dead.exists());
        std::fs::remove_dir_all(&root).ok();
    }
}
