//! First-run setup of the backend checkout (Electron `bootstrap.cjs`, `runBootstrap`).
//!
//! When no checkout can start a backend, the app makes one, as Electron does on first launch:
//!
//! 1. Clone `professorpalmer/marionette` at the commit of this build into the checkout folder
//!    (`~/.marionette/release` by default, the Electron slot).
//! 2. Get uv when it is not on `PATH`: the pinned release, checked against its SHA-256, into
//!    `~/.local/bin`.
//! 3. `uv python install`, `uv venv .venv`, `uv pip install -e .` (the checkout pins
//!    `puppetmaster-ai` in `pyproject.toml`).
//!
//! Differences from Electron:
//! - No renderer build (`npm ci`, `npm run build`): this app draws its own UI. So this app writes
//!   no Electron receipt. The Electron app later finds no receipt and finishes its own install
//!   in the same checkout.
//! - A checkout that exists only moves forward ([`advance`]): the Electron app can share it with
//!   a newer pin, so this app never moves it back.
//! - A checkout with local changes stops the setup. Electron moves the changes of its own
//!   release slot aside; this app does not change files that it did not write.
//! - No portable Node: this app builds no renderer. Portable git on Windows is the same as in
//!   Electron (`ensurePortableGit`): MinGit in `%LOCALAPPDATA%\marionette\tools\git`.
//!
//! A marker in the git folder (`PENDING`) records a setup that has not ended. While it is there,
//! the checkout does not count as ready, so a setup that stopped half way runs again.

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

/// The repository (Electron `DEFAULT_REPO`).
pub const REPO: &str = "https://github.com/professorpalmer/marionette.git";
/// The commit whose backend this build installs: the commit that the app comes from (`build.rs`).
pub const REVISION: &str = env!("MARIONETTE_BACKEND_REVISION");
/// The uv release (Electron `VERSIONS.UV`) and the SHA-256 of each archive.
const UV_VERSION: &str = "0.12.16";
const UV_BUILDS: [(&str, &str, &str); 6] = [
    ("macos-aarch64", "aarch64-apple-darwin", "b6e03fae61704b1aa622f12b792a69483e837b83068e44f4fd34f8a07a8f74a3"),
    ("macos-x86_64", "x86_64-apple-darwin", "a42bcc9ce97eb8b364d7f162233a9c6b8c0ee25388e551d362809795127e0c31"),
    ("linux-aarch64", "aarch64-unknown-linux-gnu", "36d913ee9c647481d64f1a0a0485f85ff2feaee605c341fc22e73398f9212c26"),
    ("linux-x86_64", "x86_64-unknown-linux-gnu", "8e5c6e5523dffc2dcf615bd995554c84c9feb4e577808a3fb8698a639d3f8d9c"),
    ("windows-x86_64", "x86_64-pc-windows-msvc", "f730454bf09019754e5e5abd71a8aa18683cb739cba0d9c720bac2e7c901160f"),
    ("windows-aarch64", "aarch64-pc-windows-msvc", "9977129f89c4036edfcb200d2484755571e51fa74517f02e478c1d7bcc353b2e"),
];
/// MinGit for Windows (Electron `VERSIONS.MINGIT`) and the SHA-256 of each archive.
const MINGIT_VERSION: &str = "2.55.0";
const MINGIT_BUILDS: [(&str, &str, &str); 2] = [
    ("x86_64", "64-bit", "31497e7968196332263459ee319d2524e3ebc5786ab895e2abad34ffdd4f4ebf"),
    ("aarch64", "arm64", "377e283290e2de455cdd5cdbd99653bd911db752a8986d1ad914a5ac2fbd1192"),
];
/// The marker of a setup that has not ended, in the git folder of the checkout.
const PENDING: &str = "marionette-rune-setup.pending";

/// What to check out (Electron `bootstrapTarget`).
#[derive(Debug, PartialEq)]
pub struct Target {
    pub repo: String,
    /// A full commit, or `None` for a branch.
    pub revision: Option<String>,
    pub branch: String,
}

/// The pinned release, or the development target of `MARIONETTE_REPO_URL`, `MARIONETTE_BRANCH`
/// and `MARIONETTE_REVISION`.
pub fn target(env: &HashMap<String, String>) -> Result<Target, String> {
    let get = |k: &str| env.get(k).filter(|v| !v.is_empty()).cloned();
    let (repo, branch, revision) = (get("MARIONETTE_REPO_URL"), get("MARIONETTE_BRANCH"), get("MARIONETTE_REVISION"));
    if repo.is_none() && branch.is_none() && revision.is_none() {
        return Ok(Target { repo: REPO.into(), revision: Some(REVISION.into()), branch: "main".into() });
    }
    if let Some(r) = &revision {
        if r.len() != 40 || !r.chars().all(|c| c.is_ascii_hexdigit()) {
            return Err("MARIONETTE_REVISION must be a full Git commit SHA.".into());
        }
    }
    Ok(Target { repo: repo.unwrap_or_else(|| REPO.into()), revision: revision.map(|r| r.to_ascii_lowercase()), branch: branch.unwrap_or_else(|| "main".into()) })
}

