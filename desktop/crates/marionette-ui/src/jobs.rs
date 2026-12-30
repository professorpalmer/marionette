//! The live dot of the Swarm Tracker.

use rune::Cycle;
use crate::Shell;
use serde_json::Value;

/// `animation: pulse 1.6s ease-in-out infinite` of `.right-pane-live`: opacity 1, 0.5 at the
/// half, 1.
pub const LIVE_PULSE: Cycle = Cycle {
    period: 1.6,
    phase: 0.0,
    stops: &[(0.0, 1.0), (0.1, 0.959), (0.2, 0.834), (0.3, 0.666), (0.4, 0.541), (0.5, 0.5), (0.6, 0.541), (0.7, 0.666), (0.8, 0.834), (0.9, 0.959), (1.0, 1.0)],
    still: 1.0,
    fps: Cycle::DISPLAY_RATE,
};

/// `shell.local`: the number of workers and swarms that run. The app counts the rows of the tracker.
pub const LIVE: &str = "jobs.live";

/// The number for the live dot. 0 shows no dot.
pub fn live(shell: &Shell) -> usize {
    shell.local(LIVE).and_then(Value::as_u64).unwrap_or(0) as usize
}
