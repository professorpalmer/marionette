//! The way of a key from Ghostty to the shell.
//!
//! 1. Ghostty encodes a key on its own worker thread. [`Keys`] takes the bytes when they are
//!    ready and wakes the app: the worker itself wakes nobody for them.
//! 2. [`Outbox`] posts the bytes one write at a time. Bytes that come while a write waits for its
//!    receipt join the next write, so a fast typist does not make a queue of posts.
//!
//! The rules of [`Outbox`]: the bytes go in the order of the keys, each byte goes in one write
//! only, and no write goes twice. A write with no receipt is not sent again, because the shell can
//! have its bytes already.

use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, channel};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use rune::Waker;
use serde_json::Value;
use terminal::StreamHandle;

use crate::policy::{self, Receipt};

/// How long [`Keys`] looks for the bytes of a key. Ghostty needs less than 1 ms, but a busy
/// computer can hold its thread back. A key such as Shift gives no bytes at all.
const WATCH: Duration = Duration::from_millis(50);
/// The first and the longest pause between two looks.
const FIRST_NAP: Duration = Duration::from_micros(20);
const LAST_NAP: Duration = Duration::from_millis(2);

/// The bytes that Ghostty encoded and that the app did not take yet.
struct Encoded {
    handle: StreamHandle,
    /// The lock is held while the bytes move, so two readers never change their order.
    bytes: Mutex<Vec<u8>>,
}

impl Encoded {
    /// Moves the new bytes of Ghostty behind the older ones.
    fn pull(&self) -> (MutexGuard<'_, Vec<u8>>, bool) {
        let mut bytes = self.bytes.lock().unwrap_or_else(|e| e.into_inner());
        let new = self.handle.take_written();
        bytes.extend_from_slice(&new);
        (bytes, !new.is_empty())
    }
}

/// The bytes of one terminal, with the thread that waits for them. The thread ends with it.
pub struct Keys {
    encoded: Arc<Encoded>,
    kicks: Sender<()>,
}

impl Keys {
    pub fn new(handle: StreamHandle, waker: Option<Waker>) -> Self {
        let (kicks, rx) = channel();
        let encoded = Arc::new(Encoded { handle, bytes: Mutex::default() });
        if let Some(waker) = waker {
            let encoded = encoded.clone();
            let spawned = std::thread::Builder::new().name("terminal-keys".into()).spawn(move || watch(&encoded, &rx, &waker));
            if let Err(e) = spawned {
                eprintln!("marionette: terminal key thread: {e}");
            }
        }
        Self { encoded, kicks }
    }

    /// Ghostty got something that it answers with bytes: a key, a paste, or program output with a
    /// query in it.
    pub fn kick(&self) {
        let _ = self.kicks.send(());
    }

    /// All bytes so far, oldest first.
    pub fn take(&self) -> Vec<u8> {
        std::mem::take(&mut *self.encoded.pull().0)
    }
}

fn watch(encoded: &Encoded, kicks: &Receiver<()>, wake: &Waker) {
    while kicks.recv().is_ok() {
        let (mut nap, mut end) = (FIRST_NAP, Instant::now() + WATCH);
        while Instant::now() < end {
            let new = encoded.pull().1;
            if new {
                wake();
            }
            match kicks.recv_timeout(nap) {
                Ok(()) => (nap, end) = (FIRST_NAP, Instant::now() + WATCH),
                Err(RecvTimeoutError::Timeout) => nap = (nap * 2).min(LAST_NAP),
                Err(RecvTimeoutError::Disconnected) => return,
            }
        }
    }
}

/// One write that goes to the backend.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Write {
    /// The submission id: the backend gives it back in the receipt.
    pub id: String,
    pub data: String,
}

/// The write that waits for its receipt.
#[derive(Debug)]
struct Flight {
    id: String,
    pty: String,
    bytes: usize,
    at: f64,
}

/// The input of one PTY: the bytes that wait, the one write in flight, and the last receipt.
#[derive(Default)]
pub struct Outbox {
    waiting: Vec<u8>,
    flight: Option<Flight>,
    /// The count of writes: each write has its own submission id. A new PTY goes on counting.
    writes: u64,
    receipt: Receipt,
}

impl Outbox {
    /// A new terminal: nothing of the old one goes to it.
    pub fn reset(&mut self) {
        *self = Self { writes: self.writes, ..Self::default() };
    }

    /// Adds input behind the input that waits.
    pub fn push(&mut self, bytes: &[u8]) {
        self.waiting.extend_from_slice(bytes);
    }

    /// The next write to `pty`: all bytes that wait, or none while a write is in flight.
    pub fn next(&mut self, pty: &str, now: f64) -> Option<Write> {
        if self.flight.is_some() || self.waiting.is_empty() {
            return None;
        }
        // The post carries a string. Ghostty encodes keys as UTF-8.
        let data = String::from_utf8_lossy(&std::mem::take(&mut self.waiting)).into_owned();
        self.writes += 1;
        let id = format!("{pty}-{}", self.writes);
        self.flight = Some(Flight { id: id.clone(), pty: pty.to_owned(), bytes: data.len(), at: now });
        self.receipt = Receipt::Pending;
        Some(Write { id, data })
    }

