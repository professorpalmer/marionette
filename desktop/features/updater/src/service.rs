// Ported from anomalyco/opencode-rune `features/updater/src/service.rs` and `engine.rs`
// (rev 11c2b78), macOS parts only, and changed for Marionette: one flat feed, zip packages, no
// install on quit, no stored receipts.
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

//! The update service: check the feed, download and verify the update, stage it, and swap it in.
//!
//! The steps of a download, in this order. A step that fails stops the update and removes the
//! stage folder:
//!
//! 1. The size of the file is the `size` of the feed.
//! 2. The SHA-256 of the file is the `sha256` of the feed.
//! 3. The zip unpacks to exactly one `.app`.
//! 4. The app has the bundle id of the running app and the version of the feed.
//! 5. `codesign --verify --deep --strict` accepts the app.
//! 6. The signing team is the team of the running app (`policy::accept_team`).
//!
//! The install checks steps 4 to 6 again on the staged app, then swaps the bundle.
//!
//! The calls block. Run them off the UI thread. One call runs at a time. A check during a download
//! does not wait: it gives the release of that download.

use std::path::{Path, PathBuf};
use std::sync::Mutex;

use crate::feed::{self, Feed, Source};
use crate::info::{self, BundleInfo};
use crate::machine::{Event, State};
use crate::platform;
use crate::policy::{self, Trust};

/// What the service works on.
#[derive(Clone, Debug)]
pub struct Config {
    /// The running app.
    pub running: BundleInfo,
    pub feed: Source,
    /// The folder for downloads and stages.
    pub updates: PathBuf,
    /// Open the app again after the install.
    pub relaunch: bool,
}

struct Staged {
    dir: PathBuf,
    app: PathBuf,
    sha256: String,
}

struct Inner {
    state: State,
    /// Grows by one at each change of `state`.
    seq: u64,
    found: Option<Feed>,
    staged: Option<Staged>,
}

/// The update service of the app.
pub struct Service {
    cfg: Config,
    trust: Trust,
    inner: Mutex<Inner>,
    /// One check, download or install at a time.
    work: Mutex<()>,
}

/// The error of `stage` and `install` when there is no update.
pub const NO_UPDATE: &str = "No update to install.";

impl Service {
    /// The service of the running process. `Err` is the reason that the updater is off.
    pub fn from_env() -> Result<Service, String> {
        let running = platform::running()?;
        let feed = feed::configured().transpose()?;
        // The trust rules first: a bare binary or a missing feed stops here.
        policy::decide(running.as_ref(), feed.as_ref())?;
        let (Some(running), Some(feed)) = (running, feed) else { unreachable!("decide checks both") };
        let updates = platform::updates_dir().ok_or("the home folder is not known")?;
        Service::new(Config { running, feed, updates, relaunch: true })
    }

    /// A service for `cfg`. `Err` is the reason that the trust rules turn it off.
    pub fn new(cfg: Config) -> Result<Service, String> {
        let trust = policy::decide(Some(&cfg.running), Some(&cfg.feed))?;
        if trust == Trust::TestAdHoc {
            eprintln!("updater: test mode: feed {:?}, ad-hoc signatures are accepted", cfg.feed);
        }
        info::sweep_old_stages(&cfg.updates);
        Ok(Service { cfg, trust, inner: Mutex::new(Inner { state: State::Idle, seq: 0, found: None, staged: None }), work: Mutex::new(()) })
    }

    pub fn running(&self) -> &BundleInfo {
        &self.cfg.running
    }

    pub fn trust(&self) -> &Trust {
        &self.trust
    }

    /// The state and its change count.
    pub fn state(&self) -> (u64, State) {
        let g = self.lock();
        (g.seq, g.state.clone())
    }

