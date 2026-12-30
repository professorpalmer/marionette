// Ported from anomalyco/opencode-rune `features/updater/src/mac.rs` and `apply.rs` (rev 11c2b78),
// macOS parts only, and changed for Marionette: zip packages only, no delta patches, no fixed team,
// no Gatekeeper step (a loopback test app is ad-hoc signed).
//
// MIT License
//
// Copyright (c) 2026 Anomaly
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

//! The macOS parts of the updater: bundle facts, the signature checks, the unpack, the swap of
//! the bundle and the relaunch after the app quits.

use std::io;
use std::os::unix::process::CommandExt as _;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use crate::policy::Trust;
pub use crate::info::{BUNDLE_ID, BundleInfo};
use crate::info::next_seq;

/// `~/Library/Caches/gg.puppetmaster.marionette-rune/Updates`.
pub fn updates_dir() -> Option<PathBuf> {
    let home = std::env::var_os("HOME").filter(|h| !h.is_empty())?;
    Some(PathBuf::from(home).join("Library/Caches").join(BUNDLE_ID).join("Updates"))
}

/// The `.app` of an executable path (`X.app/Contents/MacOS/<exe>`), or none.
pub fn bundle_root_from_exe(exe: &Path) -> Option<PathBuf> {
    let macos = exe.parent()?;
    if macos.file_name()? != "MacOS" {
        return None;
    }
    let contents = macos.parent()?;
    if contents.file_name()? != "Contents" {
        return None;
    }
    let app = contents.parent()?;
    (app.extension()? == "app").then(|| app.to_path_buf())
}

fn plist_field(plist: &Path, key: &str) -> Result<String, String> {
    let out = Command::new("/usr/libexec/PlistBuddy").args(["-c", &format!("Print :{key}")]).arg(plist).output().map_err(|e| format!("could not run PlistBuddy: {e}"))?;
    if !out.status.success() {
        return Err(format!("{} has no {key}", plist.display()));
    }
    Ok(String::from_utf8_lossy(&out.stdout).trim().to_owned())
}

/// The signing team of `app` (`TeamIdentifier`), or `None` for an ad-hoc or unsigned app.
pub fn team_of(app: &Path) -> Option<String> {
    let out = Command::new("/usr/bin/codesign").args(["--display", "--verbose=4"]).arg(app).output().ok()?;
    let text = format!("{}\n{}", String::from_utf8_lossy(&out.stdout), String::from_utf8_lossy(&out.stderr));
    text.lines().find_map(|line| {
        let team = line.strip_prefix("TeamIdentifier=")?.trim();
        (team != "not set" && !team.is_empty()).then(|| team.to_owned())
    })
}

/// The facts of `app`: bundle id and version from `Info.plist`, and the signing team.
pub fn bundle_info(app: &Path) -> Result<BundleInfo, String> {
    let plist = app.join("Contents/Info.plist");
    let id = plist_field(&plist, "CFBundleIdentifier")?;
    let version = plist_field(&plist, "CFBundleShortVersionString")?;
    Ok(BundleInfo { path: app.to_path_buf(), id, version, team: team_of(app) })
}

/// `codesign --verify --deep --strict`. For a team trust, also the code requirement: an Apple
/// anchor and a leaf certificate of that team.
pub fn verify_signature(app: &Path, trust: &Trust) -> Result<(), String> {
    let mut cs = Command::new("/usr/bin/codesign");
    cs.args(["--verify", "--deep", "--strict"]);
    if let Trust::Team(team) = trust {
        // With no `=` at the start, codesign takes the text as the name of a file.
        cs.arg("-R").arg(format!("=anchor apple generic and certificate leaf[subject.OU] = \"{team}\""));
    }
    let out = cs.arg(app).output().map_err(|e| format!("could not run codesign: {e}"))?;
    if !out.status.success() {
        return Err(format!("the code signature of the update is not valid: {}", String::from_utf8_lossy(&out.stderr).trim()));
    }
    Ok(())
}

/// Checks an unpacked update against the running app: bundle id, version, signature, team.
pub fn verify_bundle(app: &Path, running: &BundleInfo, version: &str, trust: &Trust) -> Result<BundleInfo, String> {
    let info = bundle_info(app)?;
    if info.id != running.id {
        return Err(format!("the update has bundle id {}, not {}", info.id, running.id));
    }
    if info.version != version {
        return Err(format!("the update has version {}, and the feed says {version}", info.version));
    }
    verify_signature(app, trust)?;
    crate::policy::accept_team(trust, info.team.as_deref())?;
    Ok(info)
}