/// Can the checkout at `root` start a backend with `python`?
pub fn ready(root: &Path, python: &Path) -> bool {
    root.join("harness").is_dir() && python.is_file() && !root.join(".git").join(PENDING).exists()
}

/// The value of `PATH` in `env`. Windows names it `Path`, and its names have no case.
pub fn path_var(env: &HashMap<String, String>) -> Option<(&str, &str)> {
    env.iter().find(|(k, _)| k.eq_ignore_ascii_case("PATH")).map(|(k, v)| (k.as_str(), v.as_str()))
}

/// The tools folder of Windows (Electron `toolRoot`): `%LOCALAPPDATA%\marionette\tools`.
fn windows_tools(env: &HashMap<String, String>, home: &Path) -> PathBuf {
    let local = env.iter().find(|(k, _)| k.eq_ignore_ascii_case("LOCALAPPDATA")).map(|(_, v)| PathBuf::from(v));
    local.unwrap_or_else(|| home.join("AppData").join("Local")).join("marionette").join("tools")
}

/// The portable tool folders that exist, for each start (Electron `reinjectPortableTools`):
/// on Windows the MinGit `cmd` folder and `~/.local/bin`.
pub fn portable_dirs(env: &HashMap<String, String>, home: &Path) -> Vec<PathBuf> {
    if !cfg!(windows) {
        return Vec::new();
    }
    let git = windows_tools(env, home).join("git").join("cmd");
    [git, home.join(".local").join("bin")].into_iter().filter(|d| d.is_dir()).collect()
}

/// `base` with `dirs` after it, each one time.
pub fn join_path(base: &str, dirs: &[PathBuf]) -> String {
    let sep = if cfg!(windows) { ';' } else { ':' };
    let mut parts: Vec<String> = base.split(sep).filter(|p| !p.is_empty()).map(str::to_owned).collect();
    for dir in dirs {
        let dir = dir.to_string_lossy().into_owned();
        if !parts.contains(&dir) {
            parts.push(dir);
        }
    }
    parts.join(&sep.to_string())
}

/// The `PATH` for the setup tools (Electron `hydratePath`): the login shell `PATH`, else this
/// process's, then `~/.local/bin`, the Homebrew folders and the portable tools that exist.
pub fn tool_path(base: &str, home: &Path, portable: &[PathBuf]) -> String {
    let mut extra = vec![home.join(".local").join("bin"), PathBuf::from("/opt/homebrew/bin"), PathBuf::from("/usr/local/bin"), PathBuf::from("/opt/local/bin")];
    extra.extend(portable.iter().cloned());
    let extra: Vec<PathBuf> = extra.into_iter().filter(|d| d.is_dir()).collect();
    join_path(base, &extra)
}

/// `UPGRADE_TIMEOUT_MS` (`puppetmaster-runtime.cjs`): the limit of each step of an update at start.
const FETCH_LIMIT: std::time::Duration = std::time::Duration::from_secs(45);
const UPGRADE_LIMIT: std::time::Duration = std::time::Duration::from_secs(180);

/// `program` as a full path from the folders of `path`, or as it is when no folder has it. A bare
/// name with another `PATH` makes Rust `fork` on macOS, and a fork of a process with many threads
/// can crash before the program starts (seen as "git ... failed (signal: 9)"). A full path uses
/// `posix_spawn`.
pub fn full_path(path: &str, program: &str) -> PathBuf {
    if cfg!(windows) || program.contains('/') {
        return program.into();
    }
    path.split(':').filter(|d| d.starts_with('/')).map(|d| Path::new(d).join(program)).find(|p| p.is_file()).unwrap_or_else(|| program.into())
}

/// The tools of one setup run.
struct Run<'a> {
    path: String,
    /// The longest time of one command.
    limit: Option<std::time::Duration>,
    home: &'a Path,
    progress: &'a dyn Fn(&str, u8),
}

