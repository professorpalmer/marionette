//! The Linux steps of the updater. The app is one AppImage file: an update is a new file in the
//! place of the old one. The running app keeps the old file open, so it goes on until it quits.

use std::os::unix::fs::PermissionsExt as _;
use std::os::unix::process::CommandExt as _;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

pub use crate::info::{BUNDLE_ID, BundleInfo};
use crate::info::next_seq;
use crate::policy::Trust;

/// `$XDG_CACHE_HOME/gg.puppetmaster.marionette-rune/updates`, else under `~/.cache`.
pub fn updates_dir() -> Option<PathBuf> {
    let set = |k: &str| std::env::var_os(k).map(PathBuf::from).filter(|p| p.is_absolute());
    let cache = set("XDG_CACHE_HOME").or_else(|| set("HOME").map(|h| h.join(".cache")))?;
    Some(cache.join(BUNDLE_ID).join("updates"))
}

/// The AppImage that runs this process, or none. The AppImage runtime sets `APPIMAGE` (the file)
/// and `APPDIR` (its mount). A program that starts from a shell inside an AppImage inherits both,
/// so the executable must be in the mount.
pub fn running() -> Result<Option<BundleInfo>, String> {
    let exe = std::env::current_exe().map_err(|e| format!("could not find this executable: {e}"))?;
    let var = |k: &str| std::env::var_os(k).map(PathBuf::from);
    Ok(running_from(&exe, var("APPIMAGE"), var("APPDIR")))
}

fn running_from(exe: &Path, appimage: Option<PathBuf>, appdir: Option<PathBuf>) -> Option<BundleInfo> {
    let (file, dir) = (appimage?, appdir?);
    if !exe.starts_with(&dir) || !file.is_file() {
        return None;
    }
    let version = std::fs::read_to_string(dir.join("usr/share/marionette-rune/version")).ok()?.trim().to_owned();
    Some(BundleInfo { path: file, id: BUNDLE_ID.into(), version, team: None })
}

/// The downloaded file is the app. It gets the right to run.
pub fn prepare(package: &Path, dir: &Path) -> Result<PathBuf, String> {
    let app = dir.join("Marionette-Rune.AppImage");
    std::fs::rename(package, &app).map_err(|e| format!("could not stage the update: {e}"))?;
    std::fs::set_permissions(&app, std::fs::Permissions::from_mode(0o755)).map_err(|e| format!("could not make the update executable: {e}"))?;
    Ok(app)
}

/// The staged file must be a type 2 AppImage with the SHA-256 of the feed.
pub fn verify(app: &Path, _running: &BundleInfo, _version: &str, _trust: &Trust, sha256: &str) -> Result<(), String> {
    use std::io::Read;
    let mut head = [0u8; 11];
    std::fs::File::open(app).and_then(|mut f| f.read_exact(&mut head)).map_err(|e| format!("could not read the update: {e}"))?;
    if head[..4] != *b"\x7fELF" || head[8..] != *b"AI\x02" {
        return Err("the update is not an AppImage".into());
    }
    crate::service::check_sha256(app, sha256)
}

/// Puts the staged file in place of the running AppImage. The copy goes beside it first, so the
/// last step is one rename, and a failed step keeps the old app.
pub fn install(app: &Path, running: &BundleInfo, _relaunch: bool) -> Result<(), String> {
    let dest = &running.path;
    let parent = dest.parent().ok_or("the app has no parent folder")?;
    let name = dest.file_name().ok_or("the app has no name")?.to_string_lossy();
    let incoming = parent.join(format!(".{name}.update-{}-{}", std::process::id(), next_seq()));
    let put = || -> std::io::Result<()> {
        std::fs::copy(app, &incoming)?;
        std::fs::set_permissions(&incoming, std::fs::Permissions::from_mode(0o755))?;
        std::fs::File::open(&incoming)?.sync_all()?;
        std::fs::rename(&incoming, dest)
    };
    put().map_err(|e| {
        std::fs::remove_file(&incoming).ok();
        format!("could not put the update in {}: {e}", parent.display())
    })
}

