//! Backend work off the UI thread. The UI sends a [`Cmd`]; a worker thread runs it and sends
//! back an [`Ev`], then wakes the UI. A chat stream gets its own thread, so a session switch
//! never waits on an open turn.

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, Sender};

use marionette_client::{Backend, TurnMode};
use rune::Waker;
use serde_json::Value;

use crate::lanes::{self, Barrier, Lanes};

pub enum Cmd {
    Sessions,
    /// Switch the backend to a session and read its transcript. The read runs on its own thread
    /// at once, as React starts the transcript read before the switch POST, so the transcript
    /// does not wait for the switch. `Ev::Switched` comes when the switch is done.
    Open(String),
    /// Read the transcript of a session again, with no switch (a turn that ended).
    Reload(String),
    /// Read these transcripts ahead of a switch, two at a time (`prefetchSessionTranscripts`).
    Prefetch(Vec<String>),
    Create,
    /// `literal`: the `original_text` of the input, when it is not `text`.
    /// `images`: the saved paths of the images on the composer (`&images=` joined by `|`).
    /// `documents`: the uploaded files (`{path, name}`), sent as JSON in `documents=`.
    /// `generation`: the stream of the session (`crate::live`): a frame of an older one is dropped.
    Send { session: String, generation: u64, mode: TurnMode, text: String, literal: Option<String>, images: Vec<String>, documents: Vec<Value>, retry_key: String },
    /// `POST /api/upload` of one image; the reply comes as `Ev::Uploaded` with `tag`.
    Upload { tag: u64, name: String, mime: &'static str, bytes: std::sync::Arc<[u8]> },
    Stop(String),
    /// `GET` a path (already expanded) for the shell cache.
    Get(String),
    /// `GET` a path and keep the raw bytes (`Shell::bytes`).
    GetBytes(String),
    Post { path: String, body: Value },
    /// `POST` a path in order, with no event back (`Action::PostOnly`).
    PostOnly { path: String, body: Value },
    /// `POST` a path in order; the reply comes back as `Ev::Input` with `tag`. For the posts whose
    /// reply the app acts on (a steer, a queue change).
    Input { tag: u64, path: String, body: Value },
    /// Runs the head of the prompt queue of `session` as the next turn (`maybeDrainQueue`): reads
    /// the queue, swaps the pilot when the item names a model, takes the item
    /// (`queueHandoff`), then streams the turn with its `input_id` and `handoff_token`. An item
    /// whose id is in `skip` is not tried again.
    Drain { session: String, generation: u64, skip: Vec<String> },
    /// Follows a turn that the backend runs and that this client did not start: the transcript,
    /// then the live event ring (`GET /api/chat/events?watch=1`).
    Watch { session: String, generation: u64 },
    /// `GET /api/session/swarm-results` for the active session.
    Results(String),
}

pub enum Ev {
    Sessions(Result<Vec<Value>, String>),
    Transcript(String, Result<Vec<Value>, String>),
    /// A transcript of `Cmd::Prefetch`.
    Prefetched(String, Result<Vec<Value>, String>),
    /// The switch of `Cmd::Open` is done (the error, if any).
    Switched(String, Option<String>),
    Created(Result<Value, String>),
    /// A frame of a chat stream: the session and the generation of the stream.
    Frame(String, u64, Value),
    StreamEnd(String, u64, Option<String>),
    /// `Cmd::Watch` read the transcript of a running turn. The frames that follow go on from it.
    Attached(String, u64, Vec<Value>),
    /// A watch ended with no terminal frame.
    Detached(String, u64),
    /// The reply of `Cmd::Results`.
    Results(String, Result<Value, String>),
    /// The reply of `Cmd::Stop`.
    Stopped(String, Result<Value, String>),
    Got(String, Result<Value, String>),
    GotBytes(String, Result<marionette_client::Bytes, String>),
    Posted(String, Result<Value, String>),
    /// The reply of a post of the Terminal card: its PTY (none for a create), the path and the
    /// reply (`crate::terminal_input`). No read follows it.
    #[cfg(feature = "terminal")]
    TerminalPosted(Option<String>, String, Result<Value, String>),
    /// One frame of the stream with this key and generation (`Host::open_stream`).
    StreamFrame(String, u64, Value),
    /// The stream with this key and generation ended: the error, if any.
    StreamClosed(String, u64, Option<String>),
    /// The reply of `Cmd::Input` with this tag.
    Input(u64, Result<Value, String>),
    /// The result of `Cmd::Drain`: none when there was nothing to run, else the item that now
    /// runs (its frames follow as `Ev::Frame`), or the id of the item (if known) and the error.
    Drained(String, Option<Result<Value, (Option<String>, String)>>),
    /// The files of a drop or a paste (`Host::read_files`).
    #[cfg(feature = "composer")]
    FilesRead(mn_composer::attach::ReadDone),
    /// The reply of `Cmd::Upload` with this tag.
    Uploaded(u64, Result<Value, String>),
}

/// A sender to `evs` that drops the replies of reads after `live` ends: a late failure of the old
/// backend must not hide a value of the new one. The ends of chat turns and posts still pass.
pub fn only_while(live: Arc<AtomicBool>, evs: Sender<Ev>, wake: Waker) -> Sender<Ev> {
    let (tx, rx) = std::sync::mpsc::channel();
    let pass = move || {
        for ev in rx {
            let read = matches!(ev, Ev::Sessions(_) | Ev::Got(..) | Ev::GotBytes(..) | Ev::Transcript(..) | Ev::Prefetched(..));
            if live.load(Ordering::Relaxed) || !read {
                if evs.send(ev).is_err() {
                    break;
                }
                wake();
            }
        }
    };
    let _ = std::thread::Builder::new().name("marionette-replies".into()).spawn(pass);
    tx
}

pub fn spawn(backend: Backend, cmds: Receiver<Cmd>, evs: Sender<Ev>, wake: Waker) {
    std::thread::Builder::new()
        .name("marionette-net".into())
        .spawn(move || {
            let lanes = Lanes::default();
            // The reads and the turns that come after a switch or a workspace change wait for it.
            let after = |keys: &[&str]| {
                let barrier = lanes.barrier(keys);
                move || barrier.wait(ORDER_WAIT)
            };
            // Runs `job` on its own thread, after the changes that `keys` name.
            let run = |keys: &[&str], job: Box<dyn FnOnce(&Backend, &dyn Fn(Ev)) + Send>| {
                let (wait, backend, send) = (after(keys), backend.clone(), sender(&evs, &wake));
                std::thread::spawn(move || {
                    wait();
                    job(&backend, &send);
                });
            };
            for cmd in cmds {
                match cmd {
                    Cmd::Sessions => {
                        let (wait, backend, send) = (after(&[lanes::SESSION]), backend.clone(), sender(&evs, &wake));
                        lanes.run("sessions", move || {
                            wait();
                            send(Ev::Sessions(backend.sessions()));
                        });
                    }
                    Cmd::Open(id) => {
                        read_transcript(&backend, &id, true, &evs, &wake);
                        let (backend, send) = (backend.clone(), sender(&evs, &wake));
                        lanes.run(lanes::SESSION, move || send(Ev::Switched(id.clone(), backend.switch(&id).err())));
                    }
                    Cmd::Reload(id) => read_transcript(&backend, &id, false, &evs, &wake),
                    Cmd::Prefetch(ids) => {
                        let queue = Arc::new(std::sync::Mutex::new(ids.into_iter()));
                        for _ in 0..2 {
                            let queue = queue.clone();
                            run(&[], Box::new(move |backend, send| {
                                loop {
                                    let Some(id) = queue.lock().ok().and_then(|mut q| q.next()) else { break };
                                    let res = backend.transcript(&id);
                                    send(Ev::Prefetched(id, res));
                                }
                            }));
                        }
                    }
                    Cmd::Create => {
                        let (backend, send) = (backend.clone(), sender(&evs, &wake));
                        lanes.run(lanes::SESSION, move || send(Ev::Created(backend.create())));
                    }
                    // Each read runs on its own thread, as the browser sends React's reads at
                    // once: a slow read (the model catalog) does not hold back a panel read. A
                    // read of a resource waits for the writes to it.
                    Cmd::Get(path) => {
                        let writes = lanes.barrier_where(|lane| lanes::writes(lane, &path));
                        run(&[lanes::SESSION], Box::new(move |backend, send| {
                            writes.wait(ORDER_WAIT);
                            // The backend refuses the device list without the current endpoint
                            // headers, and the client learns them from this read.
                            if path == "/api/devices" {
                                let _ = backend.get("/api/endpoint");
                            }
                            let res = backend.get(&path);
                            send(Ev::Got(path, res));
                        }));
                    }
                    Cmd::GetBytes(path) => run(&[lanes::SESSION], Box::new(move |backend, send| {
                        let res = backend.get_bytes(&path);
                        send(Ev::GotBytes(path, res));
                    })),
                    Cmd::Post { path, body } => {
                        let (wait, backend, send) = (after_session(&lanes, &path), backend.clone(), sender(&evs, &wake));
                        lanes.run(lanes::of_post(&path), move || {
                            wait.wait(ORDER_WAIT);
                            let res = backend.post(&path, &body);
                            send(Ev::Posted(path, res));
                        });
                    }
                    Cmd::PostOnly { path, body } => {
                        let (wait, backend) = (after_session(&lanes, &path), backend.clone());
                        lanes.run(lanes::of_post(&path), move || {
                            wait.wait(ORDER_WAIT);
                            if let Err(e) = backend.post(&path, &body) {
                                eprintln!("marionette: {e}");
                            }
                        });
                    }
                    Cmd::Input { tag, path, body } => {
                        let session = body["session_id"].as_str().unwrap_or_default().to_owned();
                        let (wait, backend, send) = (after(&[lanes::SESSION, &lanes::stop(&session)]), backend.clone(), sender(&evs, &wake));
                        lanes.run(lanes::input(&session), move || {
                            wait();
                            send(Ev::Input(tag, backend.post(&path, &body)));
                        });
                    }
                    Cmd::Drain { session, generation, skip } => {
                        let order = TurnOrder::of(&lanes, &session);
                        let (evs, wake) = (evs.clone(), wake.clone());
                        run(&[], Box::new(move |backend, send| {
                            if order.stopped() {
                                return send(Ev::Drained(session, None));
                            }
                            drain(backend, &session, generation, &skip, &order, &evs, &wake);
                        }));
                    }
                    Cmd::Watch { session, generation } => {
                        let (evs, wake) = (evs.clone(), wake.clone());
                        run(&[lanes::SESSION], Box::new(move |backend, _| watch(backend, &session, generation, &evs, &wake)));
                    }
                    Cmd::Results(session) => run(&[lanes::SESSION], Box::new(move |backend, send| {
                        send(Ev::Results(session, backend.get("/api/session/swarm-results")));
                    })),
                    // A Stop waits for nothing.
                    Cmd::Stop(id) => {
                        let (backend, send) = (backend.clone(), sender(&evs, &wake));
                        lanes.run(lanes::stop(&id), move || {
                            let res = backend.stop(&id);
                            send(Ev::Stopped(id, res));
                        });
                    }
                    Cmd::Upload { tag, name, mime, bytes } => run(&[], Box::new(move |backend, send| {
                        send(Ev::Uploaded(tag, backend.upload(&name, mime, &bytes)));
                    })),
                    Cmd::Send { session, generation, mode, text, literal, images, documents, retry_key } => {
                        let order = TurnOrder::of(&lanes, &session);
                        run(&[], Box::new(move |backend, send| {
                            if order.stopped() {
                                return send(Ev::StreamEnd(session, generation, None));
                            }
                            let joined = images.join("|");
                            let mut extra: Vec<(&str, &str)> = literal.as_deref().map(|l| ("original_text", l)).into_iter().collect();
                            if !joined.is_empty() {
                                extra.push(("images", &joined));
                            }
                            let docs = if documents.is_empty() { String::new() } else { Value::from(documents).to_string() };
                            if !docs.is_empty() {
                                extra.push(("documents", &docs));
                            }
                            if !retry_key.is_empty() {
                                extra.push(("retry_key", &retry_key));
                            }
                            let res = backend.turn(&session, mode, &text, &extra, |frame| {
                                send(Ev::Frame(session.clone(), generation, frame));
                                true
                            });
                            send(Ev::StreamEnd(session, generation, res.err()));
                        }));
                    }
                }
            }
        })
        .expect("spawn marionette-net thread");
}

/// The longest wait for an earlier request of another lane.
const ORDER_WAIT: std::time::Duration = std::time::Duration::from_secs(30);

fn sender(evs: &Sender<Ev>, wake: &Waker) -> impl Fn(Ev) + Send + 'static {
    let (evs, wake) = (evs.clone(), wake.clone());
    move |ev| {
        let _ = evs.send(ev);
        wake();
    }
}

