//! `/bridge/desktop/fs.openPath` (Electron `open-local-path.cjs`): opens a file or a folder that
//! is outside the workspace in its default app. A script, an app or an executable file only shows
//! in the file manager: a link in a reply must never run code.

use std::path::{Path, PathBuf};

use marionette_client::DESKTOP_BRIDGE;
use serde_json::{Value, json};

use crate::net::Ev;

/// `UNSAFE`: a path with one of these extensions, at the end or as a folder in the path.
const UNSAFE: &[&str] = &[
    "app", "exe", "com", "command", "sh", "bash", "zsh", "fish", "ps1", "psm1", "bat", "cmd", "py", "pyw", "pyc", "pyo", "js", "mjs", "cjs", "vbs", "vbe", "wsf", "wsh", "scr", "msi", "lnk", "url", "webloc",
    "desktop", "jar", "workflow", "scpt", "applescript", "jse", "hta", "cpl", "pif", "reg", "scf", "gadget", "application", "pl", "rb", "php",
    "pyz", "pyzw", "terminal", "msc", "settingcontent-ms", "fileloc", "inetloc",
];

/// The seam in `Host::act`. True when it took the post.
pub fn take_post(h: &mut crate::host::Host, path: &str, body: &Value) -> bool {
    if path.strip_prefix(DESKTOP_BRIDGE) != Some("fs.openPath") || std::env::var_os("MARIONETTE_FIXTURES").is_some() {
        return false;
    }
    h.shell.posting.insert(path.to_owned());
    let (path, target, evs, waker) = (path.to_owned(), body["path"].as_str().unwrap_or_default().to_owned(), h.ev_tx.clone(), h.waker.clone());
    std::thread::spawn(move || {
        let reply = match open(&target, &crate::launch::home()) {
            Ok(action) => json!({"ok": true, "action": action}),
            Err(e) => json!({"ok": false, "error": e}),
        };
        let _ = evs.send(Ev::Posted(path, Ok(reply)));
        if let Some(w) = &waker {
            w();
        }
    });
    true
}

fn open(input: &str, home: &Path) -> Result<&'static str, String> {
    let asked = local_path(input, home)?;
    let target = std::fs::canonicalize(&asked).map_err(|e| e.to_string())?;
    // Windows `canonicalize` gives the `\\?\C:\` form of a local path.
    let text = target.to_string_lossy().into_owned();
    let target = match text.strip_prefix(r"\\?\") {
        Some(rest) if cfg!(windows) => PathBuf::from(rest),
        _ => target,
    };
    // The end of a symlink gets the same check (a network share on Windows).
    local_path(&target.to_string_lossy(), home)?;
    let meta = std::fs::metadata(&target).map_err(|e| e.to_string())?;
    if !meta.is_file() && !meta.is_dir() {
        return Err("Only regular files and folders can be opened".into());
    }
    let reveal = is_unsafe(&asked) || is_unsafe(&target) || (meta.is_file() && executable(&meta));
    launch(&target, reveal)?;
    Ok(if reveal { "revealed" } else { "opened" })
}

/// `localPath`: an absolute path of this computer, from a path, a `~/` path or a `file:` URL.
fn local_path(input: &str, home: &Path) -> Result<PathBuf, String> {
    let control = |t: &str| t.chars().any(|c| c.is_ascii_control());
    if input.is_empty() || control(input) {
        return Err("Invalid local path".into());
    }
    let drive = |t: &str| {
        let b = t.as_bytes();
        b.len() > 2 && b[0].is_ascii_alphabetic() && b[1] == b':' && matches!(b[2], b'\\' | b'/')
    };
    let mut target = input.to_owned();
    if input.get(..5).is_some_and(|s| s.eq_ignore_ascii_case("file:")) {
        let rest = &input[5..];
        let rest = match rest.strip_prefix("//") {
            Some(r) => {
                let at = r.find('/').unwrap_or(r.len());
                if !r[..at].is_empty() && !r[..at].eq_ignore_ascii_case("localhost") {
                    return Err("Remote file hosts are not supported".into());
                }
                &r[at..]
            }
            None => rest,
        };
        if rest.contains(['?', '#']) {
            return Err("File URL must encode literal query or fragment characters".into());
        }
        target = percent_decode(rest)?;
        if cfg!(windows) && target.len() > 3 && drive(&target[1..]) {
            target.remove(0);
        }
    } else if !drive(input) && scheme(input) {
        return Err("Unsupported path scheme".into());
    }
    if let Some(rest) = target.strip_prefix("~/") {
        target = home.join(rest).to_string_lossy().into_owned();
    }
    let slash = |c: Option<char>| matches!(c, Some('/' | '\\'));
    let mut chars = target.chars();
    if control(&target) || (slash(chars.next()) && slash(chars.next())) {
        return Err("Invalid or network path".into());
    }
    let good = if cfg!(windows) { drive(&target) && !target[2..].contains(':') } else { target.starts_with('/') && !drive(&target[1..]) && !target.contains('\\') };
    if good { Ok(PathBuf::from(target)) } else { Err("An absolute path for this computer is required".into()) }
}

/// `/^[a-z][a-z\d+.-]*:/i`.
fn scheme(t: &str) -> bool {
    let Some((name, _)) = t.split_once(':') else { return false };
    name.starts_with(|c: char| c.is_ascii_alphabetic()) && name.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '+' | '.' | '-'))
}