/// Waits until process `$1` ends, then runs `$2`.
const RELAUNCH_SCRIPT: &str = r#"i=0
while kill -0 "$1" 2>/dev/null; do
    i=$((i + 1))
    if [ "$i" -ge 600 ]; then
        exit 0
    fi
    sleep 0.05
done
unset APPIMAGE APPDIR ARGV0 OWD
exec "$2"
"#;

/// Starts the AppImage again after this process ends.
pub fn relaunch(running: &BundleInfo, _test: bool) -> Result<(), String> {
    Command::new("/bin/sh")
        .args(["-c", RELAUNCH_SCRIPT, "marionette-update-relaunch"])
        .arg(std::process::id().to_string())
        .arg(&running.path)
        .current_dir("/")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .process_group(0)
        .spawn()
        .map(drop)
        .map_err(|e| format!("could not start the relaunch helper: {e}"))
}

/// The stage folder goes after the install.
pub const KEEPS_STAGE: bool = false;

#[cfg(test)]
mod tests {
    use super::*;

    const APPIMAGE: &[u8] = b"\x7fELF\x02\x01\x01\x00AI\x02 the rest";

    fn info(path: PathBuf) -> BundleInfo {
        BundleInfo { path, id: BUNDLE_ID.into(), version: "0.0.1".into(), team: None }
    }

    #[test]
    fn only_a_process_in_the_mount_is_the_app() {
        let root = crate::testkit::temp("appimage-run");
        let dir = root.join("mount");
        std::fs::create_dir_all(dir.join("usr/share/marionette-rune")).unwrap();
        std::fs::write(dir.join("usr/share/marionette-rune/version"), "1.2.3\n").unwrap();
        let file = root.join("M.AppImage");
        std::fs::write(&file, APPIMAGE).unwrap();
        let exe = dir.join("usr/bin/marionette");
        let run = running_from(&exe, Some(file.clone()), Some(dir.clone())).unwrap();
        assert_eq!((run.path, run.version.as_str()), (file.clone(), "1.2.3"));
        // A dev binary that a shell inside the app starts has the same env.
        assert_eq!(running_from(Path::new("/Users/dev/target/marionette"), Some(file.clone()), Some(dir.clone())), None);
        assert_eq!(running_from(&exe, None, Some(dir)), None);
        std::fs::remove_dir_all(&root).ok();
    }

    #[test]
    fn an_update_replaces_the_file_and_can_run() {
        let root = crate::testkit::temp("appimage-swap");
        std::fs::create_dir_all(root.join("stage")).unwrap();
        let dest = root.join("M.AppImage");
        std::fs::write(&dest, "old").unwrap();
        let package = root.join("stage/package");
        std::fs::write(&package, APPIMAGE).unwrap();
        let sha = crate::sha256::file_hex(&package).unwrap();
        let app = prepare(&package, &root.join("stage")).unwrap();
        verify(&app, &info(dest.clone()), "0.0.2", &Trust::Checksum, &sha).unwrap();
        install(&app, &info(dest.clone()), false).unwrap();
        assert_eq!(std::fs::read(&dest).unwrap(), APPIMAGE);
        assert_eq!(std::fs::metadata(&dest).unwrap().permissions().mode() & 0o777, 0o755);
        assert_eq!(std::fs::read_dir(&root).unwrap().count(), 2, "no work file stays");
        // A file that changed after the download, and a file of another kind, do not pass.
        std::fs::write(&app, [APPIMAGE, b"x"].concat()).unwrap();
        assert!(verify(&app, &info(dest.clone()), "0.0.2", &Trust::Checksum, &sha).unwrap_err().contains("SHA-256"));
        std::fs::write(&app, "#!/bin/sh\necho this is a script").unwrap();
        assert!(verify(&app, &info(dest.clone()), "0.0.2", &Trust::Checksum, &sha).unwrap_err().contains("AppImage"));
        // A missing stage keeps the app.
        assert!(install(&root.join("none"), &info(dest.clone()), false).is_err());
        assert_eq!(std::fs::read(&dest).unwrap(), APPIMAGE);
        std::fs::remove_dir_all(&root).ok();
    }
}
