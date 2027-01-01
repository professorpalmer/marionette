//! The posts of the Terminal card, apart from the one worker of the app (`crate::net`).
//!
//! The worker runs one post at a time, so a key waited there behind a session switch or a slow
//! save. Each post that worked also started all reads of the window (`Host::fetch_wants`, 11 and
//! more), and the backend answered them while the next keys came.
//!
//! - Each PTY has a thread for its writes and grid sizes. They go out in order, one at a time.
//! - A create and a kill run on a thread of their own, so Restart does not wait behind a write
//!   that hangs.
//! - No read follows: a key changes nothing that the window shows.
//!
//! Each post opens a new connection: the backend speaks HTTP/1.0 and closes it after the reply.

use std::sync::mpsc::{Receiver, Sender, channel};

use marionette_client::Backend;
use mn_terminal::{CREATE, KILL, RESIZE, WRITE};
use rune::Waker;
use serde_json::Value;

use crate::host::Host;
use crate::net::Ev;

struct Job {
    path: String,
    body: Value,
    /// Does the card read the reply (`Action::Post`)?
    stored: bool,
}

/// The input thread of the live PTY. The thread ends after its last job when this drops.
pub struct Input {
    pty: String,
    jobs: Sender<Job>,
}

/// The seam in `Host::act` for `Action::Post` (`stored`) and `Action::PostOnly`. False when the
/// post is not of the terminal, or when no worker runs yet (the normal path keeps it then).
pub fn take_post(host: &mut Host, path: &str, body: &Value, stored: bool) -> bool {
    if ![CREATE, KILL, RESIZE, WRITE].contains(&path) || host.parked.is_some() {
        return false;
    }
    let Some(backend) = host.backend.clone() else { return false };
    let job = Job { path: path.to_owned(), body: body.clone(), stored };
    let (evs, wake) = (host.ev_tx.clone(), host.waker.clone());
    let pty = body["id"].as_str().unwrap_or_default().to_owned();
    if path == CREATE || path == KILL {
        if path == KILL && host.term_input.as_ref().is_some_and(|i| i.pty == pty) {
            host.term_input = None;
        }
        let (tx, rx) = channel();
        let _ = tx.send(job);
        let started = start(backend, None, rx, evs, wake);
        return in_flight(host, path, stored, started);
    }
    if host.term_input.as_ref().is_none_or(|i| i.pty != pty) {
        let (jobs, rx) = channel();
        if !start(backend, Some(pty.clone()), rx, evs, wake) {
            return false;
        }
        host.term_input = Some(Input { pty, jobs });
    }
    let sent = host.term_input.as_ref().is_some_and(|i| i.jobs.send(job).is_ok());
    in_flight(host, path, stored, sent)
}

/// Marks a post whose reply the card reads (`Shell::is_posting`). Gives `sent` back.
fn in_flight(host: &mut Host, path: &str, stored: bool, sent: bool) -> bool {
    if sent && stored {
        host.shell.posting.insert(path.to_owned());
    }
    sent
}

/// The reply of a post. A reply for a PTY that the card gave up is dropped: an error of the
/// transport names no write, so the card would take it for its new one.
pub fn posted(host: &mut Host, pty: Option<&str>, path: String, res: Result<Value, String>) {
    if pty.is_none_or(|p| host.term_input.as_ref().is_some_and(|i| i.pty == p)) {
        host.shell.store_post(path, res);
    }
}

fn start(backend: Backend, pty: Option<String>, jobs: Receiver<Job>, evs: Sender<Ev>, wake: Option<Waker>) -> bool {
    let run = move || {
        for job in jobs {
            let res = backend.post(&job.path, &job.body);
            if job.stored {
                let _ = evs.send(Ev::TerminalPosted(pty.clone(), job.path, res));
                if let Some(w) = &wake {
                    w();
                }
            } else if let Err(e) = res {
                eprintln!("marionette: {e}");
            }
        }
    };
    let spawned = std::thread::Builder::new().name("marionette-terminal".into()).spawn(run);
    if let Err(e) = &spawned {
        eprintln!("marionette: terminal thread: {e}");
    }
    spawned.is_ok()
}

