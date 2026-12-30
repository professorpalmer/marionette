//! The facts of the app bundle (wave 9).
//!
//! A packaged app runs as `Marionette Rune.app/Contents/MacOS/marionette`. The bundle carries the
//! browser engine app in `Contents/Frameworks/` and its version in `Contents/Info.plist`. A bare
//! `cargo` binary has no bundle: then the version is `CARGO_PKG_VERSION`, and the engine comes from
//! `OPENCODE_BROWSER_ENGINE_APP` as before.
//!
//! Linux and Windows have the same two things in a plain folder ([`Install`]):
//!
//! | System | Program | Version | Engine |
//! | --- | --- | --- | --- |
//! | Linux (AppImage) | `usr/bin/marionette` | `usr/share/marionette-rune/version` | `usr/lib/marionette-rune/OpenCode Browser Engine/` |
//! | Windows | `marionette.exe` | `version.txt` | `OpenCode Browser Engine\\` |
//!
//! There the engine runs from the install itself (CEF stops only inside a macOS app).

use std::path::{Path, PathBuf};

/// The name of the browser engine app inside `Contents/Frameworks/`.
pub const ENGINE_APP: &str = "OpenCode Browser Engine.app";
/// The env var that `browser-pane` reads for the engine app ([`use_bundled_engine`]).
pub const ENGINE_ENV: &str = "OPENCODE_BROWSER_ENGINE_APP";

/// The bundle that holds this binary.
#[derive(Clone, Debug, PartialEq)]
pub struct Bundle {
    /// The `.app` folder.
    pub app: PathBuf,
}

impl Bundle {
    /// The bundle of an executable path (`X.app/Contents/MacOS/<exe>`), or none.
    pub fn of(exe: &Path) -> Option<Self> {
        let macos = exe.parent()?;
        let contents = macos.parent()?;
        let app = contents.parent()?;
        let is_app = macos.file_name()? == "MacOS" && contents.file_name()? == "Contents" && app.extension()? == "app";
        is_app.then(|| Self { app: app.to_owned() })
    }

    /// The bundle of the running binary, or none.
    pub fn current() -> Option<Self> {
        Self::of(&std::env::current_exe().ok()?)
    }

    /// `Contents/Info.plist`.
    pub fn info_plist(&self) -> PathBuf {
        self.app.join("Contents/Info.plist")
    }

    /// `CFBundleShortVersionString` of the bundle, or none.
    pub fn version(&self) -> Option<String> {
        plist_string(&std::fs::read_to_string(self.info_plist()).ok()?, "CFBundleShortVersionString")
    }

    /// The engine app in the bundle, when it is there.
    pub fn engine_app(&self) -> Option<PathBuf> {
        let p = self.app.join("Contents/Frameworks").join(ENGINE_APP);
        p.is_dir().then_some(p)
    }
}

/// The name of the engine folder on Linux and Windows.
pub const ENGINE_DIR: &str = "OpenCode Browser Engine";

/// The installed app on Linux and Windows.
#[derive(Clone, Debug, PartialEq)]
pub struct Install {
    pub version: String,
    pub engine: Option<PathBuf>,
}

impl Install {
    /// The install of the program `exe`, or none when it has no version file.
    pub fn of(exe: &Path, windows: bool) -> Option<Self> {
        let bin = exe.parent()?;
        let (version, engine) = if windows {
            (bin.join("version.txt"), bin.join(ENGINE_DIR))
        } else {
            let usr = bin.parent()?;
            (usr.join("share/marionette-rune/version"), usr.join("lib/marionette-rune").join(ENGINE_DIR))
        };
        let version = std::fs::read_to_string(version).ok()?.trim().to_owned();
        (!version.is_empty()).then(|| Self { version, engine: engine.is_dir().then_some(engine) })
    }

    /// The install of the running program. None on macOS, which has a [`Bundle`].
    pub fn current() -> Option<Self> {
        if cfg!(target_os = "macos") {
            return None;
        }
        Self::of(&std::env::current_exe().ok()?, cfg!(windows))
    }
}

/// The version of this app: the bundle version, else the crate version.
pub fn version() -> String {
    Bundle::current().and_then(|b| b.version()).or_else(|| Install::current().map(|i| i.version)).unwrap_or_else(|| env!("CARGO_PKG_VERSION").to_owned())
}