    /// The release that the last check found.
    pub fn found(&self) -> Option<Feed> {
        self.lock().found.clone()
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, Inner> {
        self.inner.lock().unwrap_or_else(|p| p.into_inner())
    }

    fn fire(&self, ev: Event) {
        let mut g = self.lock();
        // A download that stalls gives the same progress again: no new state.
        if let Some(next) = g.state.next(&ev).filter(|n| *n != g.state) {
            g.state = next;
            g.seq += 1;
        }
    }

    fn fail(&self, why: &str) {
        eprintln!("updater: {why}");
        self.fire(Event::Fail(why.to_owned()));
    }

    /// Reads the feed. `Some` is a newer release than the running app.
    pub fn check(&self) -> Result<Option<Feed>, String> {
        {
            let g = self.lock();
            if matches!(g.state, State::Downloading { .. }) {
                return Ok(g.found.clone());
            }
        }
        let _work = self.work.lock().unwrap_or_else(|p| p.into_inner());
        self.check_now()
    }

    /// [`Service::check`], with the work lock held.
    fn check_now(&self) -> Result<Option<Feed>, String> {
        if matches!(self.lock().state, State::Ready { .. } | State::Installing { .. }) {
            return Ok(self.found());
        }
        self.fire(Event::Check);
        let res = self.cfg.feed.read_text().and_then(|t| feed::parse(&t));
        match res {
            Ok(f) if feed::is_newer(&f.version, &self.cfg.running.version) => {
                self.lock().found = Some(f.clone());
                self.fire(Event::Found { version: f.version.clone(), notes: f.notes.clone() });
                Ok(Some(f))
            }
            Ok(_) => {
                self.lock().found = None;
                self.fire(Event::NoUpdate);
                Ok(None)
            }
            Err(e) => {
                self.fail(&e);
                Err(e)
            }
        }
    }

    /// Downloads, verifies and stages the release that the last check found. After an error it is
    /// a retry: the same release again, or a new check when no release is known.
    pub fn stage(&self) -> Result<(), String> {
        let _work = self.work.lock().unwrap_or_else(|p| p.into_inner());
        let found = {
            let g = self.lock();
            match (&g.state, &g.found) {
                (State::Ready { .. }, _) => return Ok(()),
                (State::Available { .. } | State::Error(_), Some(f)) => Some(f.clone()),
                (State::Error(_), None) => None,
                _ => return Err(NO_UPDATE.into()),
            }
        };
        let found = match found {
            Some(f) => f,
            None => self.check_now()?.ok_or(NO_UPDATE)?,
        };
        // Leaves the error state. In the other states it changes nothing.
        self.fire(Event::Found { version: found.version.clone(), notes: found.notes.clone() });
        self.fire(Event::Download);
        let dir = self.cfg.updates.join(format!("stage-{}-{}", std::process::id(), info::next_seq()));
        match self.stage_into(&found, &dir) {
            Ok(app) => {
                self.lock().staged = Some(Staged { dir, app, sha256: found.sha256.clone() });
                self.fire(Event::Staged);
                Ok(())
            }
            Err(e) => {
                std::fs::remove_dir_all(&dir).ok();
                self.fail(&e);
                Err(e)
            }
        }
    }

    fn stage_into(&self, found: &Feed, dir: &Path) -> Result<PathBuf, String> {
        std::fs::create_dir_all(dir).map_err(|e| format!("could not make {}: {e}", dir.display()))?;
        let package = self.cfg.feed.join(&found.url)?;
        let archive = dir.join("package");
        package.download(&archive, found.size, &|done, total| self.fire(Event::Progress { done, total }))?;
        check_size(&archive, found.size)?;
        check_sha256(&archive, &found.sha256)?;
        let app = platform::prepare(&archive, dir)?;
        platform::verify(&app, &self.cfg.running, &found.version, &self.trust, &found.sha256)?;
        Ok(app)
    }

    /// Checks the staged update again, swaps it in place of the running app, and starts the
    /// relaunch helper. The caller then quits the app.
    pub fn install(&self) -> Result<(), String> {
        let _work = self.work.lock().unwrap_or_else(|p| p.into_inner());
        let (staged, version) = {
            let mut g = self.lock();
            let version = match &g.state {
                State::Ready { version } => version.clone(),
                _ => return Err(NO_UPDATE.into()),
            };
            (g.staged.take().ok_or(NO_UPDATE)?, version)
        };
        self.fire(Event::Install);
        let running = &self.cfg.running;
        let res = platform::verify(&staged.app, running, &version, &self.trust, &staged.sha256).and_then(|()| platform::install(&staged.app, running, self.cfg.relaunch));
        if res.is_err() || !platform::KEEPS_STAGE {
            std::fs::remove_dir_all(&staged.dir).ok();
        }
        if let Err(e) = res {
            self.fail(&e);
            return Err(e);
        }
        if self.cfg.relaunch {
            // Test mode opens the app in the background, so a test run does not take the focus.
            // The new app is in place. With no helper, the user starts it: the app quits all the same.
            if let Err(e) = platform::relaunch(running, self.trust == Trust::TestAdHoc) {
                eprintln!("marionette: the update is installed, but the relaunch helper did not start: {e}");
            }
        }
        Ok(())
    }
}

/// Step 1: the file has `want` bytes.
pub fn check_size(path: &Path, want: u64) -> Result<(), String> {
    let got = std::fs::metadata(path).map_err(|e| format!("could not read {}: {e}", path.display()))?.len();
    if got != want {
        return Err(format!("the update has {got} bytes, and the feed says {want}"));
    }
    Ok(())
}

/// Step 2: the file has SHA-256 `want`.
pub fn check_sha256(path: &Path, want: &str) -> Result<(), String> {
    let got = crate::sha256::file_hex(path).map_err(|e| format!("could not read {}: {e}", path.display()))?;
    if !got.eq_ignore_ascii_case(want) {
        return Err(format!("the SHA-256 of the update is {got}, and the feed says {want}"));
    }
    Ok(())
}

#[cfg(all(test, target_os = "macos"))]
mod tests {
    use crate::mac;
    use super::*;
    use crate::testkit::{self, Pkg};