/// A post waits for the switch before it: many posts mean the active session. A post in the lane
/// of the session has that order already, and a git command names its folder.
fn after_session(lanes: &Lanes, path: &str) -> Barrier {
    match lanes::of_post(path) == lanes::SESSION || path.starts_with(marionette_client::GIT_BRIDGE) {
        true => lanes.barrier(&[]),
        false => lanes.barrier(&[lanes::SESSION]),
    }
}

/// What a new turn waits for: the switch, the Stop of the turn before it, and the steers and queue
/// changes that the user made first.
struct TurnOrder {
    lanes: Lanes,
    stop: String,
    stops: u64,
    before: std::sync::Mutex<Option<Barrier>>,
}

impl TurnOrder {
    fn of(lanes: &Lanes, session: &str) -> Self {
        let (stop, input) = (lanes::stop(session), lanes::input(session));
        let before = lanes.barrier(&[lanes::SESSION, &stop, &input]);
        Self { stops: lanes.given(&stop), lanes: lanes.clone(), stop, before: Some(before).into() }
    }

    /// Waits for its turn. True when the user pressed Stop in that time: the turn must not start.
    fn stopped(&self) -> bool {
        if let Some(b) = self.before.lock().ok().and_then(|mut b| b.take()) {
            b.wait(ORDER_WAIT);
        }
        self.lanes.given(&self.stop) > self.stops
    }
}