/// Points `browser-pane` at the engine of this app. Call it first in `main`, before any thread
/// starts. The engine of an [`Install`] replaces a value that is set: a restarted AppImage
/// inherits the path in the old mount. Elsewhere a set `OPENCODE_BROWSER_ENGINE_APP` wins.
///
/// The engine does not run from inside the bundle: CEF stops with SIGTRAP in `cef_initialize`
/// when its app is in a folder of another app (`X.app/Contents/<any>/`). A copy in a plain
/// folder works (probed 2026-12-12 with the same signed copy). Upstream also runs the engine from
/// a folder of its own (the download install). So the engine runs from a copy in
/// `~/.marionette-rune/browser-engine/` ([`install_engine`]).
///
/// `browser-pane` reads this variable only when it has debug assertions. So
/// `tools/package/mac.sh` builds `browser-pane` with debug assertions on, and with no engine
/// download source, in a release build. In `browser-pane`, debug assertions only let these env
/// overrides through (`installer.rs` `dev_override`, `source.rs` `runtime_override`). Its
/// `debug_assert!` checks run in this process, not in the engine process.
pub fn use_bundled_engine() {
    if let Some(engine) = Install::current().and_then(|i| i.engine) {
        // SAFETY: `main` calls this before it starts a thread, so no other thread reads the env.
        unsafe { std::env::set_var(ENGINE_ENV, engine) };
        return;
    }
    let Some(home) = std::env::var_os("HOME") else { return };
    let root = Path::new(&home).join(".marionette-rune/browser-engine");
    // A path of our own copy comes from the app before an update: its restart kept the env.
    if std::env::var_os(ENGINE_ENV).is_some_and(|set| !Path::new(&set).starts_with(&root)) {
        return;
    }
    let Some(engine) = Bundle::current().and_then(|b| b.engine_app()) else { return };
    match install_engine(&engine, &root) {
        // SAFETY: `main` calls this before it starts a thread, so no other thread reads the env.
        Ok(copy) => unsafe { std::env::set_var(ENGINE_ENV, copy) },
        Err(e) => eprintln!("browser engine: no copy outside the bundle in {}: {e}", root.display()),
    }
}

/// The files that tell two copies of the engine apart: the executable (it holds its signature)
/// and the seal of the other files.
const ENGINE_MARKS: [&str; 2] = ["Contents/MacOS/opencode-browser-engine", "Contents/_CodeSignature/CodeResources"];