/// Unpacks a zip (`ditto -x -k`) into `into`, which must hold exactly one `.app`.
pub fn unpack_zip(zip: &Path, into: &Path) -> Result<PathBuf, String> {
    let out = Command::new("/usr/bin/ditto").args(["-x", "-k"]).arg(zip).arg(into).output().map_err(|e| format!("could not run ditto: {e}"))?;
    if !out.status.success() {
        return Err(format!("could not unpack the update: {}", String::from_utf8_lossy(&out.stderr).trim()));
    }
    let entries = std::fs::read_dir(into).map_err(|e| format!("could not read the unpacked update: {e}"))?;
    // `file_type` does not follow a symlink, so a symlinked `.app` does not count.
    let mut apps: Vec<PathBuf> = entries
        .flatten()
        .filter(|e| e.file_type().is_ok_and(|t| t.is_dir()) && e.path().extension().is_some_and(|x| x == "app"))
        .map(|e| e.path())
        .collect();
    if apps.len() != 1 {
        return Err(format!("the update must hold 1 .app, and it holds {}", apps.len()));
    }
    Ok(apps.remove(0))
}

/// Puts `staged` in place of `dest`. When the last move fails, the old bundle comes back.
/// The temporary names are unique, and a path that is there already stops the swap.
pub fn swap(staged: &Path, dest: &Path) -> Result<(), String> {
    let parent = dest.parent().ok_or("the app has no parent folder")?;
    let name = dest.file_name().ok_or("the app has no name")?.to_string_lossy();
    let (pid, seq) = (std::process::id(), next_seq());
    let incoming = parent.join(format!(".{name}.update-{pid}-{seq}"));
    let outgoing = parent.join(format!(".{name}.previous-{pid}-{seq}"));
    for p in [&incoming, &outgoing] {
        if std::fs::symlink_metadata(p).is_ok() {
            return Err(format!("{} is there already", p.display()));
        }
    }
    move_bundle(staged, &incoming).map_err(|e| format!("could not stage the update in {}: {e}", parent.display()))?;
    if let Err(e) = move_bundle(dest, &outgoing) {
        std::fs::remove_dir_all(&incoming).ok();
        return Err(format!("could not move the current app aside: {e}"));
    }
    if let Err(e) = move_bundle(&incoming, dest) {
        move_bundle(&outgoing, dest).ok();
        std::fs::remove_dir_all(&incoming).ok();
        return Err(format!("could not move the update into place: {e}"));
    }
    std::fs::remove_dir_all(&outgoing).ok();
    Ok(())
}

fn move_bundle(from: &Path, to: &Path) -> io::Result<()> {
    match std::fs::rename(from, to) {
        Err(e) if e.kind() == io::ErrorKind::CrossesDevices => {
            let st = Command::new("/usr/bin/ditto").arg(from).arg(to).status()?;
            if !st.success() {
                std::fs::remove_dir_all(to).ok();
                return Err(io::Error::other("ditto failed across volumes"));
            }
            std::fs::remove_dir_all(from)
        }
        other => other,
    }
}

/// The running app, or none for a bare binary.
pub fn running() -> Result<Option<BundleInfo>, String> {
    let exe = std::env::current_exe().and_then(|p| p.canonicalize()).map_err(|e| format!("could not find this executable: {e}"))?;
    bundle_root_from_exe(&exe).map(|app| bundle_info(&app)).transpose()
}

/// Turns the downloaded package into the staged app: one `.app` in `dir`.
pub fn prepare(package: &Path, dir: &Path) -> Result<PathBuf, String> {
    let unpacked = dir.join("unpacked");
    std::fs::create_dir_all(&unpacked).map_err(|e| format!("could not make {}: {e}", unpacked.display()))?;
    let app = unpack_zip(package, &unpacked)?;
    std::fs::remove_file(package).ok();
    Ok(app)
}

/// Checks the staged app. The signature covers its files, so the SHA-256 of the zip is not used.
pub fn verify(app: &Path, running: &BundleInfo, version: &str, trust: &Trust, _sha256: &str) -> Result<(), String> {
    verify_bundle(app, running, version, trust).map(drop)
}

