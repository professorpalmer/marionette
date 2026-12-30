//! The speech model of the local dictation helper (`apps/speech`): one download, when the user asks
//! for it. It is Cohere Transcribe 2 Nano (Apache-2.0), converted by handy-computer.
//!
//! [`sync`] puts the state in `shell.local[mn_access::voice::MODEL]`:
//! `{"state": "loading" | "ready" | "failed", "percent": 42, "error": "..."}`.

use std::path::{Path, PathBuf};
use std::sync::Mutex;

use mn_updater::Source;
use mn_updater::sha256::Sha256;
use rune::Waker;
use serde_json::{Value, json};

const NAME: &str = "cohere-transcribe-2.0-nano-Q4_K_M.gguf";
const URL: &str = "https://huggingface.co/handy-computer/cohere-transcribe-2.0-nano-gguf/resolve/e964315c3683c5c767418452ccce0819f455ac11/cohere-transcribe-2.0-nano-Q4_K_M.gguf";
const SHA256: &str = "96685bb54510d43e6cd7c729d02931a232466721cc4de3cec5d5d4f3438bcf81";
const SIZE: u64 = 334_728_224;

/// The state that the app has not given out yet, and whether a download runs.
static NEWS: Mutex<Option<Value>> = Mutex::new(None);
static RUNS: Mutex<bool> = Mutex::new(false);

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

fn folder() -> PathBuf {
    crate::launch::home().join(".pmharness").join("models").join("speech")
}

/// The model file, when the whole file is there. A download gets this name after its check only.
pub fn file() -> Option<PathBuf> {
    let path = folder().join(NAME);
    std::fs::metadata(&path).is_ok_and(|m| m.len() == SIZE).then_some(path)
}

fn tell(news: Value, waker: Option<&Waker>) {
    *lock(&NEWS) = Some(news);
    if let Some(w) = waker {
        w();
    }
}

/// Starts the download on a thread, unless one runs or the file is there.
pub fn download(waker: Option<Waker>) {
    if file().is_some() {
        return tell(json!({"state": "ready"}), waker.as_ref());
    }
    if std::mem::replace(&mut *lock(&RUNS), true) {
        return;
    }
    tell(json!({"state": "loading", "percent": 0}), waker.as_ref());
    std::thread::spawn(move || {
        let shown = std::cell::Cell::new(0);
        let result = Source::parse(URL).and_then(|from| {
            fetch(&from, &folder(), (NAME, SIZE, SHA256), &|done, size| {
                let percent = done * 100 / size.max(1);
                if shown.replace(percent) != percent {
                    tell(json!({"state": "loading", "percent": percent}), waker.as_ref());
                }
            })
        });
        *lock(&RUNS) = false;
        match result {
            Ok(()) => tell(json!({"state": "ready"}), waker.as_ref()),
            Err(e) => tell(json!({"state": "failed", "error": e}), waker.as_ref()),
        }
    });
}

/// Downloads to a file of its own, checks it, and gives it the name.
fn fetch(from: &Source, dir: &Path, (name, size, sha256): (&str, u64, &str), progress: &dyn Fn(u64, u64)) -> Result<(), String> {
    let failed = |e: std::io::Error| format!("{}: {e}", dir.display());
    std::fs::create_dir_all(dir).map_err(failed)?;
    // What an app that ended in a download left behind.
    for old in std::fs::read_dir(dir).map_err(failed)?.flatten().filter(|f| f.file_name().to_string_lossy().ends_with(".part")) {
        let _ = std::fs::remove_file(old.path());
    }
    let part = dir.join(format!("{name}.{}.part", crate::sends::new_key()));
    let result = (|| {
        from.download(&part, size, progress)?;
        if hash(&part).map_err(failed)? != sha256 {
            return Err("The file did not arrive whole.".into());
        }
        std::fs::rename(&part, dir.join(name)).map_err(failed)
    })();
    if result.is_err() {
        let _ = std::fs::remove_file(&part);
    }
    result
}

fn hash(path: &Path) -> std::io::Result<String> {
    use std::io::Read;
    let (mut file, mut sum, mut buf) = (std::fs::File::open(path)?, Sha256::default(), vec![0; 1 << 20]);
    loop {
        match file.read(&mut buf)? {
            0 => return Ok(sum.hex()),
            n => sum.update(&buf[..n]),
        }
    }
}

/// Runs in each app poll. True when it changed the shell.
pub fn sync(shell: &mut marionette_ui::Shell) -> bool {
    let Some(news) = lock(&NEWS).take() else { return false };
    shell.local.insert(mn_access::voice::MODEL.into(), news);
    true
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_model_gets_its_name_only_when_it_is_whole() {
        let root = std::env::temp_dir().join(format!("mn-model-{}", crate::sends::new_key()));
        let dir = root.join("speech");
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(root.join("from"), "abc").unwrap();
        std::fs::write(dir.join("m.old.part"), "a").unwrap();
        let from = Source::File(root.join("from"));
        let good = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad";
        assert!(fetch(&from, &dir, ("m", 3, &good.replace('b', "c")), &|_, _| {}).is_err());
        assert_eq!(std::fs::read_dir(&dir).unwrap().count(), 0);
        fetch(&from, &dir, ("m", 3, good), &|_, _| {}).unwrap();
        let names: Vec<_> = std::fs::read_dir(&dir).unwrap().flatten().map(|f| f.file_name()).collect();
        assert_eq!(names, ["m"]);
        let _ = std::fs::remove_dir_all(&root);
    }
}