/// Copies the engine app `engine` to `root/<CFBundleVersion>/`, unless the same engine is there,
/// and returns the path of the copy. A copy with other marks is replaced. Other folders in `root`
/// (older versions, copies that a stopped app left) are removed, so an update leaves no old engine.
/// On APFS the copy is a clone (`cp -c`) and takes no extra space.
pub fn install_engine(engine: &Path, root: &Path) -> std::io::Result<PathBuf> {
    use std::io::{Error, ErrorKind};
    let plist = std::fs::read_to_string(engine.join("Contents/Info.plist"))?;
    let version = plist_string(&plist, "CFBundleVersion").unwrap_or_else(|| "unknown".to_owned());
    if version.is_empty() || version.contains(['/', '\\']) || version.starts_with('.') {
        return Err(Error::new(ErrorKind::InvalidData, format!("bad engine version {version:?}")));
    }
    let dir = root.join(&version);
    let copy = dir.join(ENGINE_APP);
    let same = |a: &Path, b: &Path| ENGINE_MARKS.iter().all(|m| matches!((std::fs::read(a.join(m)), std::fs::read(b.join(m))), (Ok(x), Ok(y)) if x == y));
    if !same(engine, &copy) {
        std::fs::create_dir_all(root)?;
        let tmp = root.join(format!(".copy-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&tmp);
        std::fs::create_dir_all(&tmp)?;
        let status = std::process::Command::new("/bin/cp").arg("-c").arg("-R").arg(engine).arg(&tmp).status()?;
        if !status.success() {
            let _ = std::fs::remove_dir_all(&tmp);
            return Err(Error::other(format!("cp ended with {status}")));
        }
        // Another app can put the same engine there first. Then its copy is used.
        if dir.exists() && !same(engine, &copy) {
            let old = root.join(format!(".old-{}", std::process::id()));
            std::fs::rename(&dir, &old)?;
            let _ = std::fs::remove_dir_all(&old);
        }
        if !dir.exists() {
            std::fs::rename(&tmp, &dir)?;
        }
        let _ = std::fs::remove_dir_all(&tmp);
        if !same(engine, &copy) {
            return Err(Error::other("the copy does not match the engine of the bundle"));
        }
    }
    if let Ok(entries) = std::fs::read_dir(root) {
        for e in entries.flatten() {
            let name = e.file_name();
            // A work folder of another app that copies now is younger than ten minutes.
            let old = e.metadata().and_then(|m| m.modified()).ok().and_then(|t| t.elapsed().ok()).is_some_and(|age| age.as_secs() > 600);
            let stale_tmp = name.to_str().is_some_and(|n| n.starts_with('.')) && old;
            if name != version.as_str() && (stale_tmp || !name.to_string_lossy().starts_with('.')) {
                let _ = std::fs::remove_dir_all(e.path());
            }
        }
    }
    Ok(copy)
}

/// The string value of `key` in an XML property list (`<key>K</key><string>V</string>`).
fn plist_string(xml: &str, key: &str) -> Option<String> {
    let at = xml.find(&format!("<key>{key}</key>"))? + key.len() + 11;
    let rest = xml[at..].trim_start();
    let rest = rest.strip_prefix("<string>")?;
    Some(rest[..rest.find("</string>")?].to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_bundle_is_found_from_its_executable() {
        let b = Bundle::of(Path::new("/Applications/Marionette Rune.app/Contents/MacOS/marionette")).unwrap();
        assert_eq!(b.app, Path::new("/Applications/Marionette Rune.app"));
        assert_eq!(Bundle::of(Path::new("/Users/dev/target/debug/marionette")), None);
        assert_eq!(Bundle::of(Path::new("/x/Contents/MacOS/marionette")), None);
    }

    #[test]
    fn a_linux_or_windows_install_has_its_version_and_engine() {
        let root = std::env::temp_dir().join(format!("mn-install-test-{}", std::process::id()));
        let (linux, windows) = (root.join("usr/bin/marionette"), root.join("win/marionette.exe"));
        std::fs::create_dir_all(root.join("usr/share/marionette-rune")).unwrap();
        std::fs::create_dir_all(root.join("win").join(ENGINE_DIR)).unwrap();
        assert_eq!(Install::of(&linux, false), None);
        std::fs::write(root.join("usr/share/marionette-rune/version"), "0.0.2\n").unwrap();
        std::fs::write(root.join("win/version.txt"), "0.0.3\r\n").unwrap();
        assert_eq!(Install::of(&linux, false), Some(Install { version: "0.0.2".into(), engine: None }));
        assert_eq!(Install::of(&windows, true), Some(Install { version: "0.0.3".into(), engine: Some(root.join("win").join(ENGINE_DIR)) }));
        std::fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn the_engine_in_the_bundle_is_found() {
        let app = std::env::temp_dir().join(format!("mn-bundle-test-{}/Marionette Rune.app", std::process::id()));
        let b = Bundle { app: app.clone() };
        assert_eq!(b.engine_app(), None);
        let engine = app.join("Contents/Frameworks").join(ENGINE_APP);
        std::fs::create_dir_all(&engine).unwrap();
        assert_eq!(b.engine_app(), Some(engine));
        std::fs::remove_dir_all(app.parent().unwrap()).unwrap();
    }

    // `cp -c` (an APFS clone) is a macOS flag.
    #[cfg(target_os = "macos")]
    #[test]
    fn the_engine_is_copied_out_once_and_old_copies_go() {
        let base = std::env::temp_dir().join(format!("mn-engine-copy-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&base);
        let engine = base.join("Marionette Rune.app/Contents/Frameworks").join(ENGINE_APP);
        let write = |rel: &str, body: &str| {
            let p = engine.join(rel);
            std::fs::create_dir_all(p.parent().unwrap()).unwrap();
            std::fs::write(p, body).unwrap();
        };
        write("Contents/Info.plist", "<key>CFBundleVersion</key><string>1.2.3.41</string>");
        write(ENGINE_MARKS[0], "exe-a");
        write(ENGINE_MARKS[1], "seal-a");
        let root = base.join("state/browser-engine");
        std::fs::create_dir_all(root.join("1.0.0.40")).unwrap();
        std::fs::create_dir_all(root.join(".copy-1")).unwrap();
        let ten_minutes_ago = std::time::SystemTime::now() - std::time::Duration::from_secs(700);
        std::fs::File::open(root.join(".copy-1")).unwrap().set_modified(ten_minutes_ago).unwrap();
        std::fs::create_dir_all(root.join(".copy-2")).unwrap();

        let copy = install_engine(&engine, &root).unwrap();
        assert_eq!(copy, root.join("1.2.3.41").join(ENGINE_APP));
        assert_eq!(std::fs::read_to_string(copy.join(ENGINE_MARKS[0])).unwrap(), "exe-a");
        let mut names: Vec<_> = std::fs::read_dir(&root).unwrap().flatten().map(|e| e.file_name()).collect();
        names.sort();
        assert_eq!(names, [".copy-2", "1.2.3.41"]);

        // The same engine: the copy stays (a file only in the copy is still there).
        std::fs::write(copy.join("kept"), "x").unwrap();
        install_engine(&engine, &root).unwrap();
        assert!(copy.join("kept").exists());

        // A new signature of the same version: the copy is replaced.
        write(ENGINE_MARKS[0], "exe-b");
        install_engine(&engine, &root).unwrap();
        assert_eq!(std::fs::read_to_string(copy.join(ENGINE_MARKS[0])).unwrap(), "exe-b");
        assert!(!copy.join("kept").exists());
        std::fs::remove_dir_all(&base).unwrap();
    }

    #[test]
    fn the_plist_version_is_read() {
        let xml = "<dict>\n\t<key>CFBundleShortVersionString</key>\n\t<string>0.0.2</string>\n</dict>";
        assert_eq!(plist_string(xml, "CFBundleShortVersionString").as_deref(), Some("0.0.2"));
        assert_eq!(plist_string(xml, "CFBundleVersion"), None);
    }
}
