//! The native macOS helpers of the Electron app (`native/*.swift`, Electron
//! `build-native-computer.cjs`): `speech-macos` (dictation) and `computer-macos` (computer control).
//!
//! - A packaged app carries each helper in `Contents/MacOS/` (`tools/package/mac.sh`). The helpers are
//!   plain executables, so they run from the bundle (the browser engine does not, see wave 9).
//! - A bare `cargo` binary compiles a helper at its first use into
//!   `~/.marionette-rune/native/<name>-<hash>/<name>`. The hash is the SHA-256 of the source and the
//!   CPU, as Electron `compileDevelopmentMacHelper`. Call [`helper`] off the UI thread: a compile takes
//!   seconds.
//! - `swiftc` runs through `xcrun`. Each candidate toolchain is tried in turn (the default, each SDK
//!   of the Command Line Tools and of Xcode, then each `/Applications/Xcode*.app` with its own
//!   `DEVELOPER_DIR`), because an older compiler cannot read a newer SDK. The speech helper needs the
//!   macOS 26 SDK (SpeechAnalyzer).

use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::Mutex;

use sha2::{Digest, Sha256};

/// One helper: its executable name, its Swift source and the frameworks that it links.
#[derive(Clone, Copy, Debug)]
pub struct Helper {
    pub name: &'static str,
    source: &'static str,
    frameworks: &'static [&'static str],
    /// The oldest macOS that the packaged build loads on. A newer API behind `#available` then links weakly.
    macos: &'static str,
}

/// Dictation (SpeechAnalyzer). It needs no extra framework flag.
pub const SPEECH: Helper = Helper { name: "speech-macos", source: include_str!("../../../native/speech-macos.swift"), frameworks: &[], macos: "14.0" };

/// Computer control (Electron `computerFrameworks`).
pub const COMPUTER: Helper = Helper {
    name: "computer-macos",
    source: include_str!("../../../native/computer-macos.swift"),
    frameworks: &["AppKit", "ApplicationServices", "ScreenCaptureKit"],
    macos: "13.0",
};

/// One compile at a time for each helper name, so two first uses do not write the same file.
static COMPILING: Mutex<()> = Mutex::new(());

/// The Windows helper of computer control (Electron `native/computer-windows.ps1`).
const COMPUTER_SCRIPT: &str = include_str!("../../../native/computer-windows.ps1");

/// Writes the Windows helper to `~/.marionette-rune/native/` and gives its path. The name holds the
/// hash of the text, so a new version is a new file.
fn windows_script(home: &Path) -> Result<PathBuf, String> {
    let dir = home.join(".marionette-rune").join("native");
    let path = dir.join(format!("computer-windows-{}.ps1", &fingerprint(COMPUTER_SCRIPT)[..16]));
    if std::fs::read_to_string(&path).is_ok_and(|t| t == COMPUTER_SCRIPT) {
        return Ok(path);
    }
    std::fs::create_dir_all(&dir).and_then(|()| std::fs::write(&path, COMPUTER_SCRIPT)).map_err(|e| format!("{}: {e}", path.display()))?;
    Ok(path)
}

/// The path of `helper`: the copy in the bundle of the running app, else a development build that
/// this call compiles when the cache has none.
pub fn helper(helper: &Helper) -> Result<PathBuf, String> {
    if cfg!(windows) {
        return windows_script(&crate::launch::home());
    }
    if let Some(bundle) = crate::bundle::Bundle::current() {
        let packaged = bundle.app.join("Contents/MacOS").join(helper.name);
        return if packaged.is_file() { Ok(packaged) } else { Err(missing(helper)) };
    }
    let root = crate::launch::home().join(".marionette-rune").join("native");
    compile_cached(helper, &root)
}

/// The Electron texts of a packaged build without the helper.
fn missing(helper: &Helper) -> String {
    if helper.name == SPEECH.name {
        "This build does not include the on-device dictation helper.".into()
    } else {
        "Native computer: packaged macOS helper is missing".into()
    }
}

/// The fingerprint of a source on this CPU (`fingerprint` of `compileDevelopmentMacHelper`).
pub fn fingerprint(source: &str) -> String {
    let mut h = Sha256::new();
    h.update(source.as_bytes());
    h.update(std::env::consts::ARCH.as_bytes());
    h.finalize().iter().map(|b| format!("{b:02x}")).collect()
}