/// The body of `Cmd::Drain`, on its own thread.
fn drain(backend: &Backend, session: &str, generation: u64, skip: &[String], order: &TurnOrder, evs: &Sender<Ev>, wake: &Waker) {
    let send = |ev: Ev| {
        let _ = evs.send(ev);
        wake();
    };
    let enc = marionette_client::encode;
    // A failed or loading read blocks the drain (`queueReadBlockedRef`).
    let Ok(list) = backend.get(&format!("/api/session/queue?session_id={}", enc(session))) else {
        return send(Ev::Drained(session.to_owned(), None));
    };
    let next = (list["ok"] == true && list["available"] != false).then(|| list["items"].get(0).cloned()).flatten();
    let Some(next) = next.filter(|n| n["id"].as_str().is_some_and(|id| !skip.iter().any(|s| s == id))) else {
        return send(Ev::Drained(session.to_owned(), None));
    };
    let id = next["id"].as_str().unwrap_or_default().to_owned();
    let fail = |e: String| Ev::Drained(session.to_owned(), Some(Err((Some(id.clone()), e))));
    if let Some(model) = next["model"].as_str().filter(|m| !m.is_empty()) {
        let swapped = backend.get(&format!("/api/pilot?model={}&session_id={}", enc(model), enc(session)));
        if !swapped.as_ref().is_ok_and(|v| v["ok"] != false && v["deferred"] != true) {
            // No handoff was tried: with no id, a later drain tries the item again.
            return send(Ev::Drained(session.to_owned(), Some(Err((None, "Queued model could not be selected. Input remains queued.".into())))));
        }
    }
    if order.stopped() {
        return send(Ev::Drained(session.to_owned(), None));
    }
    let handoff = match backend.post("/api/session/queue", &serde_json::json!({"handoff": id, "session_id": session})) {
        Ok(v) if v["ok"] == true => v["item"].clone(),
        Ok(v) => return send(fail(v["error"].as_str().unwrap_or("Queue handoff failed. Review your draft before sending again.").to_owned())),
        Err(e) => return send(fail(e)),
    };
    let (Some(input_id), Some(token)) = (handoff["input_id"].as_str(), handoff["handoff_token"].as_str()) else {
        return send(fail("Input handoff was not confirmed. Inspect saved inputs.".into()));
    };
    let text = next["text"].as_str().unwrap_or_default().to_owned();
    // The echo row needs the receipt of the item (its literal text and attachments).
    let receipt = list["receipts"].as_array().and_then(|r| r.iter().find(|r| r["id"] == next["id"])).cloned();
    let mut item = next.clone();
    item["receipt"] = receipt.unwrap_or(Value::Null);
    send(Ev::Drained(session.to_owned(), Some(Ok(item))));
    let extra = [("input_id", input_id), ("handoff_token", token)];
    let res = backend.chat_with(session, &text, &extra, |frame| {
        let _ = evs.send(Ev::Frame(session.to_owned(), generation, frame));
        wake();
        true
    });
    send(Ev::StreamEnd(session.to_owned(), generation, res.err()));
}