#[cfg(test)]
mod tests {
    use super::*;
    use marionette_ui::{Action, ShellHost};
    use serde_json::json;
    use std::io::{Read, Write};
    use std::sync::{Arc, Mutex};
    use std::time::{Duration, Instant};

    /// A backend that answers each post after `delay` and keeps the bodies in the order of
    /// arrival, each with the count of requests open at that time.
    fn server(delay: Duration) -> (Backend, Arc<Mutex<Vec<(String, Value, usize)>>>) {
        let l = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://{}", l.local_addr().unwrap());
        let got: Arc<Mutex<Vec<(String, Value, usize)>>> = Arc::default();
        let (seen, open) = (got.clone(), Arc::new(Mutex::new(0usize)));
        std::thread::spawn(move || {
            for c in l.incoming() {
                let (mut c, seen, open) = (c.unwrap(), seen.clone(), open.clone());
                std::thread::spawn(move || {
                    let (mut raw, mut buf) = (Vec::new(), [0u8; 4096]);
                    let body = loop {
                        let n = c.read(&mut buf).unwrap_or(0);
                        raw.extend_from_slice(&buf[..n]);
                        let text = String::from_utf8_lossy(&raw).into_owned();
                        if let Some((_, b)) = text.split_once("\r\n\r\n")
                            && let Ok(v) = serde_json::from_str::<Value>(b)
                        {
                            break v;
                        }
                        if n == 0 {
                            return;
                        }
                    };
                    let path = String::from_utf8_lossy(&raw).split(' ').nth(1).unwrap_or("").to_owned();
                    let now = {
                        let mut o = open.lock().unwrap();
                        *o += 1;
                        *o
                    };
                    seen.lock().unwrap().push((path, body.clone(), now));
                    std::thread::sleep(delay);
                    *open.lock().unwrap() -= 1;
                    let n = body["data"].as_str().unwrap_or("").len();
                    let reply = json!({"id": body["id"], "submission_id": body["submission_id"], "ok": true, "accepted_bytes": n}).to_string();
                    let _ = write!(c, "HTTP/1.0 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\n\r\n{reply}", reply.len());
                });
            }
        });
        (Backend { base, token: "t".into(), fixtures: None, fixtures_only: None }, got)
    }

    /// A host with a running worker (`parked` is empty) that this test does not serve: a post
    /// that goes to the common worker never comes out.
    fn host(backend: Backend) -> Host {
        let mut h = Host::new();
        h.backend = Some(backend);
        h.parked = None;
        h
    }

    fn write(id: &str, n: usize) -> Action {
        Action::Post { path: WRITE.into(), body: json!({"id": id, "data": format!("{n},"), "submission_id": format!("{id}-{n}")}) }
    }

    fn reply(h: &mut Host) -> bool {
        match h.evs.recv_timeout(Duration::from_secs(20)) {
            Ok(Ev::TerminalPosted(pty, path, res)) => {
                posted(h, pty.as_deref(), path, res);
                true
            }
            _ => false,
        }
    }

    #[test]
    fn writes_go_in_order_one_at_a_time_and_once() {
        let (backend, got) = server(Duration::from_millis(3));
        let mut h = host(backend);
        for n in 0..40 {
            h.act(write("p", n));
            if n % 10 == 0 {
                h.act(Action::PostOnly { path: RESIZE.into(), body: json!({"id": "p", "cols": n, "rows": 1}) });
            }
        }
        for _ in 0..40 {
            assert!(reply(&mut h));
        }
        let got = got.lock().unwrap();
        let sent: String = got.iter().filter_map(|(_, b, _)| b["data"].as_str()).collect();
        assert_eq!(sent, (0..40).map(|n| format!("{n},")).collect::<String>());
        assert!(got.iter().all(|(_, _, open)| *open == 1), "two posts at one time");
        // The size goes between the keys around it.
        assert_eq!((got[1].0.as_str(), got[1].1["cols"].as_u64()), (RESIZE, Some(0)));
    }

