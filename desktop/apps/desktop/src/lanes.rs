//! The order of the backend writes. React sends each request at once, so a slow one (a commit
//! hook, a compaction, a plugin clone) holds nothing else back. Here the writes that depend on
//! one another share a lane: a lane runs its jobs in order on its own thread, and the lanes run
//! side by side. A [`Barrier`] waits for the jobs that a lane held when the barrier was made.

use std::collections::{HashMap, VecDeque};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

type Job = Box<dyn FnOnce() + Send>;

#[derive(Default)]
struct Lane {
    queue: VecDeque<Job>,
    /// A thread runs the jobs of this lane.
    runs: bool,
    /// The jobs that were given to the lane, and those that ended.
    given: u64,
    ended: u64,
}

#[derive(Default)]
struct Shared {
    lanes: Mutex<HashMap<String, Lane>>,
    changed: Condvar,
}

#[derive(Clone, Default)]
pub struct Lanes(Arc<Shared>);

/// The jobs to wait for: a lane and how many of its jobs must end.
pub struct Barrier(Arc<Shared>, Vec<(String, u64)>);

/// Ends a job also when it panics, so nothing waits for it.
struct Ended<'a>(&'a Shared, &'a str);

impl Drop for Ended<'_> {
    fn drop(&mut self) {
        let mut lanes = self.0.lanes.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(lane) = lanes.get_mut(self.1) {
            lane.ended += 1;
        }
        drop(lanes);
        self.0.changed.notify_all();
    }
}

impl Lanes {
    /// Runs `job` after the jobs that `key` holds.
    pub fn run(&self, key: impl Into<String>, job: impl FnOnce() + Send + 'static) {
        let key = key.into();
        let mut lanes = self.0.lanes.lock().unwrap_or_else(|e| e.into_inner());
        let lane = lanes.entry(key.clone()).or_default();
        lane.queue.push_back(Box::new(job));
        lane.given += 1;
        if std::mem::replace(&mut lane.runs, true) {
            return;
        }
        drop(lanes);
        let shared = self.0.clone();
        std::thread::spawn(move || {
            loop {
                let job = {
                    let mut lanes = shared.lanes.lock().unwrap_or_else(|e| e.into_inner());
                    let Some(lane) = lanes.get_mut(&key) else { return };
                    match lane.queue.pop_front() {
                        Some(job) => job,
                        None => {
                            lane.runs = false;
                            return;
                        }
                    }
                };
                let _ended = Ended(&shared, &key);
                let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(job));
            }
        });
    }

    /// The jobs that `key` got so far.
    pub fn given(&self, key: &str) -> u64 {
        self.0.lanes.lock().unwrap_or_else(|e| e.into_inner()).get(key).map_or(0, |l| l.given)
    }

    /// The jobs that the lanes of `test` hold now.
    pub fn barrier_where(&self, test: impl Fn(&str) -> bool) -> Barrier {
        let lanes = self.0.lanes.lock().unwrap_or_else(|e| e.into_inner());
        let open = lanes.iter().filter(|(k, l)| l.ended < l.given && test(k)).map(|(k, l)| (k.clone(), l.given));
        Barrier(self.0.clone(), open.collect())
    }

    /// The jobs that `keys` hold now.
    pub fn barrier(&self, keys: &[&str]) -> Barrier {
        self.barrier_where(|k| keys.contains(&k))
    }
}

impl Barrier {
    /// Waits until the jobs ended, at most `limit`: a request that hangs does not stop the rest
    /// for all time.
    pub fn wait(self, limit: Duration) {
        let end = Instant::now() + limit;
        let mut lanes = self.0.lanes.lock().unwrap_or_else(|e| e.into_inner());
        while self.1.iter().any(|(k, n)| lanes.get(k).is_some_and(|l| l.ended < *n)) {
            let Some(left) = end.checked_duration_since(Instant::now()).filter(|d| !d.is_zero()) else { return };
            lanes = self.0.changed.wait_timeout(lanes, left).unwrap_or_else(|e| e.into_inner()).0;
        }
    }
}

/// The lane of the active session: the list, a switch, a create, and the posts that change the
/// list or the workspace. A read that starts after one of them must see its effect.
pub const SESSION: &str = "session";