fn percent_decode(t: &str) -> Result<String, String> {
    let (b, mut out, mut i) = (t.as_bytes(), Vec::with_capacity(t.len()), 0);
    while i < b.len() {
        if b[i] == b'%' {
            let hex = b.get(i + 1..i + 3).filter(|h| h.iter().all(u8::is_ascii_hexdigit)).and_then(|h| std::str::from_utf8(h).ok()).and_then(|h| u8::from_str_radix(h, 16).ok()).ok_or("Invalid local path")?;
            // `fileURLToPath` refuses an encoded separator.
            if hex == b'/' || (cfg!(windows) && hex == b'\\') {
                return Err("Invalid local path".into());
            }
            out.push(hex);
            i += 3;
        } else {
            out.push(b[i]);
            i += 1;
        }
    }
    String::from_utf8(out).map_err(|_| "Invalid local path".into())
}

fn is_unsafe(p: &Path) -> bool {
    p.to_string_lossy().split(['/', '\\']).any(|part| part.rsplit_once('.').is_some_and(|(_, ext)| UNSAFE.iter().any(|u| ext.eq_ignore_ascii_case(u))))
}

#[cfg(unix)]
fn executable(m: &std::fs::Metadata) -> bool {
    use std::os::unix::fs::PermissionsExt;
    m.permissions().mode() & 0o111 != 0
}
#[cfg(not(unix))]
fn executable(_: &std::fs::Metadata) -> bool {
    false
}

#[cfg(target_os = "macos")]
fn launch(target: &Path, reveal: bool) -> Result<(), String> {
    let mut cmd = std::process::Command::new("/usr/bin/open");
    if reveal {
        cmd.arg("-R");
    }
    let out = cmd.arg(target).output().map_err(|e| e.to_string())?;
    if out.status.success() { Ok(()) } else { Err(String::from_utf8_lossy(&out.stderr).trim().to_owned()) }
}

/// The shell opens the file. `explorer <path>` opens another folder when the name has a comma.
#[cfg(windows)]
fn launch(target: &Path, reveal: bool) -> Result<(), String> {
    let done = if reveal { rune::reveal_path(target) } else { rune::open_path(target) };
    done.map_err(|e| e.to_string())
}

#[cfg(not(any(target_os = "macos", windows)))]
fn launch(target: &Path, reveal: bool) -> Result<(), String> {
    let target = if reveal { target.parent().unwrap_or(target) } else { target };
    let out = std::process::Command::new("xdg-open").arg(target).output().map_err(|e| e.to_string())?;
    if out.status.success() { Ok(()) } else { Err(String::from_utf8_lossy(&out.stderr).trim().to_owned()) }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A link with a query reaches the browser, and a file with a comma its program. It opens
    /// windows, so it runs on a throwaway machine only (`rune-setup.yml`).
    #[cfg(windows)]
    #[test]
    #[ignore = "opens the browser and a text editor"]
    fn windows_opens_a_link_and_a_file() {
        let wait = |text: &str| {
            let list = format!("(Get-CimInstance Win32_Process | ? {{ $_.ProcessId -ne $PID -and \"$($_.CommandLine)\".Contains('{text}') }}).Name");
            for _ in 0..20 {
                let out = std::process::Command::new("powershell.exe").args(["-NoProfile", "-Command", &list]).output().unwrap();
                let name = String::from_utf8_lossy(&out.stdout).trim().to_owned();
                if !name.is_empty() {
                    eprintln!("{text}: {name}");
                    return;
                }
                std::thread::sleep(std::time::Duration::from_millis(500));
            }
            panic!("no program got {text}");
        };
        let url = "https://example.com/oauth/authorize?code=true&client_id=9d1c&redirect_uri=https%3A%2F%2Fexample.com%2Fcallback&scope=a%3Ab+c";
        assert!(crate::host::open_url(url));
        wait(url);
        assert!(!crate::host::open_url("file:///C:/Windows"));
        let file = std::env::temp_dir().join("mn open, b.txt");
        std::fs::write(&file, "x").unwrap();
        launch(&file, false).unwrap();
        wait("mn open, b.txt");
        let _ = std::fs::remove_file(&file);
    }

    #[cfg(unix)]
    #[test]
    fn only_a_local_absolute_path_passes() {
        let home = Path::new("/Users/dev");
        let ok = |t: &str| local_path(t, home).map(|p| p.to_string_lossy().into_owned());
        assert_eq!(ok("~/Downloads/report.pdf").unwrap(), "/Users/dev/Downloads/report.pdf");
        assert_eq!(ok("file:///Users/dev/a%20b.pdf").unwrap(), "/Users/dev/a b.pdf");
        assert_eq!(ok("FILE://localhost/tmp/x").unwrap(), "/tmp/x");
        for bad in ["", "a.pdf", "//host/share", "file://host/x", "file:///a?b", "file:///a%2Fb", "file:///a%0Ab", "https://x.y/z", "/a\nb", "C:/x", "/C:/x", "file:///a%", "é"] {
            assert!(ok(bad).is_err(), "{bad:?}");
        }
    }

    #[test]
    fn a_script_or_an_app_only_shows_in_the_file_manager() {
        for p in ["/a/run.sh", "/a/Tool.APP", "/a/Tool.app/Contents/x.txt", "/a/x.tar.py", "/a/x.pyz", "/a/x.pyc", "/a/x.settingcontent-ms"] {
            assert!(is_unsafe(Path::new(p)), "{p}");
        }
        for p in ["/a/report.pdf", "/a/shell", "/a/app/x.txt", "/a/x.sh.txt"] {
            assert!(!is_unsafe(Path::new(p)), "{p}");
        }
    }
}