/// How far back the read of the block in flight looks: less than the ring holds (512).
const WATCH_BACK: u64 = 400;
/// The tries after a watch that broke while the turn still runs.
const WATCH_TRIES: u32 = 4;

/// The body of `Cmd::Watch`. The stored rows and the ring position come in one reply, so the
/// watch starts at the frame after them. The block that the model writes now is not in the rows:
/// its frames come again from the ring first. A turn with no ring (or a gap) shows the stored
/// rows, read each 2 s, until it ends.
fn watch(backend: &Backend, session: &str, generation: u64, evs: &Sender<Ev>, wake: &Waker) {
    let send = |ev: Ev| {
        let gone = evs.send(ev).is_err();
        wake();
        gone
    };
    let enc = marionette_client::encode(session);
    let runs = || backend.get(&format!("/api/session/state?session_id={enc}")).is_ok_and(|v| matches!(crate::live::runner(&v, session), "running" | "attaching"));
    let mut tries = 0;
    loop {
        let Ok(page) = backend.get(&marionette_client::transcript_path(session)) else { break };
        let rows = page["display"].as_array().cloned().unwrap_or_default();
        if send(Ev::Attached(session.to_owned(), generation, rows)) {
            return;
        }
        let (ring, cursor) = (page["ring"]["generation"].as_u64(), page["ring"]["cursor"].as_u64());
        let (Some(ring), Some(cursor)) = (ring, cursor) else {
            std::thread::sleep(std::time::Duration::from_secs(2));
            if !runs() {
                break;
            }
            continue;
        };
        let path = |since: u64| format!("/api/chat/events?session={enc}&since={since}&generation={ring}");
        if let Ok(v) = backend.get(&path(cursor.saturating_sub(WATCH_BACK)))
            && v["ok"] == true
        {
            let before: Vec<Value> = v["events"].as_array().into_iter().flatten().filter(|e| e["cursor"].as_u64().is_some_and(|c| c <= cursor)).cloned().collect();
            for frame in crate::live::open_block(&before) {
                send(Ev::Frame(session.to_owned(), generation, frame));
            }
        }
        let mut ended = false;
        let _ = backend.stream(&format!("{}&watch=1", path(cursor)), |frame| {
            let kind = frame["kind"].as_str().unwrap_or("").to_owned();
            if kind == "done" || kind == "ring_miss" {
                return false;
            }
            ended = crate::live::terminal(&frame);
            send(Ev::Frame(session.to_owned(), generation, frame));
            !ended
        });
        if ended {
            send(Ev::StreamEnd(session.to_owned(), generation, None));
            return;
        }
        tries += 1;
        if tries >= WATCH_TRIES || !runs() {
            break;
        }
        std::thread::sleep(std::time::Duration::from_millis(300));
    }
    send(Ev::Detached(session.to_owned(), generation));
}

