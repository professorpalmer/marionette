// Ported from anomalyco/opencode-rune `features/updater/src/machine.rs` (rev 11c2b78), and made
// smaller for Marionette: one service per process, no waiter lists.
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

//! The state machine of the updater.
//!
//! ```text
//! Idle -Check-> Checking -Found-> Available -Download-> Downloading -Staged-> Ready -Install-> Installing
//!                        -NoUpdate-> Idle               (Progress)
//! Checking, Downloading, Ready, Installing -Fail-> Error -Check-> Checking
//!                                                 Error -Found-> Available (a retry)
//! ```
//!
//! An event that does not apply to the state changes nothing: [`State::next`] gives `None`.

/// The state of the updater.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum State {
    Idle,
    Checking,
    /// A newer release is in the feed.
    Available { version: String, notes: String },
    /// The download runs: bytes so far and the full size.
    Downloading { version: String, done: u64, total: u64 },
    /// The update is verified and staged. "Restart to update" installs it.
    Ready { version: String },
    /// The swap runs. The app quits and opens again.
    Installing { version: String },
    Error(String),
}

/// What happens to the updater.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Event {
    Check,
    Found { version: String, notes: String },
    NoUpdate,
    Download,
    Progress { done: u64, total: u64 },
    Staged,
    Install,
    Fail(String),
}

impl State {
    /// The state after `ev`, or `None` when `ev` does not apply.
    pub fn next(&self, ev: &Event) -> Option<State> {
        use Event as E;
        use State as S;
        Some(match (self, ev) {
            (S::Idle | S::Available { .. } | S::Error(_), E::Check) => S::Checking,
            (S::Checking | S::Error(_), E::Found { version, notes }) => S::Available { version: version.clone(), notes: notes.clone() },
            (S::Checking, E::NoUpdate) => S::Idle,
            (S::Available { version, .. }, E::Download) => S::Downloading { version: version.clone(), done: 0, total: 0 },
            (S::Downloading { version, .. }, E::Progress { done, total }) => S::Downloading { version: version.clone(), done: *done, total: *total },
            (S::Downloading { version, .. }, E::Staged) => S::Ready { version: version.clone() },
            (S::Ready { version }, E::Install) => S::Installing { version: version.clone() },
            (S::Checking | S::Downloading { .. } | S::Ready { .. } | S::Installing { .. }, E::Fail(why)) => S::Error(why.clone()),
            _ => return None,
        })
    }

    /// The version that this state is about, if any.
    pub fn version(&self) -> Option<&str> {
        match self {
            State::Available { version, .. } | State::Downloading { version, .. } | State::Ready { version } | State::Installing { version } => Some(version),
            _ => None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run(events: &[Event]) -> State {
        events.iter().fold(State::Idle, |s, e| s.next(e).unwrap_or(s))
    }

    #[test]
    fn the_happy_path_ends_installing() {
        let found = Event::Found { version: "0.0.2".into(), notes: "n".into() };
        let mut s = State::Idle;
        for (ev, want) in [
            (Event::Check, State::Checking),
            (found, State::Available { version: "0.0.2".into(), notes: "n".into() }),
            (Event::Download, State::Downloading { version: "0.0.2".into(), done: 0, total: 0 }),
            (Event::Progress { done: 5, total: 10 }, State::Downloading { version: "0.0.2".into(), done: 5, total: 10 }),
            (Event::Staged, State::Ready { version: "0.0.2".into() }),
            (Event::Install, State::Installing { version: "0.0.2".into() }),
        ] {
            s = s.next(&ev).unwrap_or_else(|| panic!("{ev:?} from {s:?}"));
            assert_eq!(s, want);
        }
    }

    #[test]
    fn no_update_goes_back_to_idle() {
        assert_eq!(run(&[Event::Check, Event::NoUpdate]), State::Idle);
    }

    #[test]
    fn a_failure_is_an_error_and_a_check_leaves_it() {
        let s = run(&[Event::Check, Event::Fail("offline".into())]);
        assert_eq!(s, State::Error("offline".into()));
        assert_eq!(s.next(&Event::Check), Some(State::Checking));
        let s = run(&[Event::Check, Event::Found { version: "2".into(), notes: String::new() }, Event::Download, Event::Fail("bad sha".into())]);
        assert_eq!(s, State::Error("bad sha".into()));
        // A retry offers the same release again.
        let again = Event::Found { version: "2".into(), notes: String::new() };
        assert_eq!(s.next(&again), Some(State::Available { version: "2".into(), notes: String::new() }));
    }

    #[test]
    fn events_out_of_order_change_nothing() {
        assert_eq!(State::Idle.next(&Event::Install), None);
        assert_eq!(State::Idle.next(&Event::Download), None);
        assert_eq!(State::Idle.next(&Event::Staged), None);
        assert_eq!(State::Idle.next(&Event::Fail("x".into())), None);
        assert_eq!(State::Checking.next(&Event::Check), None);
        let ready = State::Ready { version: "2".into() };
        assert_eq!(ready.next(&Event::Check), None, "a check never throws away a staged update");
        assert_eq!(ready.next(&Event::Download), None);
        let installing = State::Installing { version: "2".into() };
        assert_eq!(installing.next(&Event::Check), None);
        assert_eq!(installing.next(&Event::Install), None);
    }
}
