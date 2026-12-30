//! Test parts: small signed app bundles, a feed folder and a loopback server.

use std::io::{BufRead, BufReader, Write};
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::process::Command;

use crate::feed::Source;

pub const BUNDLE_ID: &str = crate::info::BUNDLE_ID;

/// A new empty folder in the temp folder.
pub fn temp(name: &str) -> PathBuf {
    let p = std::env::temp_dir().join(format!("mn-updater-test-{}-{name}-{}", std::process::id(), crate::info::next_seq()));
    std::fs::remove_dir_all(&p).ok();
    std::fs::create_dir_all(&p).unwrap();
    p
}

/// `dir/Marionette Rune.app` with bundle id `id` and `version`: a copy of `/usr/bin/true` as the
/// executable, ad-hoc signed when `sign` is true.
pub fn make_app(dir: &Path, version: &str, id: &str, sign: bool) -> PathBuf {
    let app = dir.join("Marionette Rune.app");
    std::fs::create_dir_all(app.join("Contents/MacOS")).unwrap();
    let plist = format!(
        r#"<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleExecutable</key>
	<string>marionette</string>
	<key>CFBundleIdentifier</key>
	<string>{id}</string>
	<key>CFBundlePackageType</key>
	<string>APPL</string>
	<key>CFBundleShortVersionString</key>
	<string>{version}</string>
	<key>CFBundleVersion</key>
	<string>{version}</string>
</dict>
</plist>
"#
    );
    std::fs::write(app.join("Contents/Info.plist"), plist).unwrap();
    std::fs::copy("/usr/bin/true", app.join("Contents/MacOS/marionette")).unwrap();
    if sign {
        let out = Command::new("/usr/bin/codesign").args(["--force", "--sign", "-"]).arg(&app).output().unwrap();
        assert!(out.status.success(), "codesign: {}", String::from_utf8_lossy(&out.stderr));
    }
    app
}

/// Adds one byte to a file (it breaks a signature).
pub fn append(path: &Path) {
    let mut f = std::fs::OpenOptions::new().append(true).open(path).unwrap();
    f.write_all(b"\0").unwrap();
}

/// A package to publish, and the faults to put in it.
pub struct Pkg {
    pub version: &'static str,
    pub id: &'static str,
    /// The version in the app, when it is not `version`.
    pub app_version: Option<&'static str>,
    pub signed: bool,
    /// Change the executable after the signature.
    pub tamper: bool,
    /// Put a wrong SHA-256 in the feed.
    pub wrong_sha: bool,
    /// Add this to the size in the feed.
    pub size_delta: i64,
}

impl Pkg {
    pub fn new(version: &'static str) -> Pkg {
        Pkg { version, id: BUNDLE_ID, app_version: None, signed: true, tamper: false, wrong_sha: false, size_delta: 0 }
    }
}

/// Builds the zip of `pkg` and `feed.json` in `root/feed`, and gives the `file://` feed.
pub fn publish(root: &Path, pkg: &Pkg) -> Source {
    let build = root.join("build");
    std::fs::remove_dir_all(&build).ok();
    let app = make_app(&build, pkg.app_version.unwrap_or(pkg.version), pkg.id, pkg.signed);
    if pkg.tamper {
        append(&app.join("Contents/MacOS/marionette"));
    }
    let feed_dir = root.join("feed");
    std::fs::create_dir_all(&feed_dir).unwrap();
    let zip = feed_dir.join(format!("Marionette Rune-{}.zip", pkg.version));
    let out = Command::new("/usr/bin/ditto").args(["-c", "-k", "--keepParent"]).arg(&app).arg(&zip).output().unwrap();
    assert!(out.status.success(), "ditto: {}", String::from_utf8_lossy(&out.stderr));
    let size = std::fs::metadata(&zip).unwrap().len() as i64 + pkg.size_delta;
    let sha = if pkg.wrong_sha { "0".repeat(64) } else { crate::sha256::file_hex(&zip).unwrap() };
    let name = zip.file_name().unwrap().to_string_lossy();
    let feed = format!(r#"{{"version": "{}", "url": "{name}", "sha256": "{sha}", "size": {size}, "notes": "Test release"}}"#, pkg.version);
    std::fs::write(feed_dir.join("feed.json"), feed).unwrap();
    let url = format!("file://{}", feed_dir.join("feed.json").display()).replace(' ', "%20");
    Source::parse(&url).unwrap()
}

/// Serves the files of `dir` on `127.0.0.1` for `requests` requests, on a thread. Gives the port.
pub fn serve(dir: &Path, requests: usize) -> u16 {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();
    let dir = dir.to_path_buf();
    std::thread::spawn(move || {
        for stream in listener.incoming().take(requests) {
            let Ok(mut stream) = stream else { continue };
            let mut line = String::new();
            let mut reader = BufReader::new(stream.try_clone().unwrap());
            reader.read_line(&mut line).ok();
            loop {
                let mut h = String::new();
                if reader.read_line(&mut h).unwrap_or(0) == 0 || h == "\r\n" {
                    break;
                }
            }
            let path = line.split(' ').nth(1).unwrap_or("/").trim_start_matches('/').replace("%20", " ");
            match std::fs::read(dir.join(&path)) {
                Ok(body) => {
                    write!(stream, "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", body.len()).ok();
                    stream.write_all(&body).ok();
                }
                Err(_) => {
                    stream.write_all(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n").ok();
                }
            }
        }
    });
    port
}