    #[test]
    fn a_kill_and_a_new_shell_do_not_wait_for_a_write_that_hangs() {
        let (backend, got) = server(Duration::from_millis(1000));
        // The first request of a process loads the system certificates (up to 3 s in a debug
        // build), so it does not count here.
        let _ = server(Duration::ZERO).0.post(WRITE, &json!({"id": "warm", "data": ""}));
        let mut h = host(backend);
        h.act(write("old", 1));
        std::thread::sleep(Duration::from_millis(50));
        let at = Instant::now();
        h.act(Action::PostOnly { path: KILL.into(), body: json!({"id": "old"}) });
        h.act(write("new", 1));
        h.act(Action::Post { path: CREATE.into(), body: json!({"cols": 80, "rows": 24}) });
        assert!(h.shell.is_posting(CREATE), "the card must know that a create runs");
        while got.lock().unwrap().len() < 4 {
            assert!(at.elapsed() < Duration::from_millis(800), "waited for the write of the old shell");
            std::thread::sleep(Duration::from_millis(2));
        }
        // The late reply of the old shell is not the reply of the new one. The replies come in any
        // order on a busy computer, so the old one is handled both first and last here.
        let mut replies: Vec<_> = (0..3).map(|_| h.evs.recv_timeout(Duration::from_secs(20)).unwrap()).collect();
        replies.sort_by_key(|e| !matches!(e, Ev::TerminalPosted(Some(pty), ..) if pty == "old"));
        for (n, e) in replies.into_iter().enumerate() {
            let Ev::TerminalPosted(pty, path, res) = e else { panic!("not a reply of the terminal") };
            posted(&mut h, pty.as_deref(), path, res);
            assert!(n > 0 || h.shell.posted(WRITE).is_none());
        }
        posted(&mut h, Some("old"), WRITE.into(), Ok(json!({"id": "old"})));
        assert!(!h.shell.is_posting(CREATE));
        assert_eq!(h.shell.posted(WRITE).unwrap().as_ref().unwrap()["id"], "new");
    }

    /// The measurement of the report, against a scratch backend: `MARIONETTE_URL` and
    /// `MARIONETTE_TOKEN` name it. `cargo test -p marionette-desktop -- --ignored --nocapture live_echo`.
    #[test]
    #[ignore]
    fn live_echo() {
        let backend = Backend::discover().unwrap();
        let mut h = host(backend.clone());
        h.act(Action::Post { path: CREATE.into(), body: json!({"cols": 80, "rows": 24}) });
        assert!(h.shell.is_posting(CREATE));
        assert!(reply(&mut h));
        assert!(!h.shell.is_posting(CREATE));
        let id = h.shell.posted(CREATE).unwrap().as_ref().unwrap()["id"].as_str().unwrap().to_owned();
        h.act(Action::Stream { tab: "terminal".into(), key: "k".into(), path: format!("/api/terminal/stream?id={id}") });
        std::thread::sleep(Duration::from_secs(2));
        h.act(Action::Post { path: WRITE.into(), body: json!({"id": id, "data": "cat\r", "submission_id": "start"}) });
        std::thread::sleep(Duration::from_millis(500));
        for gap in [100u64, 30, 5] {
            while h.evs.try_recv().is_ok() {}
            let (mut echo, mut receipt) = (Vec::new(), Vec::new());
            for n in 0..100 {
                let at = Instant::now();
                h.act(Action::Post { path: WRITE.into(), body: json!({"id": id, "data": "a", "submission_id": format!("{gap}-{n}")}) });
                let (mut e, mut r) = (None, None);
                while e.is_none() || r.is_none() {
                    match h.evs.recv_timeout(Duration::from_secs(3)).expect("an answer") {
                        Ev::StreamFrame(_, _, f) if f["kind"] == "data" => e = Some(at.elapsed()),
                        Ev::TerminalPosted(..) => r = Some(at.elapsed()),
                        _ => {}
                    }
                }
                echo.push(e.unwrap());
                receipt.push(r.unwrap());
                std::thread::sleep(Duration::from_millis(gap));
            }
            for (name, mut t) in [("echo", echo), ("receipt", receipt)] {
                t.sort();
                println!("gap {gap} ms, {name}: p50 {:?} p95 {:?} max {:?}", t[50], t[95], t[99]);
            }
        }
        h.act(Action::PostOnly { path: KILL.into(), body: json!({"id": id}) });
        std::thread::sleep(Duration::from_millis(200));
    }
}