/// Compiles `helper` into `<root>/<name>-<hash16>/<name>` unless that file is there.
pub fn compile_cached(helper: &Helper, root: &Path) -> Result<PathBuf, String> {
    let hash = fingerprint(helper.source);
    let dir = root.join(format!("{}-{}", helper.name, &hash[..16]));
    let exe = dir.join(helper.name);
    let _one = COMPILING.lock().unwrap_or_else(|e| e.into_inner());
    if exe.is_file() {
        return Ok(exe);
    }
    std::fs::create_dir_all(&dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    restrict(&dir, 0o700);
    let source = dir.join(format!("{}.swift", helper.name));
    std::fs::write(&source, helper.source).map_err(|e| format!("{}: {e}", source.display()))?;
    // The compiler writes a partial file. The rename puts a whole executable in place.
    let partial = dir.join(format!(".{}.partial", helper.name));
    let mut args: Vec<String> = vec!["-O".into(), source.display().to_string(), "-o".into(), partial.display().to_string()];
    for f in helper.frameworks {
        args.extend(["-framework".into(), (*f).into()]);
    }
    compile_swift(&args, &dir.join("module-cache"))?;
    restrict(&partial, 0o700);
    std::fs::rename(&partial, &exe).map_err(|e| format!("{}: {e}", exe.display()))?;
    let _ = std::fs::remove_file(&source);
    Ok(exe)
}

#[cfg(unix)]
fn restrict(path: &Path, mode: u32) {
    use std::os::unix::fs::PermissionsExt;
    let _ = std::fs::set_permissions(path, std::fs::Permissions::from_mode(mode));
}

#[cfg(not(unix))]
fn restrict(_: &Path, _: u32) {}

/// A toolchain to try: an SDK path for `-sdk`, a `DEVELOPER_DIR`, or neither (the default).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Toolchain {
    pub sdk: Option<PathBuf>,
    pub developer_dir: Option<PathBuf>,
}

/// The names in `dir` that match `keep`, newest name first (`.sort().reverse()`).
fn names_desc(dir: &Path, keep: impl Fn(&str) -> bool) -> Vec<String> {
    let mut names: Vec<String> = std::fs::read_dir(dir)
        .map(|r| r.filter_map(|e| e.ok()?.file_name().into_string().ok()).filter(|n| keep(n)).collect())
        .unwrap_or_default();
    names.sort();
    names.reverse();
    names
}

/// `MacOSX<version>.sdk`.
fn is_sdk(name: &str) -> bool {
    name.strip_prefix("MacOSX")
        .and_then(|r| r.strip_suffix(".sdk"))
        .is_some_and(|v| !v.is_empty() && v.chars().all(|c| c.is_ascii_digit() || c == '.'))
}

/// `Xcode*.app`.
fn is_xcode(name: &str) -> bool {
    name.starts_with("Xcode") && name.ends_with(".app")
}

/// The toolchains in the Electron order (`sdkCandidates`).
pub fn toolchains() -> Vec<Toolchain> {
    let mut all = vec![Toolchain::default()];
    for root in [
        "/Library/Developer/CommandLineTools/SDKs",
        "/Applications/Xcode.app/Contents/Developer/Platforms/MacOSX.platform/Developer/SDKs",
    ] {
        for name in names_desc(Path::new(root), is_sdk) {
            all.push(Toolchain { sdk: Some(Path::new(root).join(name)), developer_dir: None });
        }
    }
    for name in names_desc(Path::new("/Applications"), is_xcode) {
        all.push(Toolchain { sdk: None, developer_dir: Some(Path::new("/Applications").join(name).join("Contents/Developer")) });
    }
    all
}

/// Runs `xcrun swiftc <args>` with each toolchain until one compiles. Gives that toolchain.
pub fn compile_swift(args: &[String], cache_root: &Path) -> Result<Toolchain, String> {
    compile_swift_with(args, cache_root, &toolchains())
}

pub fn compile_swift_with(args: &[String], cache_root: &Path, candidates: &[Toolchain]) -> Result<Toolchain, String> {
    let mut errors = Vec::new();
    for (i, t) in candidates.iter().enumerate() {
        let cache = cache_root.join(i.to_string());
        let _ = std::fs::create_dir_all(&cache);
        let mut cmd = Command::new("xcrun");
        cmd.arg("swiftc");
        if let Some(sdk) = &t.sdk {
            cmd.arg("-sdk").arg(sdk);
        }
        cmd.arg("-module-cache-path").arg(&cache).args(args);
        if let Some(dir) = &t.developer_dir {
            cmd.env("DEVELOPER_DIR", dir);
        }
        let label = t
            .developer_dir
            .as_ref()
            .or(t.sdk.as_ref())
            .map_or_else(|| "default".to_owned(), |p| p.display().to_string());
        match cmd.output() {
            Ok(out) if out.status.success() => return Ok(t.clone()),
            Ok(out) => {
                let stderr = String::from_utf8_lossy(&out.stderr);
                let first = stderr.lines().find(|l| !l.trim().is_empty()).unwrap_or("failed");
                errors.push(format!("[{label}] xcrun failed: {first}"));
            }
            Err(e) => errors.push(format!("[{label}] xcrun failed: {e}")),
        }
    }
    Err(format!("no SDK compiled it:\n{}", errors.join("\n")))
}

