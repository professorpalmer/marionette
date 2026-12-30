//! The Windows steps of the updater. The package is the installer (`tools/package/installer.nsi`).
//! A file of a running program cannot change on Windows, so the installer runs silently, waits
//! until the app ends, replaces the files and starts the new app.

use std::os::windows::process::CommandExt as _;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

pub use crate::info::{BUNDLE_ID, BundleInfo};
use crate::policy::Trust;

const DETACHED_PROCESS: u32 = 0x0000_0008;
const CREATE_NEW_PROCESS_GROUP: u32 = 0x0000_0200;

/// `%LOCALAPPDATA%\gg.puppetmaster.marionette-rune\updates`.
pub fn updates_dir() -> Option<PathBuf> {
    let local = std::env::var_os("LOCALAPPDATA").map(PathBuf::from).filter(|p| p.is_absolute())?;
    Some(local.join(BUNDLE_ID).join("updates"))
}

/// The installed app that runs this process, or none: the folder of the executable has the
/// uninstaller and the version file that the installer writes.
pub fn running() -> Result<Option<BundleInfo>, String> {
    let exe = std::env::current_exe().map_err(|e| format!("could not find this executable: {e}"))?;
    let Some(dir) = exe.parent().filter(|d| d.join("Uninstall.exe").is_file()) else { return Ok(None) };
    let Ok(version) = std::fs::read_to_string(dir.join("version.txt")) else { return Ok(None) };
    Ok(Some(BundleInfo { path: dir.to_path_buf(), id: BUNDLE_ID.into(), version: version.trim().to_owned(), team: None }))
}

/// Windows runs a file by its extension.
pub fn prepare(package: &Path, dir: &Path) -> Result<PathBuf, String> {
    let app = dir.join("Marionette-Rune-Setup.exe");
    std::fs::rename(package, &app).map_err(|e| format!("could not stage the update: {e}"))?;
    Ok(app)
}

/// The staged file must be a Windows program with the SHA-256 of the feed.
pub fn verify(app: &Path, _running: &BundleInfo, _version: &str, _trust: &Trust, sha256: &str) -> Result<(), String> {
    use std::io::Read;
    let mut head = [0u8; 2];
    std::fs::File::open(app).and_then(|mut f| f.read_exact(&mut head)).map_err(|e| format!("could not read the update: {e}"))?;
    if head != *b"MZ" {
        return Err("the update is not a Windows installer".into());
    }
    crate::service::check_sha256(app, sha256)
}

/// Starts the installer. It waits for this process (`/PID=`), and `/RUN` starts the new app.
/// `/D=` is last and has no quotes: NSIS reads the rest of the line as the folder.
pub fn install(app: &Path, running: &BundleInfo, relaunch: bool) -> Result<(), String> {
    let mut cmd = Command::new(app);
    cmd.arg("/S").arg(format!("/PID={}", std::process::id()));
    if relaunch {
        cmd.arg("/RUN");
    }
    cmd.raw_arg(format!("/D={}", running.path.display()))
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .creation_flags(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP)
        .spawn()
        .map(drop)
        .map_err(|e| format!("could not start the installer: {e}"))
}

/// The installer starts the new app (`/RUN`).
pub fn relaunch(_running: &BundleInfo, _test: bool) -> Result<(), String> {
    Ok(())
}

/// The installer runs from the stage folder, so the folder stays. The next start removes it.
pub const KEEPS_STAGE: bool = true;