/// Puts the staged app in place of the running one.
pub fn install(app: &Path, running: &BundleInfo, _relaunch: bool) -> Result<(), String> {
    swap(app, &running.path)
}

/// Opens the new app after this process ends.
pub fn relaunch(running: &BundleInfo, test: bool) -> Result<(), String> {
    spawn_relaunch(&running.path, test)
}

/// The stage folder goes after the install.
pub const KEEPS_STAGE: bool = false;

/// The relaunch helper: waits until process `$1` ends and leaves Launch Services, then opens the
/// bundle `$2` again. `$3` is `-g` to open it in the background (test mode), or empty.
const RELAUNCH_SCRIPT: &str = r#"pid="$1"
bundle="$2"
bg="$3"
i=0
while /bin/kill -0 "$pid" 2>/dev/null; do
    i=$((i + 1))
    if [ "$i" -ge 600 ]; then
        exit 0
    fi
    /bin/sleep 0.05
done
if [ -x /usr/bin/lsappinfo ]; then
    j=0
    while /usr/bin/lsappinfo find "pid=$pid" 2>/dev/null | /usr/bin/grep -q "ASN:"; do
        j=$((j + 1))
        if [ "$j" -ge 40 ]; then
            break
        fi
        /bin/sleep 0.05
    done
fi
/bin/sleep 0.1
attempt=0
while [ "$attempt" -lt 10 ]; do
    if [ -n "$bg" ]; then
        /usr/bin/open -g "$bundle" && exit 0
    else
        /usr/bin/open "$bundle" && exit 0
    fi
    attempt=$((attempt + 1))
    /bin/sleep 0.15
done
"#;

/// Starts a detached helper that opens `bundle` again after this process ends.
pub fn spawn_relaunch(bundle: &Path, background: bool) -> Result<(), String> {
    Command::new("/bin/sh")
        .args(["-c", RELAUNCH_SCRIPT, "marionette-update-relaunch"])
        .arg(std::process::id().to_string())
        .arg(bundle)
        .arg(if background { "-g" } else { "" })
        .current_dir("/")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .process_group(0)
        .spawn()
        .map(drop)
        .map_err(|e| format!("could not start the relaunch helper: {e}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_bundle_is_found_from_its_executable() {
        assert_eq!(bundle_root_from_exe(Path::new("/Applications/M.app/Contents/MacOS/marionette")), Some(PathBuf::from("/Applications/M.app")));
        assert_eq!(bundle_root_from_exe(Path::new("/Users/dev/target/debug/marionette")), None);
        assert_eq!(bundle_root_from_exe(Path::new("/x/Contents/MacOS/marionette")), None);
    }

    #[test]
    fn the_swap_puts_the_update_in_place() {
        let root = crate::testkit::temp("swap");
        let dest = root.join("Marionette Rune.app");
        let staged = root.join("stage/Marionette Rune.app");
        std::fs::create_dir_all(dest.join("Contents")).unwrap();
        std::fs::write(dest.join("Contents/v"), "old").unwrap();
        std::fs::create_dir_all(staged.join("Contents")).unwrap();
        std::fs::write(staged.join("Contents/v"), "new").unwrap();
        swap(&staged, &dest).unwrap();
        assert_eq!(std::fs::read_to_string(dest.join("Contents/v")).unwrap(), "new");
        assert!(!staged.exists());
        // No swap folder is left beside the app.
        let left: Vec<_> = std::fs::read_dir(&root).unwrap().flatten().map(|e| e.file_name()).filter(|n| n.to_string_lossy().starts_with('.')).collect();
        assert!(left.is_empty(), "{left:?}");
        std::fs::remove_dir_all(&root).ok();
    }

    #[test]
    fn a_failed_swap_keeps_the_old_app() {
        let root = crate::testkit::temp("swap-fail");
        let dest = root.join("A.app");
        std::fs::create_dir_all(&dest).unwrap();
        std::fs::write(dest.join("v"), "old").unwrap();
        // The staged update is not there: the swap fails and the old app stays.
        assert!(swap(&root.join("missing.app"), &dest).is_err());
        assert_eq!(std::fs::read_to_string(dest.join("v")).unwrap(), "old");
        std::fs::remove_dir_all(&root).ok();
    }
}
