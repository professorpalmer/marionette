//! A loopback server for the bytes of an open PDF.
//!
//! React loads a PDF from `api.fileRawUrl(path)`, so the Chromium viewer titles it after the
//! last part of the URL path: "raw". The engine tab cannot use the backend URL: it has no token,
//! and a fixture reply has no server. So the client serves the bytes that it already read, at a
//! URL of the same path shape: `http://127.0.0.1:<port>/api/file/raw?path=<path>&k=<key>&v=<n>`.
//!
//! - The server listens on 127.0.0.1 only, on a free port.
//! - Each request must hold the random key of this process. Other local processes cannot guess it.
//! - It serves only the files that [`url`] put in, until [`forget`] takes them out.
//! - `v` changes when the bytes change, so the engine reads them again.

use std::collections::HashMap;
use std::hash::BuildHasher;
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use marionette_client::encode;

type Files = Arc<Mutex<HashMap<String, Arc<Vec<u8>>>>>;

/// The most requests that run at the same time. A request over this number gets no answer.
const MAX_REQUESTS: usize = 8;
/// How often the listener looks for a connection, and for an empty file list.
const ACCEPT_STEP: Duration = Duration::from_millis(50);

#[derive(Clone)]
struct Server {
    port: u16,
    key: String,
    /// The bytes of each served file, by its encoded path.
    files: Files,
}

/// The running server. The listener clears it and stops when no file is served.
static SERVER: Mutex<Option<Server>> = Mutex::new(None);

fn start() -> Option<Server> {
    let listener = TcpListener::bind(("127.0.0.1", 0)).ok()?;
    listener.set_nonblocking(true).ok()?;
    let port = listener.local_addr().ok()?.port();
    let seed = std::collections::hash_map::RandomState::new();
    let key = format!("{:016x}{:016x}", seed.hash_one(1u8), seed.hash_one(2u8));
    let server = Server { port, key, files: Arc::default() };
    let s = server.clone();
    std::thread::Builder::new().name("mn-editor-pdf".into()).spawn(move || listen(listener, s)).ok()?;
    Some(server)
}

fn listen(listener: TcpListener, s: Server) {
    let running = Arc::new(AtomicUsize::new(0));
    loop {
        match listener.accept() {
            Ok((stream, _)) => {
                if running.load(Ordering::Acquire) >= MAX_REQUESTS {
                    continue;
                }
                let _ = stream.set_nonblocking(false);
                running.fetch_add(1, Ordering::AcqRel);
                let (k, f, r) = (s.key.clone(), s.files.clone(), running.clone());
                let spawned = std::thread::Builder::new().name("mn-editor-pdf-req".into()).spawn(move || {
                    answer(stream, &k, &f);
                    r.fetch_sub(1, Ordering::AcqRel);
                });
                if spawned.is_err() {
                    running.fetch_sub(1, Ordering::AcqRel);
                }
            }
            Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                // Stop when no file is served. `url` holds the same lock while it adds a file,
                // so a file cannot go to a server that stops.
                let Ok(mut slot) = SERVER.lock() else { return };
                let empty = s.files.lock().map_or(true, |f| f.is_empty());
                if empty && slot.as_ref().is_some_and(|cur| cur.port == s.port) {
                    *slot = None;
                    return;
                }
                drop(slot);
                std::thread::sleep(ACCEPT_STEP);
            }
            Err(_) => std::thread::sleep(ACCEPT_STEP),
        }
    }
}

/// The URL of `data` as the file `path`. None when the server cannot start.
pub fn url(path: &str, data: &Arc<Vec<u8>>) -> Option<String> {
    let mut slot = SERVER.lock().ok()?;
    if slot.is_none() {
        *slot = start();
    }
    let s = slot.as_ref()?;
    let enc = encode(path);
    s.files.lock().ok()?.insert(enc.clone(), data.clone());
    // The address of the shared bytes: a new read of the file gives a new value.
    let v = Arc::as_ptr(data) as usize;
    Some(format!("http://127.0.0.1:{}/api/file/raw?path={enc}&k={}&v={v:x}", s.port, s.key))
}