impl Run<'_> {
    fn command(&self, program: &str) -> Command {
        let mut cmd = Command::new(full_path(&self.path, program));
        cmd.env("PATH", &self.path).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
        #[cfg(windows)]
        std::os::windows::process::CommandExt::creation_flags(&mut cmd, 0x0800_0000);
        cmd
    }

    /// Runs `program args` in `dir` and gives its output, or the error with the end of its
    /// output (Electron `runAsync`).
    fn run(&self, dir: Option<&Path>, program: &str, args: &[&str]) -> Result<String, String> {
        let mut cmd = self.command(program);
        cmd.args(args);
        if let Some(dir) = dir {
            cmd.current_dir(dir);
        }
        let out = match self.limit {
            None => cmd.output(),
            // A fetch of one commit is small: a network that stalls must not hold the start long.
            Some(limit) => output_within(cmd, if program == "git" { limit.min(FETCH_LIMIT) } else { limit }),
        }
        .map_err(|e| format!("could not run {program}: {e}"))?;
        if out.status.success() {
            return Ok(String::from_utf8_lossy(&out.stdout).trim().to_owned());
        }
        let text = String::from_utf8_lossy(if out.stderr.is_empty() { &out.stdout } else { &out.stderr }).trim().to_owned();
        let cut: String = text.chars().take(500).collect();
        Err(format!("{program} {} failed ({}){}", args.join(" "), out.status, if cut.is_empty() { String::new() } else { format!(": {cut}") }))
    }

    fn git(&self, dir: &Path, args: &[&str]) -> Result<String, String> {
        let mut all = vec!["-C", dir.to_str().ok_or("the checkout path is not UTF-8")?];
        all.extend_from_slice(args);
        self.run(None, "git", &all)
    }

    fn found(&self, program: &str) -> bool {
        let probe = if cfg!(windows) { "where" } else { "which" };
        self.command(probe).arg(program).status().is_ok_and(|s| s.success())
    }

    fn say(&self, message: &str, pct: u8) {
        (self.progress)(message, pct);
    }
}

/// Makes the checkout at `root` ready to start a backend. `env` gives the overrides and `PATH`;
/// `progress` gets each step (Electron `onProgress(message, pct)`).
pub fn run(root: &Path, env: &HashMap<String, String>, home: &Path, progress: &dyn Fn(&str, u8)) -> Result<(), String> {
    let target = target(env)?;
    let base = path_var(env).map_or("", |(_, v)| v);
    let mut r = Run { path: tool_path(base, home, &portable_dirs(env, home)), home, progress, limit: None };
    r.say("Checking prerequisites...", 5);
    if !r.found("git") {
        if !cfg!(windows) {
            return Err("'git' is required but not on PATH. Install git and relaunch.".into());
        }
        let cmd = portable_git(&r, &windows_tools(env, home))?;
        r.path = join_path(&r.path, &[cmd]);
        if !r.found("git") {
            return Err("Portable git install failed.".into());
        }
    }
    checkout(&r, root, &target)?;
    let marker = root.join(".git").join(PENDING);
    std::fs::write(&marker, "").map_err(|e| format!("could not write {}: {e}", marker.display()))?;
    let uv = uv(&r)?;
    let uv = uv.to_str().ok_or("the uv path is not UTF-8")?;
    r.say("Provisioning Python via uv...", 45);
    r.run(Some(root), uv, &["python", "install"])?;
    if venv_needed(root)? {
        r.run(Some(root), uv, &["venv", ".venv"])?;
    }
    let python = crate::launch::venv_python(root);
    r.say("Installing Marionette + Puppetmaster...", 55);
    r.run(Some(root), uv, &["pip", "install", "--python", ".venv", "-e", "."])?;
    // Electron also installs this spec; the checkout's own pin is the default.
    if let Some(spec) = env.get("MARIONETTE_PUPPETMASTER_SPEC").filter(|s| !s.is_empty()) {
        r.run(Some(root), uv, &["pip", "install", "--python", ".venv", spec])?;
    }
    if !python.is_file() || !root.join("harness").is_dir() {
        return Err("Setup finished but install validation failed.".into());
    }
    std::fs::remove_file(&marker).map_err(|e| format!("could not remove {}: {e}", marker.display()))?;
    r.say("Setup complete.", 100);
    Ok(())
}

/// Clones the target into `root`, or checks the checkout that is there (Electron
/// `cloneOrUpdate`). A checkout with the backend source keeps its revision.
fn checkout(r: &Run, root: &Path, target: &Target) -> Result<(), String> {
    if root.join(".git").exists() {
        let origin = r.git(root, &["remote", "get-url", "origin"])?;
        if origin != target.repo {
            return Err(format!("Checkout origin differs from {}. Preserve {} and choose a separate checkout or an explicit MARIONETTE_REPO_URL override.", target.repo, root.display()));
        }
        if root.join("harness").is_dir() {
            return Ok(());
        }
        if !r.git(root, &["status", "--porcelain", "--untracked-files=all"])?.is_empty() {
            return Err(format!("Local changes in {}. Commit or move your changes before relaunching; setup will not reset or discard them.", root.display()));
        }
    } else {
        if std::fs::read_dir(root).is_ok_and(|mut d| d.next().is_some()) {
            return Err(format!("Checkout directory {} is not empty. Move it aside or choose a separate checkout; setup will not discard files.", root.display()));
        }
        r.say(&format!("Preparing checkout from {}...", target.repo), 30);
        if let Some(parent) = root.parent() {
            std::fs::create_dir_all(parent).map_err(|e| format!("could not make {}: {e}", parent.display()))?;
        }
        r.run(None, "git", &["init", root.to_str().ok_or("the checkout path is not UTF-8")?])?;
        r.git(root, &["remote", "add", "origin", &target.repo])?;
    }
    let want = target.revision.as_deref().unwrap_or(&target.branch);
    r.say(&format!("Preparing source ({want})..."), 32);
    r.git(root, &["fetch", "--no-tags", "origin", want])?;
    let got = r.git(root, &["rev-parse", "FETCH_HEAD^{commit}"])?;
    if target.revision.as_ref().is_some_and(|rev| *rev != got) {
        return Err("Fetched source does not match the requested commit.".into());
    }
    r.git(root, &["checkout", "--detach", &got])?;
    Ok(())
}