    fn service(root: &Path, feed: Source) -> Service {
        let app = testkit::make_app(&root.join("inst"), "0.0.1", testkit::BUNDLE_ID, true);
        let running = mac::bundle_info(&app).unwrap();
        assert_eq!(running.team, None, "a test app is ad-hoc signed");
        Service::new(Config { running, feed, updates: root.join("updates"), relaunch: false }).unwrap()
    }

    fn stage_dirs(root: &Path) -> usize {
        std::fs::read_dir(root.join("updates")).map(|d| d.flatten().count()).unwrap_or(0)
    }

    #[test]
    fn a_file_feed_updates_the_app() {
        let root = testkit::temp("svc-ok");
        let feed = testkit::publish(&root, &Pkg::new("0.0.2"));
        let svc = service(&root, feed);
        assert_eq!(svc.check().unwrap().map(|f| f.version), Some("0.0.2".into()));
        assert!(matches!(svc.state().1, State::Available { .. }));
        svc.stage().unwrap();
        assert_eq!(svc.state().1, State::Ready { version: "0.0.2".into() });
        // A check now keeps the staged update.
        assert!(svc.check().unwrap().is_some());
        assert_eq!(svc.state().1, State::Ready { version: "0.0.2".into() });
        svc.install().unwrap();
        assert_eq!(svc.state().1, State::Installing { version: "0.0.2".into() });
        assert_eq!(mac::bundle_info(&svc.running().path).unwrap().version, "0.0.2");
        assert_eq!(stage_dirs(&root), 0, "the stage folder goes after the install");
        std::fs::remove_dir_all(&root).ok();
    }

    #[test]
    fn a_loopback_feed_updates_the_app() {
        let root = testkit::temp("svc-loop");
        testkit::publish(&root, &Pkg::new("0.0.2"));
        let port = testkit::serve(&root.join("feed"), 4);
        let svc = service(&root, Source::parse(&format!("http://127.0.0.1:{port}/feed.json")).unwrap());
        svc.check().unwrap().unwrap();
        svc.stage().unwrap();
        svc.install().unwrap();
        assert_eq!(mac::bundle_info(&svc.running().path).unwrap().version, "0.0.2");
        std::fs::remove_dir_all(&root).ok();
    }