/// A universal (arm64 and x86_64) build of `helper` at `out`, for the bundle
/// (`buildUniversalMacHelper`). The x86_64 slice uses the toolchain that built the arm64 slice.
pub fn build_universal(helper: &Helper, out: &Path) -> Result<(), String> {
    let work = out.with_extension("work");
    let _ = std::fs::remove_dir_all(&work);
    std::fs::create_dir_all(&work).map_err(|e| format!("{}: {e}", work.display()))?;
    let result = (|| {
        let source = work.join(format!("{}.swift", helper.name));
        std::fs::write(&source, helper.source).map_err(|e| e.to_string())?;
        let common = |arch: &str, dest: &Path| {
            let mut a: Vec<String> = vec!["-O".into(), source.display().to_string()];
            for f in helper.frameworks {
                a.extend(["-framework".into(), (*f).into()]);
            }
            a.extend(["-target".into(), format!("{arch}-apple-macos{}", helper.macos), "-o".into(), dest.display().to_string()]);
            a
        };
        let arm = work.join("helper-arm64");
        let x64 = work.join("helper-x86_64");
        let toolchain = compile_swift(&common("arm64", &arm), &work.join("module-cache-arm64"))?;
        compile_swift_with(&common("x86_64", &x64), &work.join("module-cache-x64"), std::slice::from_ref(&toolchain))?;
        let mut lipo = Command::new("xcrun");
        lipo.args(["lipo", "-create"]).arg(&arm).arg(&x64).arg("-output").arg(out);
        if let Some(dir) = &toolchain.developer_dir {
            lipo.env("DEVELOPER_DIR", dir);
        }
        let status = lipo.status().map_err(|e| format!("lipo: {e}"))?;
        if !status.success() {
            return Err("lipo failed".into());
        }
        restrict(out, 0o755);
        Ok(())
    })();
    let _ = std::fs::remove_dir_all(&work);
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_windows_script_is_written_once_and_repaired() {
        let home = std::env::temp_dir().join(format!("mn-win-helper-{}", std::process::id()));
        let path = windows_script(&home).unwrap();
        assert!(path.extension().is_some_and(|e| e == "ps1"));
        std::fs::write(&path, "changed").unwrap();
        assert_eq!(windows_script(&home).unwrap(), path);
        assert_eq!(std::fs::read_to_string(&path).unwrap(), COMPUTER_SCRIPT);
        std::fs::remove_dir_all(&home).unwrap();
    }

    #[test]
    fn names_match_the_electron_patterns() {
        assert!(is_sdk("MacOSX26.4.sdk"));
        assert!(!is_sdk("MacOSX.sdk"));
        assert!(!is_sdk("MacOSX26.4.sdk.bak"));
        assert!(is_xcode("Xcode.app"));
        assert!(is_xcode("Xcode-beta.app"));
        assert!(!is_xcode("Xcodes.txt"));
    }

    #[test]
    fn the_fingerprint_follows_the_source() {
        assert_eq!(fingerprint("a"), fingerprint("a"));
        assert_ne!(fingerprint("a"), fingerprint("b"));
        assert_eq!(fingerprint("a").len(), 64);
    }

    /// The universal builds of the bundle (`cargo test -p marionette-desktop -- --ignored
    /// universal_helpers`): both slices, and each helper runs and only reports.
    #[cfg(target_os = "macos")]
    #[test]
    #[ignore]
    fn universal_helpers_build_and_run() {
        let dir = std::env::temp_dir().join(format!("mn-native-universal-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        for helper in [SPEECH, COMPUTER] {
            let out = dir.join(helper.name);
            build_universal(&helper, &out).unwrap();
            let archs = Command::new("xcrun").args(["lipo", "-archs"]).arg(&out).output().unwrap();
            let archs = String::from_utf8_lossy(&archs.stdout).trim().to_owned();
            eprintln!("{}: {archs}", helper.name);
            assert!(archs.contains("arm64") && archs.contains("x86_64"), "{archs}");
        }
        let check = Command::new(dir.join(SPEECH.name)).args(["--check", "--locale", "en-US"]).output().unwrap();
        let line = String::from_utf8_lossy(&check.stdout).trim().to_owned();
        eprintln!("speech-macos --check: {line}");
        assert_eq!(serde_json::from_str::<serde_json::Value>(&line).unwrap()["type"], "check");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn the_default_toolchain_is_first() {
        assert_eq!(toolchains()[0], Toolchain::default());
    }
}