    /// Takes the reply of a write. False: the reply belongs to another write.
    ///
    /// After a write that failed, the input that waits is dropped. Its first bytes are the rest
    /// of a line whose start is lost, and a Return in it would run that half line.
    pub fn reply(&mut self, reply: &Result<Value, String>) -> bool {
        let Some(f) = &self.flight else { return false };
        self.receipt = match reply {
            Ok(v) if v["submission_id"].as_str() != Some(f.id.as_str()) => return false,
            Ok(v) if policy::receipt_ok(v, &f.pty, &f.id, f.bytes) => Receipt::Accepted,
            Ok(_) => Receipt::NotConfirmed,
            Err(e) => {
                let body = marionette_client::error_body(e);
                // The error body names its write. An error with no body is of the transport, and
                // only one write is in flight.
                if !policy::write_error_is_for(body.as_ref(), &f.id, false) {
                    return false;
                }
                policy::refusal(body.as_ref())
            }
        };
        self.flight = None;
        if self.receipt != Receipt::Accepted {
            self.waiting.clear();
        }
        true
    }

    pub fn receipt(&self) -> Receipt {
        self.receipt
    }

    /// When the write in flight left (s).
    pub fn sent_at(&self) -> Option<f64> {
        self.flight.as_ref().map(|f| f.at)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn ok(w: &Write, pty: &str) -> Result<Value, String> {
        Ok(json!({"id": pty, "submission_id": w.id, "accepted_bytes": w.data.len(), "ok": true}))
    }

    #[test]
    fn keys_that_wait_join_one_write_in_order() {
        let mut o = Outbox::default();
        o.push(b"l");
        let first = o.next("p", 0.0).unwrap();
        assert_eq!(first, Write { id: "p-1".into(), data: "l".into() });
        for k in ["s", " ", "\u{e9}", "\r"] {
            o.push(k.as_bytes());
            assert_eq!(o.next("p", 0.1), None, "one write at a time");
        }
        assert!(o.reply(&ok(&first, "p")));
        let second = o.next("p", 0.2).unwrap();
        assert_eq!(second, Write { id: "p-2".into(), data: "s \u{e9}\r".into() });
        assert!(o.reply(&ok(&second, "p")));
        assert_eq!((o.next("p", 0.3), o.receipt()), (None, Receipt::Accepted));
    }

    #[test]
    fn each_byte_goes_one_time_whatever_the_replies_do() {
        // Keys and replies in a mixed order, with each reply given twice.
        let (mut o, mut typed, mut sent) = (Outbox::default(), String::new(), String::new());
        let mut open: Option<Write> = None;
        for i in 0..500u32 {
            let key = char::from(b'a' + (i % 26) as u8).to_string();
            typed.push_str(&key);
            o.push(key.as_bytes());
            if i % 7 == 0 && let Some(w) = open.take() {
                assert!(o.reply(&ok(&w, "p")));
                assert!(!o.reply(&ok(&w, "p")), "a second reply does nothing");
            }
            if let Some(w) = o.next("p", 0.0) {
                sent.push_str(&w.data);
                open = Some(w);
            }
        }
        o.reply(&ok(&open.unwrap(), "p"));
        sent.push_str(&o.next("p", 0.0).map(|w| w.data).unwrap_or_default());
        assert_eq!(sent, typed);
    }

    #[test]
    fn a_reply_of_another_write_does_not_close_this_one() {
        let mut o = Outbox::default();
        o.push(b"a");
        let old = o.next("p", 0.0).unwrap();
        o.reset();
        o.push(b"b");
        let new = o.next("q", 1.0).unwrap();
        assert_eq!(new.id, "q-2", "the count goes on");
        assert!(!o.reply(&ok(&old, "p")));
        assert_eq!((o.receipt(), o.sent_at()), (Receipt::Pending, Some(1.0)));
        assert!(o.reply(&ok(&new, "q")));
    }

    #[test]
    fn a_failed_write_is_not_sent_again_and_drops_the_rest_of_the_line() {
        let mut o = Outbox::default();
        o.push(b"rm -rf old");
        o.next("p", 0.0).unwrap();
        o.push(b"/cache\r");
        assert!(o.reply(&Err("POST /api/terminal/write: timeout".into())));
        assert_eq!(o.receipt(), Receipt::Unknown);
        assert_eq!(o.next("p", 1.0), None);
        // The next key goes out as normal.
        o.push(b"x");
        assert_eq!(o.next("p", 2.0).unwrap().data, "x");
    }

    #[test]
    fn a_receipt_for_fewer_bytes_is_not_a_confirmation() {
        let mut o = Outbox::default();
        o.push(b"abc");
        let w = o.next("p", 0.0).unwrap();
        assert!(o.reply(&Ok(json!({"id": "p", "submission_id": w.id, "accepted_bytes": 2, "ok": true}))));
        assert_eq!(o.receipt(), Receipt::NotConfirmed);
    }
}