/// Stops the serving of `path`.
pub fn forget(path: &str) {
    let files = SERVER.lock().ok().and_then(|slot| slot.as_ref().map(|s| s.files.clone()));
    if let Some(files) = files
        && let Ok(mut files) = files.lock()
    {
        files.remove(&encode(path));
    }
}

fn answer(mut stream: TcpStream, key: &str, files: &Files) {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
    let mut buf = Vec::with_capacity(1024);
    let mut chunk = [0u8; 1024];
    while !buf.windows(4).any(|w| w == b"\r\n\r\n") && buf.len() < 16 * 1024 {
        match stream.read(&mut chunk) {
            Ok(0) | Err(_) => return,
            Ok(n) => buf.extend_from_slice(&chunk[..n]),
        }
    }
    let head = String::from_utf8_lossy(&buf);
    let line = head.lines().next().unwrap_or_default();
    let mut parts = line.split(' ');
    let (method, target) = (parts.next().unwrap_or_default(), parts.next().unwrap_or_default());
    let data = lookup(target, key, files).filter(|_| matches!(method, "GET" | "HEAD"));
    let _ = match data {
        Some(data) => {
            let head = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/pdf\r\nContent-Length: {}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",
                data.len()
            );
            stream.write_all(head.as_bytes()).and_then(|()| if method == "GET" { stream.write_all(&data) } else { Ok(()) })
        }
        None => stream.write_all(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"),
    };
}

/// The bytes that the request target names, when it holds the key.
fn lookup(target: &str, key: &str, files: &Files) -> Option<Arc<Vec<u8>>> {
    let query = target.strip_prefix("/api/file/raw?")?;
    let param = |name: &str| query.split('&').find_map(|p| p.strip_prefix(name)?.strip_prefix('='));
    if !same(param("k")?.as_bytes(), key.as_bytes()) {
        return None;
    }
    files.lock().ok()?.get(param("path")?).cloned()
}

/// Compares the key in a time that does not depend on where the bytes differ.
fn same(a: &[u8], b: &[u8]) -> bool {
    a.len() == b.len() && a.iter().zip(b).fold(0u8, |acc, (x, y)| acc | (x ^ y)) == 0
}

#[cfg(test)]
mod tests {
    use super::*;

    fn get(url: &str) -> (String, Vec<u8>) {
        let rest = url.strip_prefix("http://").unwrap();
        let (host, target) = rest.split_at(rest.find('/').unwrap());
        let mut s = TcpStream::connect(host).unwrap();
        write!(s, "GET {target} HTTP/1.1\r\nHost: {host}\r\n\r\n").unwrap();
        let mut out = Vec::new();
        s.read_to_end(&mut out).unwrap();
        let at = out.windows(4).position(|w| w == b"\r\n\r\n").unwrap();
        (String::from_utf8_lossy(&out[..at]).into_owned(), out[at + 4..].to_vec())
    }

    #[test]
    fn serves_the_bytes_only_with_the_key_and_until_forget() {
        let data = Arc::new(b"%PDF-1.4 test".to_vec());
        let u = url("docs/a b.pdf", &data).unwrap();
        assert!(u.contains("/api/file/raw?path="), "{u}");
        let (head, body) = get(&u);
        assert!(head.starts_with("HTTP/1.1 200") && head.contains("application/pdf"), "{head}");
        assert_eq!(body, *data);
        let key = SERVER.lock().unwrap().as_ref().unwrap().key.clone();
        let (head, _) = get(&u.replace(&key, "0000"));
        assert!(head.starts_with("HTTP/1.1 404"), "{head}");
        forget("docs/a b.pdf");
        // With no file left, the listener stops and frees its port.
        let stopped = (0..40).any(|_| {
            std::thread::sleep(Duration::from_millis(50));
            SERVER.lock().unwrap().is_none()
        });
        assert!(stopped);
        assert!(TcpStream::connect(u.strip_prefix("http://").unwrap().split('/').next().unwrap()).is_err());
    }

    #[test]
    fn the_key_check_needs_every_byte() {
        assert!(same(b"abcd", b"abcd"));
        assert!(!same(b"abcd", b"abce"));
        assert!(!same(b"abc", b"abcd"));
    }
}
