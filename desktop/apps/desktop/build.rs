//! Windows gives a main thread 1 MiB of stack; macOS and Linux give 8 MiB. Rune's layout recurses
//! one time for each nesting level, and OpenCode links its Windows binaries with 8 MiB for that
//! reason (`packages/desktop/apps/desktop/build.rs`). Without it the window stops at start with
//! "thread 'main' has overflowed its stack" (windows-probe run 50229340987).

//!
//! The app installs the backend of its own commit (`src/setup.rs`), so the two cannot differ. A
//! packaging job names the commit in `MARIONETTE_BACKEND_REVISION`. A local build takes the newest
//! commit that GitHub has, because a commit that is not pushed cannot be fetched.

use std::process::Command;

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-env-changed=MARIONETTE_BACKEND_REVISION");
    let git = |args: &[&str]| {
        let out = Command::new("git").args(args).output().ok().filter(|o| o.status.success())?;
        Some(String::from_utf8_lossy(&out.stdout).trim().to_owned()).filter(|s| !s.is_empty())
    };
    let revision = std::env::var("MARIONETTE_BACKEND_REVISION").ok().filter(|s| !s.is_empty());
    let revision = revision.or_else(|| git(&["merge-base", "HEAD", "origin/dev"])).or_else(|| git(&["rev-parse", "HEAD"]));
    println!("cargo:rustc-env=MARIONETTE_BACKEND_REVISION={}", revision.expect("a git checkout, or MARIONETTE_BACKEND_REVISION"));
    if std::env::var("CARGO_CFG_TARGET_ENV").as_deref() == Ok("msvc") {
        println!("cargo:rustc-link-arg-bins=/STACK:8388608");
        // The icon of the program: tools/package/windows.sh compiles it and names the file here.
        println!("cargo:rerun-if-env-changed=MARIONETTE_WINDOWS_RES");
        if let Some(res) = std::env::var_os("MARIONETTE_WINDOWS_RES").filter(|r| !r.is_empty()) {
            println!("cargo:rustc-link-arg-bins={}", res.to_string_lossy());
        }
    }
}