/// Brings a ready checkout to this build's release (Electron `runBootstrap` after an update, and
/// `ensurePuppetmasterParity`): a checkout that is older moves to [`REVISION`], and an older
/// Puppetmaster in the venv moves to the pin of the checkout. A checkout with local changes, from
/// another origin, or on a commit that the release does not hold stays as it is. With no network
/// the backend starts as it is. When an install step fails, the old revision comes back.
/// Gives the error of a move that failed.
pub fn advance(root: &Path, env: &HashMap<String, String>, home: &Path, progress: &dyn Fn(&str, u8)) -> Result<(), String> {
    let target = target(env)?;
    let base = path_var(env).map_or("", |(_, v)| v);
    let r = Run { path: tool_path(base, home, &portable_dirs(env, home)), home, progress, limit: Some(UPGRADE_LIMIT) };
    // `planPuppetmasterUpgrade` leaves a Puppetmaster that the user chose: a spec in the
    // environment or an editable install. It goes back in after a move of the checkout.
    let own: Vec<String> = match env.get("MARIONETTE_PUPPETMASTER_SPEC").filter(|s| !s.trim().is_empty()) {
        Some(spec) => vec![spec.trim().to_owned()],
        None => editable_puppetmaster(root).map(|path| vec!["-e".into(), path]).unwrap_or_default(),
    };
    let from = move_forward(&r, root, &target);
    if from.is_none() && (!own.is_empty() || !puppetmaster_older(root)) {
        return Ok(());
    }
    let install = || -> Result<(), String> {
        let uv = uv(&r)?;
        let uv = uv.to_str().ok_or("the uv path is not UTF-8")?;
        r.say("Installing Marionette + Puppetmaster...", 55);
        r.run(Some(root), uv, &["pip", "install", "--python", ".venv", "-e", "."])?;
        if !own.is_empty() {
            let mut args = vec!["pip", "install", "--python", ".venv"];
            args.extend(own.iter().map(String::as_str));
            r.run(Some(root), uv, &args)?;
        }
        r.say("Setup complete.", 100);
        Ok(())
    };
    install().map_err(|e| {
        if let Some(old) = &from {
            let _ = r.git(root, &["checkout", "--detach", old]);
        }
        e
    })
}

/// Moves the checkout to the pinned commit when that commit holds the current one. Gives the
/// commit before the move, or none when it did not move.
fn move_forward(r: &Run, root: &Path, target: &Target) -> Option<String> {
    let want = target.revision.as_deref()?;
    let head = r.git(root, &["rev-parse", "HEAD"]).ok()?;
    if head == want || r.git(root, &["remote", "get-url", "origin"]).ok()? != target.repo {
        return None;
    }
    if !r.git(root, &["status", "--porcelain", "--untracked-files=no"]).ok()?.is_empty() {
        return None;
    }
    if r.git(root, &["cat-file", "-e", &format!("{want}^{{commit}}")]).is_err() {
        r.say("Updating Marionette...", 20);
        r.git(root, &["fetch", "--no-tags", "origin", want]).ok()?;
    }
    // The installers of a release come from the merge commit of its pull request: another commit
    // than the release on `main`, with the same files. A move between the two does nothing, and
    // the Electron app would move it back.
    let tree = |rev: &str| r.git(root, &["rev-parse", &format!("{rev}^{{tree}}")]).ok();
    if tree("HEAD").is_some_and(|t| Some(t) == tree(want)) {
        return None;
    }
    // Such a merge commit is not in `main`, but its parents are.
    let held = |rev: &str| r.git(root, &["merge-base", "--is-ancestor", rev, want]).is_ok();
    let parents = r.git(root, &["rev-list", "--parents", "-n", "1", "HEAD"]).ok()?;
    let parents: Vec<&str> = parents.split_whitespace().skip(1).collect();
    if !held("HEAD") && !(parents.len() > 1 && parents.iter().all(|p| held(p))) {
        return None;
    }
    r.say(&format!("Preparing source ({want})..."), 32);
    r.git(root, &["checkout", "--detach", want]).ok()?;
    Some(head)
}

/// The `site-packages` folders of the venv.
fn site_packages(root: &Path) -> Vec<PathBuf> {
    let venv = root.join(".venv");
    if cfg!(windows) {
        vec![venv.join("Lib").join("site-packages")]
    } else {
        std::fs::read_dir(venv.join("lib")).into_iter().flatten().flatten().map(|e| e.path().join("site-packages")).collect()
    }
}

