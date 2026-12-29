// Ported from anomalyco/opencode-rune `features/updater/src/policy.rs` and the trust part of
// `mac.rs` (rev 11c2b78), and changed for Marionette: no fixed team, the team of the running app.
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

//! The trust rules of the updater.
//!
//! - A bare `cargo` binary (not in an `.app`) never updates.
//! - With no feed (no `MARIONETTE_UPDATE_FEED` and no baked feed) the updater is off.
//! - A running app that a team signed accepts only an update that the same team signed.
//! - An ad-hoc signed running app updates only in test mode: the feed is a loopback
//!   `http://127.0.0.1` URL or a `file://` URL. Test mode accepts a valid ad-hoc signature and logs
//!   that it does.

use crate::feed::Source;
use crate::info::BundleInfo;

/// The signature that an update must have.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Trust {
    /// The same team as the running app.
    Team(String),
    /// Linux and Windows: the packages have no signature, so the rule is the one of
    /// electron-updater for an unsigned app. The feed comes over https, and the package must have
    /// the size and the SHA-256 of the feed.
    Checksum,
    /// Test mode: an ad-hoc running app and a test feed. The update must be ad-hoc signed too.
    TestAdHoc,
}

/// Decides if the updater runs, and with which trust. `Err` is the reason that it is off.
pub fn decide(running: Option<&BundleInfo>, feed: Option<&Source>) -> Result<Trust, String> {
    let Some(running) = running else {
        return Err("this binary is not in an app bundle: a bare cargo binary never updates".into());
    };
    let Some(feed) = feed else {
        return Err(format!("no update feed: {} is not set", crate::feed::FEED_ENV));
    };
    if !cfg!(target_os = "macos") {
        return Ok(Trust::Checksum);
    }
    match running.team.as_deref() {
        Some(team) => Ok(Trust::Team(team.to_owned())),
        None if feed.is_test() => Ok(Trust::TestAdHoc),
        None => Err("this app is ad-hoc signed: it updates only from a test feed (loopback http://127.0.0.1 or file://)".into()),
    }
}

/// Checks the signing team of a staged update against the trust.
pub fn accept_team(trust: &Trust, staged: Option<&str>) -> Result<(), String> {
    match (trust, staged) {
        (Trust::Checksum, _) => Ok(()),
        (Trust::Team(want), Some(got)) if got == want => Ok(()),
        (Trust::Team(want), Some(got)) => Err(format!("the update is signed by team {got}, not by team {want} of this app")),
        (Trust::Team(want), None) => Err(format!("the update is ad-hoc signed, not signed by team {want} of this app")),
        (Trust::TestAdHoc, None) => {
            eprintln!("updater: test mode: accepting a valid ad-hoc signature");
            Ok(())
        }
        (Trust::TestAdHoc, Some(got)) => Err(format!("test mode accepts only an ad-hoc update, and team {got} signed this one")),
    }
}

#[cfg(all(test, target_os = "macos"))]
mod tests {
    use super::*;
    use std::path::PathBuf;

    fn app(team: Option<&str>) -> BundleInfo {
        BundleInfo { path: PathBuf::from("/Applications/Marionette Rune.app"), id: "gg.puppetmaster.marionette-rune".into(), version: "0.0.1".into(), team: team.map(str::to_owned) }
    }

    #[test]
    fn a_bare_binary_never_updates() {
        let feed = Source::parse("file:///Users/dev/feed.json").unwrap();
        assert!(decide(None, Some(&feed)).is_err());
    }

    #[test]
    fn no_feed_is_off() {
        assert!(decide(Some(&app(Some("TEAM1"))), None).is_err());
        assert!(decide(Some(&app(None)), None).is_err());
    }

    #[test]
    fn ad_hoc_updates_only_in_test_mode() {
        let real = Source::parse("https://example.com/feed.json").unwrap();
        assert!(decide(Some(&app(None)), Some(&real)).is_err());
        for test in ["http://127.0.0.1:8123/feed.json", "file:///Users/dev/feed.json"] {
            let feed = Source::parse(test).unwrap();
            assert_eq!(decide(Some(&app(None)), Some(&feed)), Ok(Trust::TestAdHoc));
        }
    }

    #[test]
    fn a_team_app_needs_its_own_team() {
        let real = Source::parse("https://example.com/feed.json").unwrap();
        let trust = decide(Some(&app(Some("TEAM1"))), Some(&real)).unwrap();
        assert_eq!(trust, Trust::Team("TEAM1".into()));
        assert!(accept_team(&trust, Some("TEAM1")).is_ok());
        assert!(accept_team(&trust, Some("TEAM2")).is_err(), "other team");
        assert!(accept_team(&trust, None).is_err(), "ad-hoc update to a team app");
        // A test feed does not weaken the team rule.
        let test = Source::parse("http://127.0.0.1:8123/feed.json").unwrap();
        assert_eq!(decide(Some(&app(Some("TEAM1"))), Some(&test)), Ok(Trust::Team("TEAM1".into())));
    }

    #[test]
    fn test_mode_takes_only_ad_hoc() {
        assert!(accept_team(&Trust::TestAdHoc, None).is_ok());
        assert!(accept_team(&Trust::TestAdHoc, Some("TEAM2")).is_err());
    }
}