/// The lane of a post: posts to one path keep their order, and so do the git commands (one index),
/// the calls of the encryption key (a status read after a change) and the parts of a dictation.
pub fn of_post(path: &str) -> String {
    let full = path;
    let path = path.split('?').next().unwrap_or(path);
    if path.starts_with(marionette_client::GIT_BRIDGE) {
        return "git".into();
    }
    if path.strip_prefix(marionette_client::DESKTOP_BRIDGE).is_some_and(|call| call.starts_with("seal.")) {
        return "seal".into();
    }
    if path.starts_with("/api/sessions") || path.starts_with("/api/workspace") {
        return SESSION.into();
    }
    if path.starts_with("/api/voice") {
        return "voice".into();
    }
    // Each inline edit has a number, and a cancelled slow one does not hold the next.
    if path == "/api/inline-edit" { full.to_owned() } else { path.to_owned() }
}

/// Does the post lane `lane` change what a read of `path` gives? The posts to the resource and
/// those below it (`/api/worktrees/remove` for `/api/worktrees`). Not the two that wait for a
/// model run: a change made during the run must show before it ends.
pub fn writes(lane: &str, path: &str) -> bool {
    let read = path.split('?').next().unwrap_or(path);
    !matches!(lane, "/api/schedules/run-now" | "/api/skills/distill") && lane.strip_prefix(read).is_some_and(|rest| rest.is_empty() || rest.starts_with('/'))
}

/// The lane of a Stop, and that of the steers and queue changes of a session. A Stop waits for
/// nothing, and the next turn waits for the Stop, or it stops the wrong turn.
pub fn stop(session: &str) -> String {
    format!("stop:{session}")
}
pub fn input(session: &str) -> String {
    format!("input:{session}")
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::mpsc::channel;

    const HANG: Duration = Duration::from_secs(20);

    #[test]
    fn a_slow_job_holds_only_its_own_lane() {
        let lanes = Lanes::default();
        let (go, held) = channel::<()>();
        let (tx, rx) = channel();
        let t = tx.clone();
        lanes.run("a", move || {
            let _ = held.recv();
            let _ = t.send("a1");
        });
        let t = tx.clone();
        lanes.run("a", move || { let _ = t.send("a2"); });
        lanes.run("b", move || { let _ = tx.send("b"); });
        assert_eq!(rx.recv_timeout(HANG), Ok("b"));
        go.send(()).unwrap();
        assert_eq!([rx.recv_timeout(HANG), rx.recv_timeout(HANG)], [Ok("a1"), Ok("a2")]);
    }

    #[test]
    fn a_barrier_waits_for_the_jobs_before_it_and_not_for_later_ones() {
        let lanes = Lanes::default();
        let (go, held) = channel::<()>();
        lanes.run("a", move || { let _ = held.recv(); });
        let barrier = lanes.barrier(&["a", "b"]);
        let (later, hold) = channel::<()>();
        lanes.run("a", move || { let _ = hold.recv(); });
        let (tx, rx) = channel();
        std::thread::spawn(move || {
            barrier.wait(HANG);
            let _ = tx.send(());
        });
        assert!(rx.recv_timeout(Duration::from_millis(50)).is_err());
        go.send(()).unwrap();
        assert!(rx.recv_timeout(HANG).is_ok());
        drop(later);
    }

    #[test]
    fn a_job_that_panics_ends_and_the_lane_goes_on() {
        let lanes = Lanes::default();
        lanes.run("a", || panic!("a test panic"));
        let (tx, rx) = channel();
        lanes.run("a", move || { let _ = tx.send(()); });
        assert!(rx.recv_timeout(HANG).is_ok());
        lanes.barrier(&["a"]).wait(HANG);
    }

    #[test]
    fn the_lane_of_a_post() {
        assert_eq!(of_post("/api/session/compact?x=1"), "/api/session/compact");
        assert_eq!(of_post(&format!("{}commit", marionette_client::GIT_BRIDGE)), of_post(&format!("{}stage", marionette_client::GIT_BRIDGE)));
        assert_eq!(of_post("/bridge/desktop/seal.enable"), of_post("/bridge/desktop/seal.status"));
        assert_eq!(of_post("/api/sessions/delete"), SESSION);
        assert_eq!(of_post("/api/workspace/open"), SESSION);
        assert!(writes("/api/worktrees/remove", "/api/worktrees?repo=a") && writes("/api/privacy", "/api/privacy"));
        assert!(!writes("/api/session/compact", "/api/session/state") && !writes("/api/worktrees2", "/api/worktrees"));
        assert!(!writes("/api/schedules/run-now", "/api/schedules") && writes("/api/schedules/disable", "/api/schedules"));
    }
}