    #[test]
    fn a_check_does_not_wait_for_a_download() {
        let root = testkit::temp("svc-busy");
        let svc = service(&root, testkit::publish(&root, &Pkg::new("0.0.2")));
        svc.check().unwrap().unwrap();
        svc.fire(Event::Download);
        let work = svc.work.lock().unwrap();
        let (tx, rx) = std::sync::mpsc::channel();
        std::thread::scope(|t| {
            t.spawn(|| tx.send(svc.check()));
            let found = rx.recv_timeout(std::time::Duration::from_secs(5));
            drop(work);
            assert_eq!(found.expect("the check waits").unwrap().map(|f| f.version), Some("0.0.2".into()));
        });
        std::fs::remove_dir_all(&root).ok();
    }

    #[test]
    fn the_same_version_is_no_update() {
        let root = testkit::temp("svc-same");
        let svc = service(&root, testkit::publish(&root, &Pkg::new("0.0.1")));
        assert_eq!(svc.check().unwrap(), None);
        assert_eq!(svc.state().1, State::Idle);
        assert_eq!(svc.stage(), Err(NO_UPDATE.into()));
        assert_eq!(svc.install(), Err(NO_UPDATE.into()));
        std::fs::remove_dir_all(&root).ok();
    }

    fn refused(name: &str, pkg: Pkg, want: &str) {
        let root = testkit::temp(name);
        let svc = service(&root, testkit::publish(&root, &pkg));
        svc.check().unwrap().unwrap();
        let err = svc.stage().unwrap_err();
        assert!(err.contains(want), "{name}: {err}");
        assert!(matches!(svc.state().1, State::Error(_)));
        assert_eq!(stage_dirs(&root), 0, "{name}: the stage folder goes after a failure");
        assert_eq!(svc.install(), Err(NO_UPDATE.into()));
        assert_eq!(mac::bundle_info(&svc.running().path).unwrap().version, "0.0.1");
        std::fs::remove_dir_all(&root).ok();
    }

    /// "Update" after a failure tries again (React `apply` checks and downloads at each press).
    #[test]
    fn a_failed_update_can_run_again() {
        let root = testkit::temp("svc-retry");
        let svc = service(&root, testkit::publish(&root, &Pkg::new("0.0.2")));
        svc.check().unwrap().unwrap();
        // The package is away for the first download.
        let zip = root.join("feed/Marionette Rune-0.0.2.zip");
        let away = root.join("away.zip");
        std::fs::rename(&zip, &away).unwrap();
        assert_ne!(svc.stage().unwrap_err(), NO_UPDATE);
        assert!(matches!(svc.state().1, State::Error(_)));
        // Still away: the reason shows again, not "no update".
        assert_ne!(svc.stage().unwrap_err(), NO_UPDATE);
        std::fs::rename(&away, &zip).unwrap();
        svc.stage().unwrap();
        assert_eq!(svc.state().1, State::Ready { version: "0.0.2".into() });
        std::fs::remove_dir_all(&root).ok();
    }

    /// With no known release, a try after a failed check reads the feed again.
    #[test]
    fn a_failed_check_can_run_again() {
        let root = testkit::temp("svc-recheck");
        let svc = service(&root, testkit::publish(&root, &Pkg::new("0.0.2")));
        let feed = root.join("feed/feed.json");
        let away = root.join("away.json");
        std::fs::rename(&feed, &away).unwrap();
        assert!(svc.check().is_err());
        assert_ne!(svc.stage().unwrap_err(), NO_UPDATE);
        std::fs::rename(&away, &feed).unwrap();
        svc.stage().unwrap();
        assert_eq!(svc.state().1, State::Ready { version: "0.0.2".into() });
        std::fs::remove_dir_all(&root).ok();
    }

    #[test]
    fn a_wrong_sha256_is_refused() {
        refused("svc-sha", Pkg { wrong_sha: true, ..Pkg::new("0.0.2") }, "SHA-256");
    }

