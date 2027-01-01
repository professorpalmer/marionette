//! The headed browsers that the backend of this app left open (Electron
//! `reap-marionette-browsers.cjs`). They run in their own process group, so the stop of the
//! backend does not reach them, and they lock the cookies of their profile for the next start.
//!
//! The app reaps only after it stopped its own backend: another client can use the browsers of a
//! backend that it only attached to.

use std::collections::{HashMap, HashSet};

const BROWSERS: [&str; 5] = ["chrome", "chromium", "msedge", "brave", "google chrome"];
const TEMP_PREFIX: &str = "pm-cdp-";

#[derive(Clone, Debug, PartialEq)]
struct Row {
    pid: u32,
    parent: u32,
    command: String,
}

/// The value of `--user-data-dir`. The path can hold spaces, so it ends at the next ` --flag`.
fn data_dir(command: &str) -> &str {
    let Some((_, rest)) = command.split_once("--user-data-dir=") else { return "" };
    let bytes = rest.as_bytes();
    let end = (0..bytes.len()).find(|&i| bytes[i].is_ascii_whitespace() && rest[i + 1..].starts_with("--") && bytes.get(i + 3).is_some_and(u8::is_ascii_alphabetic));
    rest[..end.unwrap_or(rest.len())].trim()
}

fn normal(dir: &str) -> String {
    let dir = dir.trim().trim_matches(['"', '\'']);
    let dir = if cfg!(windows) { dir.replace('\\', "/") } else { dir.to_owned() };
    let dir = dir.trim_end_matches('/');
    // Windows and the usual macOS volumes ignore case.
    if cfg!(any(windows, target_os = "macos")) { dir.to_lowercase() } else { dir.to_owned() }
}

/// The pids to stop: a browser on a profile under `home`, and a browser on a throwaway profile
/// whose parent is gone or is this process.
fn targets(rows: &[Row], home: &str, own: u32) -> Vec<u32> {
    let parents: HashMap<u32, u32> = rows.iter().map(|r| (r.pid, r.parent)).collect();
    let home = normal(home);
    let roots = [".pmharness/browser-profile", ".pmharness/browser-profile-real", ".pmharness/browser-profile-small", ".puppetmaster/browser-profile", ".puppetmaster/browser-profiles"].map(|r| format!("{home}/{r}"));
    let orphan = |pid: u32| {
        let Some(&parent) = parents.get(&pid).filter(|p| **p > 1 && parents.contains_key(p)) else { return true };
        let (mut at, mut seen) = (parent, HashSet::new());
        while at > 1 && seen.insert(at) {
            if at == own {
                return true;
            }
            at = parents.get(&at).copied().unwrap_or(0);
        }
        false
    };
    rows.iter()
        .filter(|r| {
            let low = r.command.to_lowercase();
            let dir = normal(data_dir(&r.command));
            if dir.is_empty() || !BROWSERS.iter().any(|b| low.contains(b)) {
                return false;
            }
            if roots.iter().any(|root| dir == *root || dir.strip_prefix(root).is_some_and(|rest| rest.starts_with('/'))) {
                return true;
            }
            dir.rsplit('/').next().is_some_and(|n| n.starts_with(TEMP_PREFIX)) && orphan(r.pid)
        })
        .map(|r| r.pid)
        .collect()
}

#[cfg(any(unix, test))]
fn parse_ps(text: &str) -> Vec<Row> {
    text.lines()
        .filter_map(|l| {
            let (pid, rest) = l.trim_start().split_once(char::is_whitespace)?;
            let (parent, command) = rest.trim_start().split_once(char::is_whitespace)?;
            Some(Row { pid: pid.parse().ok().filter(|p| *p > 1)?, parent: parent.parse().ok()?, command: command.trim_start().to_owned() })
        })
        .collect()
}

/// Stops the browsers of this home. Best effort.
#[cfg(unix)]
pub fn run() {
    use std::process::Command;
    let Some(home) = std::env::var_os("HOME") else { return };
    let Ok(out) = Command::new("ps").args(["-axww", "-o", "pid=,ppid=,args="]).output() else { return };
    for pid in targets(&parse_ps(&String::from_utf8_lossy(&out.stdout)), &home.to_string_lossy(), std::process::id()) {
        let _ = Command::new("/bin/kill").args(["-TERM", &pid.to_string()]).status();
    }
}

/// Stops the browsers of this home. Best effort. Windows 11 has no `wmic`, so PowerShell lists
/// the processes.
#[cfg(windows)]
pub fn run() {
    use std::os::windows::process::CommandExt;
    use std::process::Command;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    let Some(home) = std::env::var_os("USERPROFILE") else { return };
    // Windows PowerShell writes to a pipe in the OEM code page.
    let script = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId) $($_.ParentProcessId) $($_.CommandLine)\" }";
    let Ok(out) = Command::new("powershell.exe").args(["-NoProfile", "-NonInteractive", "-Command", script]).creation_flags(CREATE_NO_WINDOW).output() else { return };
    let rows: Vec<Row> = String::from_utf8_lossy(&out.stdout)
        .lines()
        .filter_map(|l| {
            let mut parts = l.trim().splitn(3, ' ');
            Some(Row { pid: parts.next()?.parse().ok().filter(|p| *p > 1)?, parent: parts.next()?.parse().ok()?, command: parts.next().unwrap_or("").to_owned() })
        })
        .collect();
    for pid in targets(&rows, &home.to_string_lossy(), std::process::id()) {
        let _ = Command::new("taskkill").args(["/PID", &pid.to_string(), "/T", "/F"]).creation_flags(CREATE_NO_WINDOW).status();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_browsers_of_this_home_and_the_orphans_stop() {
        let ps = "\
  10     1 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome --user-data-dir=/Users/dev/.pmharness/browser-profile --no-first-run
  11     1 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome --user-data-dir=/Users/dev/Library/Application Support/Google/Chrome
  12     1 Google Chrome --user-data-dir=/Users/other/.pmharness/browser-profile
  13     1 Google Chrome --user-data-dir=/tmp/pm-cdp-abc --headless
  14    20 Google Chrome --user-data-dir=/tmp/pm-cdp-def
  15    99 Google Chrome --user-data-dir=/tmp/pm-cdp-ghi
  16     1 Google Chrome --user-data-dir=/Users/dev/.puppetmaster/browser-profiles/a b --x
  17     1 vim --user-data-dir=/Users/dev/.pmharness/browser-profile
  18     1 Google Chrome --user-data-dir=/Users/dev/.pmharness/browser-profile-old
  19     1 /Users/dev/.puppetmaster/browser/1/chrome-headless-shell --user-data-dir=/Users/dev/.pmharness/browser-profile-small --x
  20     1 python backend
  99     1 marionette";
        assert_eq!(targets(&parse_ps(ps), "/Users/dev", 99), [10, 13, 15, 16, 19]);
    }
}