/// The source folder of an editable Puppetmaster (PEP 610 `direct_url.json`).
fn editable_puppetmaster(root: &Path) -> Option<String> {
    let dirs = site_packages(root).into_iter().filter_map(|d| std::fs::read_dir(d).ok()).flatten().flatten();
    let info = dirs.map(|e| e.path()).find(|p| p.file_name().is_some_and(|n| n.to_string_lossy().starts_with("puppetmaster_ai-")) && p.extension().is_some_and(|x| x == "dist-info"))?;
    let v: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(info.join("direct_url.json")).ok()?).ok()?;
    if v["dir_info"]["editable"] != true {
        return None;
    }
    let url = v["url"].as_str()?;
    // `uv pip install -e` takes the `file:` URL as it is.
    url.starts_with("file:").then(|| url.to_owned())
}

/// Runs `cmd` for at most `limit` and gives its output. After that, the process is killed: a
/// stalled network must not hold the start of the app.
fn output_within(mut cmd: std::process::Command, limit: std::time::Duration) -> std::io::Result<std::process::Output> {
    use std::io::Read;
    use std::process::Stdio;
    let mut child = cmd.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn()?;
    fn drain(pipe: Option<impl Read + Send + 'static>) -> std::sync::mpsc::Receiver<Vec<u8>> {
        let (tx, rx) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            let mut buf = Vec::new();
            if let Some(mut p) = pipe {
                let _ = p.read_to_end(&mut buf);
            }
            let _ = tx.send(buf);
        });
        rx
    }
    let (out, err) = (drain(child.stdout.take()), drain(child.stderr.take()));
    let end = std::time::Instant::now() + limit;
    let status = loop {
        if let Some(status) = child.try_wait()? {
            break status;
        }
        if std::time::Instant::now() >= end {
            let _ = child.kill();
            let _ = child.wait();
            return Err(std::io::Error::new(std::io::ErrorKind::TimedOut, format!("no result after {} s", limit.as_secs())));
        }
        std::thread::sleep(std::time::Duration::from_millis(50));
    };
    // A grandchild can hold the pipes open after the end of the child.
    let text = |rx: std::sync::mpsc::Receiver<Vec<u8>>| rx.recv_timeout(std::time::Duration::from_secs(2)).unwrap_or_default();
    Ok(std::process::Output { status, stdout: text(out), stderr: text(err) })
}

/// Is the Puppetmaster of the venv older than the pin in `pyproject.toml`? A pin or an install
/// that cannot be read gives false: the backend then says itself what is wrong.
fn puppetmaster_older(root: &Path) -> bool {
    let Some(pin) = std::fs::read_to_string(root.join("pyproject.toml")).ok().and_then(|t| puppetmaster_pin(&t)) else { return false };
    let packages = site_packages(root);
    let installed = packages
        .iter()
        .filter_map(|d| std::fs::read_dir(d).ok())
        .flatten()
        .flatten()
        .filter_map(|e| e.file_name().to_str().and_then(|n| n.strip_prefix("puppetmaster_ai-")).and_then(|n| n.strip_suffix(".dist-info")).and_then(version))
        .max();
    installed.is_some_and(|v| v < pin)
}

/// The version of `"puppetmaster-ai==1.56.3"` in the project file.
fn puppetmaster_pin(project: &str) -> Option<Vec<u32>> {
    let (_, rest) = project.split_once("puppetmaster-ai==")?;
    version(rest.split(['"', '\'', ' ', ',', ';']).next()?)
}

fn version(text: &str) -> Option<Vec<u32>> {
    text.split('.').map(|n| n.parse().ok()).collect()
}