    #[test]
    fn a_wrong_size_is_refused() {
        refused("svc-size", Pkg { size_delta: 1, ..Pkg::new("0.0.2") }, "bytes");
        refused("svc-size-small", Pkg { size_delta: -1, ..Pkg::new("0.0.2") }, "bytes");
    }

    #[test]
    fn a_bad_signature_is_refused() {
        refused("svc-tamper", Pkg { tamper: true, ..Pkg::new("0.0.2") }, "code signature");
        refused("svc-unsigned", Pkg { signed: false, ..Pkg::new("0.0.2") }, "code signature");
    }

    #[test]
    fn another_app_or_version_is_refused() {
        refused("svc-id", Pkg { id: "com.example.other", ..Pkg::new("0.0.2") }, "bundle id");
        refused("svc-ver", Pkg { app_version: Some("0.0.3"), ..Pkg::new("0.0.2") }, "version");
    }

    #[test]
    fn another_team_is_refused() {
        // A team-signed running app with an ad-hoc update: `codesign -R` and the team rule refuse.
        let root = testkit::temp("svc-team");
        let app = testkit::make_app(&root.join("u"), "0.0.2", testkit::BUNDLE_ID, true);
        let running = BundleInfo { path: root.join("inst/Marionette Rune.app"), id: testkit::BUNDLE_ID.into(), version: "0.0.1".into(), team: Some("ABCDE12345".into()) };
        let err = mac::verify_bundle(&app, &running, "0.0.2", &Trust::Team("ABCDE12345".into())).unwrap_err();
        // codesign can read the requirement, and the app does not meet it.
        assert!(err.contains("failed to satisfy"), "{err}");
        // The same app passes in test mode.
        let running = BundleInfo { team: None, ..running };
        mac::verify_bundle(&app, &running, "0.0.2", &Trust::TestAdHoc).unwrap();
        std::fs::remove_dir_all(&root).ok();
    }

    #[test]
    fn an_ad_hoc_app_outside_test_mode_is_off() {
        let root = testkit::temp("svc-real");
        let app = testkit::make_app(&root.join("inst"), "0.0.1", testkit::BUNDLE_ID, true);
        let running = mac::bundle_info(&app).unwrap();
        let cfg = Config { running, feed: Source::parse("https://example.com/feed.json").unwrap(), updates: root.join("updates"), relaunch: false };
        assert!(Service::new(cfg).is_err());
        std::fs::remove_dir_all(&root).ok();
    }

    #[test]
    fn a_tampered_stage_is_refused_at_install() {
        let root = testkit::temp("svc-late");
        let svc = service(&root, testkit::publish(&root, &Pkg::new("0.0.2")));
        svc.check().unwrap();
        svc.stage().unwrap();
        // Change the staged app after its check.
        let stage = std::fs::read_dir(root.join("updates")).unwrap().flatten().next().unwrap().path();
        let exe = stage.join("unpacked/Marionette Rune.app/Contents/MacOS/marionette");
        testkit::append(&exe);
        let err = svc.install().unwrap_err();
        assert!(err.contains("code signature"), "{err}");
        assert_eq!(mac::bundle_info(&svc.running().path).unwrap().version, "0.0.1");
        assert_eq!(stage_dirs(&root), 0);
        std::fs::remove_dir_all(&root).ok();
    }

    #[test]
    fn size_and_sha_checks() {
        let root = testkit::temp("checks");
        std::fs::create_dir_all(&root).unwrap();
        let f = root.join("f");
        std::fs::write(&f, b"abc").unwrap();
        check_size(&f, 3).unwrap();
        assert!(check_size(&f, 4).is_err());
        check_sha256(&f, "BA7816BF8F01CFEA414140DE5DAE2223B00361A396177A9CB410FF61F20015AD").unwrap();
        assert!(check_sha256(&f, &"0".repeat(64)).is_err());
        std::fs::remove_dir_all(&root).ok();
    }
}
