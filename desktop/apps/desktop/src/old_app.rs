//! One time, at the first start after the switch from the Electron app: copies what its window kept
//! in the Chromium storage (`localStorage`) into the storage file of this app. The key names and the
//! shapes are the same. A value that this app has already stays.

use std::path::{Path, PathBuf};

use marionette_ui::board::Storage;
use serde_json::{Map, Value};

use crate::drafts::{MAX_STORED_DRAFTS, STORE_KEY};
use crate::host::{parse_storage, write_storage};

/// In the storage file when the copy was tried. It is written before the copy, so an old store that
/// cannot be read costs one start at most.
const DONE: &str = "marionette-rune.oldStorage";

/// The Electron user data folder.
fn data_dir() -> Option<PathBuf> {
    let var = |name| std::env::var_os(name).map(PathBuf::from).filter(|p| p.is_absolute());
    let base = if cfg!(windows) {
        var("APPDATA")?
    } else if cfg!(target_os = "macos") {
        marionette_client::home()?.join("Library/Application Support")
    } else {
        var("XDG_CONFIG_HOME").or_else(|| Some(marionette_client::home()?.join(".config")))?
    };
    Some(base.join("Marionette"))
}

pub fn take_over(file: &Path) {
    if let Some(dir) = data_dir() {
        copy(&dir.join("Local Storage").join("leveldb"), file);
    }
}

fn copy(store: &Path, file: &Path) {
    let mut now = std::fs::read_to_string(file).map(|t| parse_storage(&t)).unwrap_or_default();
    if now.contains_key(DONE) || !store.is_dir() {
        return;
    }
    // The Linux updater starts this app while the old one closes, and it writes its last values then.
    for _ in 0..100 {
        if closed(store) {
            break;
        }
        std::thread::sleep(std::time::Duration::from_millis(100));
    }
    now.insert(DONE.into(), "1".into());
    if !write_storage(file, &now) {
        return;
    }
    // The library writes to the store that it opens, so it gets a copy.
    let tmp = file.with_file_name("old-storage");
    let old = std::panic::catch_unwind(|| read(store, &tmp)).ok().flatten();
    let _ = std::fs::remove_dir_all(&tmp);
    if let Some(old) = old {
        merge(&mut now, old);
        write_storage(file, &now);
    }
}

/// No Electron app has the store open. Chromium holds a lock on its `LOCK` file for that time.
fn closed(store: &Path) -> bool {
    match std::fs::OpenOptions::new().write(true).open(store.join("LOCK")) {
        #[cfg(unix)]
        Ok(file) => rustix::fs::fcntl_lock(&file, rustix::fs::FlockOperation::NonBlockingLockExclusive).is_ok(),
        #[cfg(not(unix))]
        Ok(file) => file.try_lock().is_ok(),
        Err(e) => cfg!(unix) || e.kind() == std::io::ErrorKind::NotFound,
    }
}

fn read(store: &Path, tmp: &Path) -> Option<Storage> {
    use rusty_leveldb::LdbIterator;
    let _ = std::fs::remove_dir_all(tmp);
    std::fs::create_dir_all(tmp).ok()?;
    for f in std::fs::read_dir(store).ok()?.flatten().filter(|f| f.file_name() != "LOCK") {
        std::fs::copy(f.path(), tmp.join(f.file_name())).ok()?;
    }
    let options = rusty_leveldb::Options { create_if_missing: false, ..Default::default() };
    let mut db = rusty_leveldb::DB::open(tmp, options).ok()?;
    let mut rows = db.new_iter().ok()?;
    let mut out = Storage::new();
    while rows.advance() {
        let Some((key, value)) = rows.current() else { break };
        // The page of the Electron app is a file.
        let Some(key) = key.strip_prefix(b"_file://\0").and_then(text) else { continue };
        // A snapshot is a cache of the backend.
        let ours = key.starts_with("pmharness.") || key.starts_with("marionette.");
        if ours && !key.to_lowercase().ends_with("snapshot") && let Some(value) = text(&value) {
            // The one key with another name.
            out.insert(if key == "pmharness.leftW" { "pmharness.left".into() } else { key }, value);
        }
    }
    Some(out)
}