/// Reads the transcript of `id` on its own thread and sends `Ev::Transcript`
/// (`loadTranscriptWithRetry`): a failed read tries 4 times in all. When all fail, the error goes
/// out, and two more rounds follow after 2 s and 4 s. The first read of a chat that opens also
/// reads an empty reply again: the backend can attach it late.
fn read_transcript(backend: &Backend, id: &str, opens: bool, evs: &Sender<Ev>, wake: &Waker) {
    let (backend, id, evs, wake) = (backend.clone(), id.to_owned(), evs.clone(), wake.clone());
    std::thread::spawn(move || {
        let nap = |ms: u64| std::thread::sleep(std::time::Duration::from_millis(ms));
        let send = |res| {
            let _ = evs.send(Ev::Transcript(id.clone(), res));
            wake();
        };
        for round in 0..3 {
            nap(2000 * round);
            let mut last = None;
            let mut shown = false;
            for attempt in 0..4 {
                match backend.transcript(&id) {
                    Ok(rows) if rows.is_empty() && opens => {
                        // The empty chat shows now. A later reply with rows replaces it.
                        if !shown {
                            send(Ok(rows));
                            shown = true;
                        }
                        last = None;
                        nap(200 * (attempt + 1));
                    }
                    Ok(rows) => return send(Ok(rows)),
                    Err(e) => {
                        last = Some(e);
                        nap(250 * (attempt + 1));
                    }
                }
            }
            match last {
                None => return,
                Some(e) if round == 0 => send(Err(e)),
                Some(_) => {}
            }
        }
    });
}