/// The uv to run: the one on `PATH`, else the pinned release in `~/.local/bin` (Electron
/// `ensureUv`).
fn uv(r: &Run) -> Result<PathBuf, String> {
    if r.found("uv") {
        return Ok(PathBuf::from("uv"));
    }
    let exe = if cfg!(windows) { "uv.exe" } else { "uv" };
    let bin = r.home.join(".local").join("bin");
    if bin.join(exe).is_file() {
        return Ok(bin.join(exe));
    }
    let key = format!("{}-{}", std::env::consts::OS, std::env::consts::ARCH);
    let (_, triple, sha) = UV_BUILDS.iter().find(|(k, _, _)| *k == key).ok_or_else(|| format!("no pinned uv build for {key}"))?;
    let ext = if cfg!(windows) { "zip" } else { "tar.gz" };
    let url = format!("https://github.com/astral-sh/uv/releases/download/{UV_VERSION}/uv-{triple}.{ext}");
    // Electron says 20 here, after the checkout at 32: the bar went back.
    r.say(&format!("Downloading uv {UV_VERSION} ({triple})..."), 40);
    let tmp = std::env::temp_dir().join(format!("marionette-uv-{}", crate::sends::new_key()));
    private_dir(&tmp).map_err(|e| format!("could not make {}: {e}", tmp.display()))?;
    let result = (|| {
        let archive = tmp.join(format!("uv.{ext}"));
        let archive_s = archive.to_str().ok_or("temp path is not UTF-8")?;
        // A new Ubuntu desktop has no curl. The SHA-256 below checks the file of both programs.
        if cfg!(target_os = "linux") && !r.found("curl") && r.found("wget") {
            r.run(None, "wget", &["--no-verbose", "--tries=1", "--timeout=30", "--max-redirect=5", "-O", archive_s, "--", &url])?;
        } else {
            r.run(None, "curl", &["-fsSL", "--proto", "=https", "--proto-redir", "=https", "--max-time", "300", "-o", archive_s, &url])?;
        }
        let got = file_sha256(&archive)?;
        if !got.eq_ignore_ascii_case(sha) {
            return Err(format!("checksum mismatch for uv-{triple}.{ext}"));
        }
        // `tar` reads both forms (bsdtar on macOS and Windows).
        r.run(None, &tar(), &["-xf", archive_s, "-C", tmp.to_str().ok_or("temp path is not UTF-8")?])?;
        std::fs::create_dir_all(&bin).map_err(|e| e.to_string())?;
        let found = find(&tmp, exe).ok_or_else(|| format!("{exe} not found inside the verified uv archive"))?;
        std::fs::copy(&found, bin.join(exe)).map_err(|e| e.to_string())?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            std::fs::set_permissions(bin.join(exe), std::fs::Permissions::from_mode(0o755)).map_err(|e| e.to_string())?;
        }
        Ok(bin.join(exe))
    })();
    let _ = std::fs::remove_dir_all(&tmp);
    result
}

/// The `tar` to run. On Windows it is the one of the system: a GNU tar on `PATH` reads no zip.
fn tar() -> String {
    if !cfg!(windows) {
        return "tar".into();
    }
    let root = std::env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".into());
    format!(r"{root}\System32\tar.exe")
}

/// Makes the new folder `path` for this user only. It fails when the folder exists: another user can
/// have made it in a shared `/tmp`.
fn private_dir(path: &Path) -> std::io::Result<()> {
    #[cfg_attr(not(unix), allow(unused_mut))]
    let mut dir = std::fs::DirBuilder::new();
    #[cfg(unix)]
    std::os::unix::fs::DirBuilderExt::mode(&mut dir, 0o700);
    dir.create(path)
}

/// The SHA-256 of the file at `path`, in hex.
fn file_sha256(path: &Path) -> Result<String, String> {
    use sha2::Digest;
    let bytes = std::fs::read(path).map_err(|e| format!("{}: {e}", path.display()))?;
    Ok(sha2::Sha256::digest(&bytes).iter().map(|b| format!("{b:02x}")).collect())
}

/// MinGit in `tools\\git` (Electron `ensurePortableGit`). Gives its `cmd` folder.
fn portable_git(r: &Run, tools: &Path) -> Result<PathBuf, String> {
    let arch = if std::env::consts::ARCH == "aarch64" { "aarch64" } else { "x86_64" };
    let (_, suffix, sha) = MINGIT_BUILDS.iter().find(|(a, _, _)| *a == arch).expect("both arches are listed");
    let name = format!("MinGit-{MINGIT_VERSION}-{suffix}.zip");
    let url = format!("https://github.com/git-for-windows/git/releases/download/v{MINGIT_VERSION}.windows.1/{name}");
    r.say(&format!("Downloading portable git {MINGIT_VERSION}..."), 10);
    let dir = tools.join("git");
    std::fs::create_dir_all(tools).map_err(|e| format!("could not make {}: {e}", tools.display()))?;
    let archive = tools.join(&name);
    let archive_s = archive.to_str().ok_or("the tools path is not UTF-8")?;
    let result = (|| {
        r.run(None, "curl", &["-fsSL", "--proto", "=https", "--proto-redir", "=https", "--max-time", "600", "-o", archive_s, &url])?;
        if !file_sha256(&archive)?.eq_ignore_ascii_case(sha) {
            return Err(format!("checksum mismatch for {name}"));
        }
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
        r.run(None, &tar(), &["-xf", archive_s, "-C", dir.to_str().ok_or("the tools path is not UTF-8")?])?;
        Ok(dir.join("cmd"))
    })();
    let _ = std::fs::remove_file(&archive);
    result
}

/// The first file named `name` under `root`.
fn find(root: &Path, name: &str) -> Option<PathBuf> {
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        for entry in std::fs::read_dir(&dir).ok()?.flatten() {
            let path = entry.path();
            if path.is_dir() {
                stack.push(path);
            } else if entry.file_name() == name {
                return Some(path);
            }
        }
    }
    None
}

