//! The update service of the packaged app (wave 9 item `updater`).
//!
//! A port of the macOS parts of the opencode-rune updater (MIT, see the header of each ported
//! file). The parts:
//!
//! - [`feed`]: the feed (`MARIONETTE_UPDATE_FEED`, else the baked feed), its parse and the download.
//! - [`machine`]: the states (idle, checking, available, downloading, ready, installing, error).
//! - [`policy`]: the trust rules (same team, or test mode for an ad-hoc app).
//! - [`platform`]: `mac` (bundle facts, `codesign`, unpack, swap, relaunch), `linux` (the AppImage
//!   file) or `windows` (the installer).
//! - [`service`]: the steps of a check, a download and an install.
//!
//! The crate has no dependencies.

pub mod feed;
pub mod info;
pub mod json;
// On a Mac, the tests also cover the Linux file steps.
#[cfg(any(target_os = "linux", all(test, unix)))]
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
mod linux;
#[cfg(target_os = "macos")]
pub mod mac;
#[cfg(windows)]
mod windows;

/// The steps of this system: `running`, `updates_dir`, `prepare`, `verify`, `install`, `relaunch`.
pub mod platform {
    #[cfg(target_os = "linux")]
    pub use crate::linux::*;
    #[cfg(target_os = "macos")]
    pub use crate::mac::*;
    #[cfg(windows)]
    pub use crate::windows::*;
}
pub mod machine;
pub mod policy;
pub mod service;
pub mod sha256;

pub use feed::{FEED_ENV, Feed, Source};
pub use machine::State;
pub use policy::Trust;
pub use service::{Config, NO_UPDATE, Service};

#[cfg(all(test, unix))]
#[cfg_attr(not(target_os = "macos"), allow(dead_code, unused_imports))]
mod testkit;