/// A string of Chromium: a byte for the form, then UTF-16 or Latin-1.
fn text(bytes: &[u8]) -> Option<String> {
    match bytes.split_first()? {
        (0, b) => String::from_utf16(&b.chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect::<Vec<_>>()).ok(),
        (1, b) => Some(b.iter().map(|&b| char::from(b)).collect()),
        _ => None,
    }
}

fn merge(now: &mut Storage, old: Storage) {
    let drafts = |s: &Storage| s.get(STORE_KEY).and_then(|v| serde_json::from_str::<Map<String, Value>>(v).ok()).unwrap_or_default();
    let mut all = drafts(&old);
    all.extend(drafts(now));
    if all.len() > MAX_STORED_DRAFTS {
        let mut newest: Vec<_> = all.into_iter().collect();
        newest.sort_by_key(|(_, d)| std::cmp::Reverse(d["at"].as_f64().unwrap_or(0.0) as u64));
        newest.truncate(MAX_STORED_DRAFTS);
        all = newest.into_iter().collect();
    }
    if !all.is_empty() {
        now.insert(STORE_KEY.into(), Value::Object(all).to_string());
    }
    for (key, value) in old {
        now.entry(key).or_insert(value);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_storage_of_the_electron_app_comes_over_one_time() {
        let dir = std::env::temp_dir().join(format!("mn-old-app-{}", std::process::id()));
        let (store, file) = (dir.join("leveldb"), dir.join("storage.json"));
        std::fs::create_dir_all(&store).unwrap();
        {
            let mut db = rusty_leveldb::DB::open(&store, rusty_leveldb::Options::default()).unwrap();
            let wide: Vec<u8> = std::iter::once(0).chain(r#"{"a":{"text":"é→","at":1},"b":{"text":"old","at":1}}"#.encode_utf16().flat_map(u16::to_le_bytes)).collect();
            let mut put = |origin: &str, key: &str, value: &[u8]| db.put(format!("_{origin}\0\u{1}{key}").as_bytes(), value).unwrap();
            put("file://", STORE_KEY, &wide);
            put("file://", "pmharness.sound", b"\x01false");
            put("file://", "pmharness.leftW", b"\x01300");
            put("file://", "pmharness.models.catalogSnapshot", b"\x01{}");
            put("https://a.test", "pmharness.notify", b"\x01false");
            db.flush().unwrap();
        }
        std::fs::write(&file, r#"{"pmharness.left":"200","marionette.composerDrafts.v1":"{\"b\":{\"text\":\"new\",\"at\":2}}"}"#).unwrap();
        copy(&store, &file);
        let read = || parse_storage(&std::fs::read_to_string(&file).unwrap());
        let now = read();
        assert_eq!((now["pmharness.sound"].as_str(), now["pmharness.left"].as_str()), ("false", "200"));
        assert!(!now.contains_key("pmharness.notify") && !now.contains_key("pmharness.models.catalogSnapshot"));
        let drafts: Value = serde_json::from_str(&now[STORE_KEY]).unwrap();
        assert_eq!((&drafts["a"]["text"], &drafts["b"]["text"]), (&"é→".into(), &"new".into()));
        // A value that the user takes away later stays away.
        std::fs::write(&file, format!(r#"{{"{DONE}":"1"}}"#)).unwrap();
        copy(&store, &file);
        assert_eq!(read().len(), 1);
        // A damaged store costs nothing but its values.
        for f in std::fs::read_dir(&store).unwrap().flatten() {
            std::fs::write(f.path(), [7; 900]).unwrap();
        }
        std::fs::write(&file, r#"{"pmharness.left":"200"}"#).unwrap();
        copy(&store, &file);
        assert_eq!(read()["pmharness.left"], "200");
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