/// True when `uv venv .venv` must run. A .venv without its interpreter (an interrupted install)
/// is removed first: `uv pip install --python .venv` fails on it, and so does each later retry
/// (Electron `provisionPython`).
fn venv_needed(root: &Path) -> Result<bool, String> {
    if crate::launch::venv_python(root).is_file() {
        return Ok(false);
    }
    match std::fs::remove_dir_all(root.join(".venv")) {
        Err(e) if e.kind() != std::io::ErrorKind::NotFound => Err(format!("could not remove the broken .venv: {e}")),
        _ => Ok(true),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(unix)]
    #[test]
    fn a_command_that_stalls_ends_at_its_limit() {
        let start = std::time::Instant::now();
        let mut slow = std::process::Command::new("/bin/sleep");
        slow.arg("30");
        let e = output_within(slow, std::time::Duration::from_millis(200)).unwrap_err();
        assert_eq!(e.kind(), std::io::ErrorKind::TimedOut);
        assert!(start.elapsed() < std::time::Duration::from_secs(10));
        let mut quick = std::process::Command::new("/bin/echo");
        quick.arg("hi");
        assert_eq!(output_within(quick, std::time::Duration::from_secs(20)).unwrap().stdout, b"hi\n");
    }

    #[cfg(unix)]
    #[test]
    fn a_download_folder_is_new_and_private() {
        use std::os::unix::fs::PermissionsExt;
        let dir = std::env::temp_dir().join(format!("mn-setup-private-{}", std::process::id()));
        private_dir(&dir).unwrap();
        assert_eq!(std::fs::metadata(&dir).unwrap().permissions().mode() & 0o777, 0o700);
        assert!(private_dir(&dir).is_err());
        std::fs::remove_dir(&dir).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn a_tool_runs_by_its_full_path() {
        assert_eq!(full_path("/nowhere:/bin", "sh"), PathBuf::from("/bin/sh"));
        assert_eq!(full_path("relative:/bin", "no-such-tool"), PathBuf::from("no-such-tool"));
        assert_eq!(full_path("/bin", "/opt/x/uv"), PathBuf::from("/opt/x/uv"));
    }

    #[cfg(unix)]
    #[test]
    fn an_editable_puppetmaster_is_found() {
        let root = std::env::temp_dir().join(format!("mn-editable-{}", std::process::id()));
        let info = root.join(".venv/lib/python3.11/site-packages/puppetmaster_ai-1.2.3.dist-info");
        std::fs::create_dir_all(&info).unwrap();
        assert_eq!(editable_puppetmaster(&root), None);
        std::fs::write(info.join("direct_url.json"), r#"{"url": "file:///Users/dev/pm", "dir_info": {}}"#).unwrap();
        assert_eq!(editable_puppetmaster(&root), None);
        std::fs::write(info.join("direct_url.json"), r#"{"url": "file:///Users/dev/pm", "dir_info": {"editable": true}}"#).unwrap();
        assert_eq!(editable_puppetmaster(&root).as_deref(), Some("file:///Users/dev/pm"));
        std::fs::remove_dir_all(&root).unwrap();
    }

    /// A .venv with its interpreter stays. One without it goes, so `uv venv` makes it again.
    #[test]
    fn a_venv_without_its_interpreter_is_made_again() {
        let dir = std::env::temp_dir().join(format!("mn-setup-venv-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join(".venv").join("lib")).unwrap();
        assert!(venv_needed(&dir).unwrap());
        assert!(!dir.join(".venv").exists(), "the broken .venv stays");
        assert!(venv_needed(&dir).unwrap(), "no .venv at all");
        let py = crate::launch::venv_python(&dir);
        std::fs::create_dir_all(py.parent().unwrap()).unwrap();
        std::fs::write(&py, "").unwrap();
        assert!(!venv_needed(&dir).unwrap());
        assert!(py.is_file());
        let _ = std::fs::remove_dir_all(&dir);
    }

    fn map(pairs: &[(&str, &str)]) -> HashMap<String, String> {
        pairs.iter().map(|(k, v)| ((*k).into(), (*v).into())).collect()
    }

    #[test]
    fn target_is_the_commit_of_the_build_unless_overridden() {
        assert!(REVISION.len() == 40 && REVISION.chars().all(|c| c.is_ascii_hexdigit()), "{REVISION}");
        let t = target(&HashMap::new()).unwrap();
        assert_eq!((t.repo.as_str(), t.revision.as_deref()), (REPO, Some(REVISION)));
        let t = target(&map(&[("MARIONETTE_BRANCH", "dev")])).unwrap();
        assert_eq!((t.revision, t.branch.as_str()), (None, "dev"));
        let sha = "ABCDEF0123456789ABCDEF0123456789ABCDEF01";
        assert_eq!(target(&map(&[("MARIONETTE_REVISION", sha)])).unwrap().revision.as_deref(), Some(sha.to_ascii_lowercase().as_str()));
        assert!(target(&map(&[("MARIONETTE_REVISION", "abc")])).is_err());
    }

    #[test]
    fn a_pending_marker_makes_the_checkout_not_ready() {
        let dir = std::env::temp_dir().join(format!("mn-setup-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("harness")).unwrap();
        std::fs::create_dir_all(dir.join(".git")).unwrap();
        let py = dir.join("python");
        assert!(!ready(&dir, &py));
        std::fs::write(&py, "").unwrap();
        assert!(ready(&dir, &py));
        std::fs::write(dir.join(".git").join(PENDING), "").unwrap();
        assert!(!ready(&dir, &py));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn an_older_puppetmaster_is_found() {
        assert_eq!(puppetmaster_pin("dependencies = [\n  \"puppetmaster-ai==1.56.3\",\n]"), Some(vec![1, 56, 3]));
        assert_eq!(puppetmaster_pin("dependencies = []"), None);
        let dir = std::env::temp_dir().join(format!("mn-setup-pm-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let packages = if cfg!(windows) { dir.join(".venv").join("Lib").join("site-packages") } else { dir.join(".venv").join("lib").join("python3.12").join("site-packages") };
        std::fs::create_dir_all(packages.join("puppetmaster_ai-1.9.0.dist-info")).unwrap();
        let pin = |v: &str| std::fs::write(dir.join("pyproject.toml"), format!("\"puppetmaster-ai=={v}\"")).unwrap();
        pin("1.10.0");
        assert!(puppetmaster_older(&dir));
        pin("1.9.0");
        assert!(!puppetmaster_older(&dir));
        pin("1.8.9");
        assert!(!puppetmaster_older(&dir));
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// Only an older, clean checkout of the same origin moves, and never back.
    #[test]
    fn a_checkout_moves_forward_only() {
        let dir = std::env::temp_dir().join(format!("mn-setup-move-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let path = std::env::var("PATH").unwrap_or_default();
        let r = Run { path, home: &dir, progress: &|_, _| {}, limit: None };
        let commit = |text: &str| {
            std::fs::write(dir.join("a.txt"), text).unwrap();
            r.git(&dir, &["add", "a.txt"]).unwrap();
            r.git(&dir, &["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", "commit", "-q", "-m", text]).unwrap();
            r.git(&dir, &["rev-parse", "HEAD"]).unwrap()
        };
        r.git(&dir, &["init", "-q"]).unwrap();
        r.git(&dir, &["remote", "add", "origin", REPO]).unwrap();
        let (one, two) = (commit("one"), commit("two"));
        let to = |rev: &str| Target { repo: REPO.into(), revision: Some(rev.into()), branch: "main".into() };
        // The checkout is newer than the pin.
        assert_eq!(move_forward(&r, &dir, &to(&one)), None);
        assert_eq!(move_forward(&r, &dir, &to(&two)), None);
        r.git(&dir, &["checkout", "-q", "--detach", &one]).unwrap();
        std::fs::write(dir.join("a.txt"), "mine").unwrap();
        assert_eq!(move_forward(&r, &dir, &to(&two)), None, "local changes stay");
        r.git(&dir, &["checkout", "-q", "--", "a.txt"]).unwrap();
        assert_eq!(move_forward(&r, &dir, &Target { repo: "https://example.com/other.git".into(), ..to(&two) }), None);
        assert_eq!(move_forward(&r, &dir, &to(&two)), Some(one.clone()));
        assert_eq!(r.git(&dir, &["rev-parse", "HEAD"]).unwrap(), two);
        // A pull request merge: the same files as the release, then an older release.
        let user = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"];
        let merge = |tree: &str| {
            let mut args = user.to_vec();
            let tree = format!("{tree}^{{tree}}");
            args.extend(["commit-tree", &tree, "-p", &one, "-p", &two, "-m", "pr"]);
            r.git(&dir, &args).unwrap()
        };
        let (same, other) = (merge(&two), merge(&one));
        r.git(&dir, &["checkout", "-q", "--detach", &same]).unwrap();
        assert_eq!(move_forward(&r, &dir, &to(&two)), None, "the same files");
        r.git(&dir, &["checkout", "-q", "--detach", &other]).unwrap();
        assert_eq!(move_forward(&r, &dir, &to(&two)), Some(other));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn the_file_hash_is_sha256() {
        let f = std::env::temp_dir().join(format!("mn-setup-sha-{}", std::process::id()));
        std::fs::write(&f, "abc").unwrap();
        assert_eq!(file_sha256(&f).unwrap(), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
        let _ = std::fs::remove_file(&f);
    }

    #[test]
    fn path_var_has_no_case_and_join_adds_each_folder_one_time() {
        let env = map(&[("Path", "a")]);
        assert_eq!(path_var(&env), Some(("Path", "a")));
        let sep = if cfg!(windows) { ";" } else { ":" };
        let joined = join_path(&format!("a{sep}b"), &[PathBuf::from("b"), PathBuf::from("c")]);
        assert_eq!(joined, format!("a{sep}b{sep}c"));
    }

    #[test]
    fn each_uv_build_has_a_full_hash() {
        for (_, _, sha) in UV_BUILDS.iter().chain(MINGIT_BUILDS.iter()) {
            assert_eq!(sha.len(), 64);
            assert!(sha.chars().all(|c| c.is_ascii_hexdigit()));
        }
    }
}