/// Runs the SSE stream at `path` on its own thread. Each frame goes back as
/// `Ev::StreamFrame(key, generation, frame)`, in order, and the end as `Ev::StreamClosed`. When
/// `stop` is set, the thread sends no more frames and ends at the next frame from the backend.
/// The terminal stream sends an observation frame at least each second, so its thread ends
/// within a second.
pub fn stream(backend: Backend, key: String, generation: u64, path: String, stop: Arc<AtomicBool>, evs: Sender<Ev>, wake: Option<Waker>) {
    let wake = move || {
        if let Some(w) = &wake {
            w();
        }
    };
    let spawned = std::thread::Builder::new().name("marionette-stream".into()).spawn(move || {
        let res = backend.stream(&path, |frame| {
            if stop.load(Ordering::Relaxed) {
                return false;
            }
            let _ = evs.send(Ev::StreamFrame(key.clone(), generation, frame));
            wake();
            true
        });
        let _ = evs.send(Ev::StreamClosed(key, generation, res.err()));
        wake();
    });
    if let Err(e) = spawned {
        eprintln!("marionette: stream thread: {e}");
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    use std::sync::mpsc::{Receiver, channel};
    use std::time::Duration;

    #[test]
    fn late_reads_of_an_old_backend_do_not_count() {
        let (tx, rx) = channel();
        let live = Arc::new(AtomicBool::new(true));
        let old = only_while(live.clone(), tx, Arc::new(|| {}));
        old.send(Ev::Got("/api/usage".into(), Err("1".into()))).unwrap();
        assert!(matches!(rx.recv_timeout(Duration::from_secs(5)), Ok(Ev::Got(_, Err(e))) if e == "1"));
        live.store(false, Ordering::Relaxed);
        old.send(Ev::Got("/api/usage".into(), Err("2".into()))).unwrap();
        old.send(Ev::StreamEnd("a".into(), 1, None)).unwrap();
        assert!(matches!(rx.recv_timeout(Duration::from_secs(5)), Ok(Ev::StreamEnd(..))), "the end of a turn passes");
    }

    #[test]
    fn a_failed_model_switch_does_not_count_as_a_try() {
        let fixtures = serde_json::json!({
            "/api/session/queue": {"ok": true, "items": [{"id": "q1", "text": "hi", "model": "m"}]},
            "/api/pilot": {"ok": true, "deferred": true},
        });
        let b = Backend { base: "http://127.0.0.1:9".into(), token: String::new(), fixtures: Some(Arc::new(fixtures)), fixtures_only: None };
        let ((tx, rx), wake) = (channel(), Arc::new(|| {}) as Waker);
        drain(&b, "s", 1, &[], &TurnOrder::of(&Lanes::default(), "s"), &tx, &wake);
        assert!(matches!(rx.try_recv(), Ok(Ev::Drained(_, Some(Err((None, _)))))));
    }

    const HANG: Duration = Duration::from_secs(20);

    /// A backend that tells the first line of each request, and that answers a request whose line
    /// has `slow` only when the sender gives a word.
    fn backend(slow: &'static str) -> (Backend, Receiver<String>, Sender<()>) {
        let l = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://{}", l.local_addr().unwrap());
        let ((line_tx, lines), (go, held)) = (channel(), channel::<()>());
        let held = Arc::new(std::sync::Mutex::new(held));
        std::thread::spawn(move || {
            for c in l.incoming() {
                let (Ok(mut c), line_tx, held) = (c, line_tx.clone(), held.clone()) else { return };
                std::thread::spawn(move || {
                    let mut buf = [0u8; 8192];
                    let n = c.read(&mut buf).unwrap_or(0);
                    let line = String::from_utf8_lossy(&buf[..n]).lines().next().unwrap_or("").replace(" HTTP/1.1", "");
                    let _ = line_tx.send(line.clone());
                    if line.contains(slow) {
                        let _ = held.lock().unwrap().recv();
                    }
                    let _ = write!(c, "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 11\r\nConnection: close\r\n\r\n{{\"ok\":true}}");
                });
            }
        });
        (Backend::new(base, "t"), lines, go)
    }

    #[test]
    fn an_empty_chat_shows_after_a_failed_read() {
        let l = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let b = Backend::new(format!("http://{}", l.local_addr().unwrap()), "t");
        std::thread::spawn(move || {
            for (n, c) in l.incoming().enumerate() {
                let Ok(mut c) = c else { return };
                let _ = c.read(&mut [0u8; 8192]);
                let status = if n == 0 { "500 Internal Server Error" } else { "200 OK" };
                let _ = write!(c, "HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: 14\r\nConnection: close\r\n\r\n{{\"display\":[]}}");
            }
        });
        let (tx, rx) = channel();
        read_transcript(&b, "s", true, &tx, &(Arc::new(|| {}) as Waker));
        drop(tx);
        assert!(matches!(rx.recv_timeout(HANG), Ok(Ev::Transcript(_, Ok(rows))) if rows.is_empty()));
    }

    fn start(b: Backend) -> (Sender<Cmd>, Receiver<Ev>) {
        let ((tx, rx), (ev_tx, evs)) = (channel(), channel());
        spawn(b, rx, ev_tx, Arc::new(|| {}));
        (tx, evs)
    }

    fn send(session: &str) -> Cmd {
        Cmd::Send { session: session.into(), generation: 1, mode: TurnMode::Chat, text: "hi".into(), literal: None, images: Vec::new(), documents: Vec::new(), retry_key: String::new() }
    }

    /// A compaction runs: Stop, a chat switch, a prompt and the reads go out at once.
    #[test]
    fn a_slow_post_holds_nothing_back() {
        let (b, lines, go) = backend("/api/session/compact");
        let (cmds, _evs) = start(b);
        let _ = cmds.send(Cmd::Post { path: "/api/session/compact".into(), body: Value::Null });
        assert_eq!(lines.recv_timeout(HANG).unwrap(), "POST /api/session/compact");
        for (cmd, line) in [
            (Cmd::Stop("s".into()), "POST /api/session/interrupt"),
            (Cmd::Get("/api/session/state".into()), "GET /api/session/state"),
            (Cmd::Create, "POST /api/sessions/create"),
            (send("s"), "GET /api/chat?message=hi&session_id=s"),
        ] {
            let _ = cmds.send(cmd);
            assert_eq!(lines.recv_timeout(HANG).unwrap(), line);
        }
        drop(go);
    }

    /// A prompt right after a Stop waits for it, or the Stop ends the new turn. A read of a
    /// resource waits for the write to it.
    #[test]
    fn the_order_that_matters_stays() {
        for (first, slow, then, line) in [
            (Cmd::Stop("s".into()), "/api/session/interrupt", send("s"), "GET /api/chat"),
            (Cmd::Post { path: "/api/worktrees/remove".into(), body: Value::Null }, "/api/worktrees/remove", Cmd::Get("/api/worktrees?op=2".into()), "GET /api/worktrees?op=2"),
        ] {
            let (b, lines, go) = backend(slow);
            let (cmds, _evs) = start(b);
            let _ = cmds.send(first);
            assert!(lines.recv_timeout(HANG).unwrap().contains(slow));
            let _ = cmds.send(then);
            assert!(lines.recv_timeout(Duration::from_millis(80)).is_err());
            let _ = go.send(());
            assert!(lines.recv_timeout(HANG).unwrap().starts_with(line));
        }
    }

    /// A Stop while the prompt still waits for the switch: the turn does not start.
    #[test]
    fn a_stop_before_the_turn_starts_ends_it() {
        let (b, lines, go) = backend("/api/sessions/create");
        let (cmds, evs) = start(b);
        let _ = cmds.send(Cmd::Create);
        let _ = lines.recv_timeout(HANG);
        let _ = cmds.send(send("s"));
        let _ = cmds.send(Cmd::Stop("s".into()));
        assert_eq!(lines.recv_timeout(HANG).unwrap(), "POST /api/session/interrupt");
        let _ = go.send(());
        let end = std::iter::from_fn(|| evs.recv_timeout(HANG).ok()).find_map(|e| if let Ev::StreamEnd(_, _, err) = e { Some(err) } else { None });
        assert_eq!(end, Some(None));
        assert!(lines.try_iter().all(|l| !l.contains("/api/chat")));
    }
}
