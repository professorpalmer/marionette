//! Encrypted sessions: the desktop side of `harness/seal.py` (Electron `seal-keys.cjs`).
//!
//! The backend encrypts new sessions with a 32-byte master key that the desktop app gives it.
//! Electron keeps two wrapped copies in `<state>/seal/`: `master.os` under its safe storage key in
//! the OS key store, and `master.recovery.json` under the recovery code (scrypt + AES-256-GCM).
//! `config.json` holds the switch and the key id.
//!
//! The same key encrypts the saved API keys (`harness/private_files.py`). So the first start makes
//! it by itself ([`ensure_key`]) and turns the switch on, not strict: a chat keeps each feature. A
//! switch that the user set stays. Such a key has no recovery copy until the user makes a code.
//!
//! This client reads and writes `master.os` with the Electron safe storage key
//! (`crate::safe_storage`), so both apps share one key. Where this system has no OS key store
//! (`protection: "none"`), a recovery code unlocks the key, and this process keeps it in memory
//! only and sends it to each backend that it connects to.

use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

use aes_gcm::aead::{Aead, KeyInit, Payload};
use aes_gcm::{Aes256Gcm, Nonce};
use base64::Engine;
use base64::engine::general_purpose::STANDARD as B64;
use hmac::{Hmac, Mac};
use serde_json::{Value, json};
use sha2::Sha256;

const KEY_BYTES: usize = 32;
const KEY_ID_LABEL: &[u8] = b"marionette-seal-key-id";
const RECOVERY_AAD: &[u8] = b"marionette-seal-recovery-v1";
/// The scrypt cost of a new recovery record (Electron `SCRYPT`).
const SCRYPT_LOG_N: u8 = 15;
/// 32 symbols, so one random byte masked to 5 bits has no bias. No 0/O/1/I.
const CODE_ALPHABET: &[u8] = b"ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
const CODE_LENGTH: usize = 24;
/// The largest scrypt cost that a recovery record can ask for (Electron writes 2^15).
const MAX_LOG_N: u8 = 20;

/// The key that a recovery code unlocked in this process.
static KEY: Mutex<Option<[u8; KEY_BYTES]>> = Mutex::new(None);

/// The state folder of the backend: `HARNESS_STATE_DIR`, else `~/.pmharness/state` when it is a
/// folder, else `~/.pmharness` (Electron `resolveHarnessStateDir`). The chats of a new user of the
/// Electron app are in `~/.pmharness` itself: a `state` folder that appears later must not hide them.
pub fn state_dir() -> PathBuf {
    explicit_state_dir().unwrap_or_else(|| pick_state(crate::home().unwrap_or_default().join(".pmharness")))
}

/// `HARNESS_STATE_DIR` with no space around it, as an absolute path: the backend starts in another
/// folder. A blank value counts as not set.
pub fn explicit_state_dir() -> Option<PathBuf> {
    trimmed(std::env::var_os("HARNESS_STATE_DIR")?)
}

fn trimmed(dir: std::ffi::OsString) -> Option<PathBuf> {
    let dir = dir.to_str().map(|t| t.trim().into()).unwrap_or(dir);
    (!dir.is_empty()).then(|| std::path::absolute(&dir).unwrap_or_else(|_| dir.into()))
}

fn pick_state(root: PathBuf) -> PathBuf {
    let state = root.join("state");
    let has_chats = |dir: &Path| dir.join("harness_sessions.json").is_file();
    if state.is_dir() && (has_chats(&state) || !has_chats(&root)) { state } else { root }
}

fn config_path(state: &Path) -> PathBuf {
    state.join("seal").join("config.json")
}

fn read_json(file: &Path) -> Option<Value> {
    serde_json::from_str::<Value>(&fs::read_to_string(file).ok()?).ok().filter(Value::is_object)
}

/// `config.json`, when it names a key.
fn read_config(state: &Path) -> Option<Value> {
    read_json(&config_path(state)).filter(|c| c["key_id"].is_string())
}

/// Is encryption set up in `state`?
fn configured(state: &Path) -> bool {
    read_config(state).is_some()
}

/// The first 8 bytes of HMAC-SHA256(key, label), as hex (`keyId`).
fn key_id(key: &[u8]) -> String {
    let mut mac = <Hmac<Sha256> as Mac>::new_from_slice(key).expect("HMAC takes any key length");
    mac.update(KEY_ID_LABEL);
    mac.finalize().into_bytes()[..8].iter().map(|b| format!("{b:02x}")).collect()
}

/// The code without dashes and spaces, in capitals (`normalizeCode`).
fn normalize_code(code: &str) -> String {
    code.chars().filter(char::is_ascii_alphanumeric).map(|c| c.to_ascii_uppercase()).collect()
}

/// The error reply of a seal call (`sealError`).
fn error(code: &str) -> Value {
    let message = match code {
        "SEAL_NO_OS_PROTECTION" => "This system has no OS key store for the encryption key.",
        "SEAL_KEY_UNAVAILABLE" => "The encryption key is not available. Unlock with your recovery code.",
        "SEAL_RECOVERY_MISSING" => "No recovery record exists for this encryption key.",
        "SEAL_RECOVERY_REJECTED" => "The recovery code is not correct.",
        "SEAL_NOT_CONFIGURED" => "Encryption is not set up.",
        other => other,
    };
    json!({"ok": false, "code": code, "error": message})
}

/// Unwraps the master key in `record` with `code` (`unwrapWithCode`). The error is a seal code.
fn unwrap_with_code(record: &Value, code: &str) -> Result<[u8; KEY_BYTES], &'static str> {
    if record["v"] != 1 || record["kdf"] != "scrypt" {
        return Err("SEAL_RECOVERY_MISSING");
    }
    let field = |k: &str| record[k].as_str().and_then(|s| B64.decode(s).ok());
    let (Some(salt), Some(nonce), Some(raw)) = (field("salt"), field("nonce"), field("ct")) else {
        return Err("SEAL_RECOVERY_REJECTED");
    };
    let n = record["N"].as_u64().unwrap_or(0);
    let (r, p) = (record["r"].as_u64().unwrap_or(0), record["p"].as_u64().unwrap_or(0));
    if !n.is_power_of_two() || n < 2 || n.trailing_zeros() as u8 > MAX_LOG_N || nonce.len() != 12 {
        return Err("SEAL_RECOVERY_REJECTED");
    }
    let params = scrypt::Params::new(n.trailing_zeros() as u8, r as u32, p as u32, KEY_BYTES).map_err(|_| "SEAL_RECOVERY_REJECTED")?;
    let mut wrap = [0u8; KEY_BYTES];
    scrypt::scrypt(normalize_code(code).as_bytes(), &salt, &params, &mut wrap).map_err(|_| "SEAL_RECOVERY_REJECTED")?;
    let cipher = Aes256Gcm::new_from_slice(&wrap).map_err(|_| "SEAL_RECOVERY_REJECTED")?;
    let plain = cipher.decrypt(Nonce::from_slice(&nonce), Payload { msg: &raw, aad: RECOVERY_AAD }).map_err(|_| "SEAL_RECOVERY_REJECTED")?;
    plain.try_into().map_err(|_| "SEAL_RECOVERY_REJECTED")
}

/// A new recovery code: 24 symbols in groups of four (`newRecoveryCode`).
fn new_recovery_code() -> Result<String, String> {
    let mut bytes = [0u8; CODE_LENGTH];
    getrandom::fill(&mut bytes).map_err(|e| e.to_string())?;
    let chars: Vec<char> = bytes.iter().map(|b| CODE_ALPHABET[(b & 31) as usize] as char).collect();
    Ok(chars.chunks(4).map(|c| c.iter().collect::<String>()).collect::<Vec<_>>().join("-"))
}

/// The recovery record of `key` under `code` (`wrapWithCode`).
fn wrap_with_code(key: &[u8; KEY_BYTES], code: &str) -> Result<Value, String> {
    let (mut salt, mut nonce) = ([0u8; 16], [0u8; 12]);
    getrandom::fill(&mut salt).map_err(|e| e.to_string())?;
    getrandom::fill(&mut nonce).map_err(|e| e.to_string())?;
    let params = scrypt::Params::new(SCRYPT_LOG_N, 8, 1, KEY_BYTES).map_err(|e| e.to_string())?;
    let mut wrap = [0u8; KEY_BYTES];
    scrypt::scrypt(normalize_code(code).as_bytes(), &salt, &params, &mut wrap).map_err(|e| e.to_string())?;
    let cipher = Aes256Gcm::new_from_slice(&wrap).map_err(|e| e.to_string())?;
    let ct = cipher.encrypt(Nonce::from_slice(&nonce), Payload { msg: key, aad: RECOVERY_AAD }).map_err(|e| e.to_string())?;
    Ok(json!({
        "v": 1, "kdf": "scrypt", "N": 1u32 << SCRYPT_LOG_N, "r": 8, "p": 1,
        "salt": B64.encode(salt), "nonce": B64.encode(nonce), "ct": B64.encode(ct), "key_id": key_id(key),
    }))
}

fn seal_dir(state: &Path) -> PathBuf {
    state.join("seal")
}

/// Writes the OS key store copy `master.os` (`storeWithOs`).
fn store_with_os(state: &Path, key: &[u8; KEY_BYTES]) -> Result<(), String> {
    let wrapped = crate::safe_storage::encrypt(B64.encode(key).as_bytes())?;
    write_atomic(&seal_dir(state).join("master.os"), &wrapped).map_err(|e| e.to_string())
}

/// The master key from the OS key store, or None (`loadMasterKey`). The key store is read only
/// when encryption is set up.
fn load_master_key(state: &Path) -> Option<[u8; KEY_BYTES]> {
    let config = read_config(state)?;
    if crate::safe_storage::protection() != "os" {
        return None;
    }
    let wrapped = fs::read(seal_dir(state).join("master.os")).ok()?;
    let plain = crate::safe_storage::decrypt(&wrapped).ok()?;
    let key: [u8; KEY_BYTES] = B64.decode(plain).ok()?.try_into().ok()?;
    (config["key_id"].as_str() == Some(key_id(&key).as_str())).then_some(key)
}

/// The key of this process: one that a recovery code unlocked, else the OS key store copy.
fn held_or_stored(state: &Path) -> Option<[u8; KEY_BYTES]> {
    let held = *KEY.lock().unwrap();
    held.or_else(|| load_master_key(state))
}

fn write_atomic(file: &Path, data: &[u8]) -> std::io::Result<()> {
    let dir = file.parent().unwrap_or(Path::new("."));
    fs::create_dir_all(dir)?;
    let tmp = dir.join(format!(".{}.{}.tmp", file.file_name().and_then(|n| n.to_str()).unwrap_or("seal"), std::process::id()));
    let mut opts = fs::OpenOptions::new();
    opts.write(true).create(true).truncate(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut opts, 0o600);
    let mut f = opts.open(&tmp)?;
    f.write_all(data)?;
    f.sync_all()?;
    fs::rename(&tmp, file)
}

/// The stdin line of a backend start in `state` (`spawnLine`): `{"master_key": "<base64>"}`, `{}`
/// when no key is here, or None when encryption is not set up. An installed app makes the key
/// first. The key store can wait on a macOS prompt: do not call this on the UI thread.
pub fn spawn_line(state: &Path) -> Option<String> {
    if may_make_key() {
        ensure_key(state);
    }
    configured(state).then(|| match held_or_stored(state) {
        Some(key) => format!("{}\n", json!({"master_key": B64.encode(key)})),
        None => "{}\n".to_owned(),
    })
}

/// An installed app only. A parity run reads no key store, and in a test home (no Keychains
/// folder) macOS would show a Keychain dialog.
fn may_make_key() -> bool {
    if cfg!(debug_assertions) || std::env::var_os("MARIONETTE_FIXTURES").is_some() {
        return false;
    }
    !cfg!(target_os = "macos") || std::env::var_os("HOME").is_some_and(|h| Path::new(&h).join("Library/Keychains").is_dir())
}

/// Runs `make` alone among the apps that share `state`. None when another one is in it
/// (`exclusive`).
fn exclusive<T>(state: &Path, make: impl FnOnce() -> T) -> Option<T> {
    let lock = seal_dir(state).join(".creating");
    fs::create_dir_all(seal_dir(state)).ok()?;
    // A crash leaves the lock. No start holds it for a minute.
    let age = fs::metadata(&lock).ok().and_then(|m| m.modified().ok()).and_then(|t| t.elapsed().ok());
    if age.is_some_and(|a| a.as_secs() > 60) {
        let _ = fs::remove_dir(&lock);
    }
    fs::create_dir(&lock).ok()?;
    let out = make();
    let _ = fs::remove_dir(&lock);
    Some(out)
}

/// A recovery copy of this key exists (`hasRecovery`). One that a broken setup left is for another key.
fn has_recovery(state: &Path) -> bool {
    let id = |v: Option<Value>| v.and_then(|v| v["key_id"].as_str().map(str::to_owned));
    let key = id(read_config(state));
    key.is_some() && key == id(read_json(&seal_dir(state).join("master.recovery.json")))
}

/// The key store works, but it does not open the stored copy (a new Keychain, a profile from
/// another computer), and no recovery copy exists (`keyIsLost`).
fn key_is_lost(state: &Path) -> bool {
    if has_recovery(state) || load_master_key(state).is_some() || !crate::safe_storage::usable() {
        return false;
    }
    match fs::read(seal_dir(state).join("master.os")) {
        Ok(_) => true,
        Err(e) => e.kind() == std::io::ErrorKind::NotFound,
    }
}

/// An earlier key that the OS key store opens again, when the user went back to the old one
/// (`earlierKey`).
fn earlier_key(state: &Path) -> Option<[u8; KEY_BYTES]> {
    fs::read_dir(seal_dir(state)).ok()?.flatten().find_map(|f| {
        let name = f.file_name().into_string().ok()?;
        let id = name.strip_prefix("master.os.").filter(|id| id.len() == 16)?;
        let plain = crate::safe_storage::decrypt(&fs::read(f.path()).ok()?).ok()?;
        let key: [u8; KEY_BYTES] = B64.decode(plain).ok()?.try_into().ok()?;
        (key_id(&key) == id).then_some(key)
    })
}

/// Makes the master key when `state` has none, and turns the switch for chats on (`ensureKey`). With no
/// key store, or when it refuses, all stays as it was.
fn ensure_key(state: &Path) -> bool {
    if crate::safe_storage::protection() != "os" {
        return false;
    }
    let needed = || !configured(state) || key_is_lost(state);
    needed() && exclusive(state, || needed() && make_key(state).is_ok()).unwrap_or(false)
}

fn make_key(state: &Path) -> Result<(), String> {
    let os = seal_dir(state).join("master.os");
    let old = read_config(state);
    let mut key = [0u8; KEY_BYTES];
    match earlier_key(state) {
        Some(earlier) => key = earlier,
        None => getrandom::fill(&mut key).map_err(|e| e.to_string())?,
    }
    // A copy: the file of the lost key stays in its place until a new key is stored.
    if let Some(id) = old.as_ref().and_then(|c| c["key_id"].as_str())
        && os.exists()
        && key_id(&key) != id
    {
        fs::copy(&os, os.with_extension(format!("os.{id}"))).map_err(|e| e.to_string())?;
    }
    store_with_os(state, &key)?;
    write_new_config(state, &key, old)
}

/// The config of a new key. The switches of the config before it stay.
fn write_new_config(state: &Path, key: &[u8; KEY_BYTES], old: Option<Value>) -> Result<(), String> {
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_secs());
    let mut config = old.unwrap_or_else(|| json!({"enabled": true, "strict": false}));
    for (name, value) in [("v", json!(1)), ("key_id", json!(key_id(key))), ("created_at", json!(now))] {
        config[name] = value;
    }
    write_atomic(&config_path(state), config.to_string().as_bytes()).map_err(|e| e.to_string())
}

/// The body of `POST /api/seal/unlock` for the key of this process, if any.
pub fn unlock_body() -> Option<Value> {
    held_or_stored(&state_dir()).map(|key| json!({"master_key": B64.encode(key)}))
}

/// `seal.status`: the switch from `config.json` and the OS key store.
fn status(state: &Path) -> Value {
    let config = read_config(state);
    json!({
        "ok": true,
        "configured": config.is_some(),
        "enabled": config.as_ref().is_some_and(|c| c["enabled"] == true),
        "protection": crate::safe_storage::protection(),
        "recoverable": has_recovery(state),
        "strict": config.as_ref().is_some_and(|c| c["strict"] != false),
        "keyAvailable": config.is_some() && load_master_key(state).is_some(),
    })
}

/// `seal.enable`: turns on encryption for new sessions. A key with no recovery copy gets one: the
/// call gives the recovery code, which the caller shows one time and never stores (`enable`).
fn enable(state: &Path) -> Result<(Option<String>, [u8; KEY_BYTES]), Value> {
    if crate::safe_storage::protection() != "os" {
        return Err(error("SEAL_NO_OS_PROTECTION"));
    }
    let failed = |e: String| json!({"ok": false, "code": "SEAL_FAILED", "error": e});
    if let Some(mut config) = read_config(state) {
        let key = load_master_key(state).ok_or_else(|| error("SEAL_KEY_UNAVAILABLE"))?;
        // A key of `ensure_key` gets its recovery copy before a chat depends on it.
        let code = if has_recovery(state) { None } else { Some(write_recovery(state, &key).map_err(failed)?) };
        // The switch keeps a choice for strict. With no choice, a switch that was on is strict.
        config["strict"] = json!(config["strict"].as_bool().unwrap_or(config["enabled"] == true));
        config["enabled"] = json!(true);
        write_atomic(&config_path(state), config.to_string().as_bytes()).map_err(|e| failed(e.to_string()))?;
        return Ok((code, key));
    }
    let mut key = [0u8; KEY_BYTES];
    getrandom::fill(&mut key).map_err(|e| failed(e.to_string()))?;
    // Both wrapped copies land before config.json, the file that makes the key real.
    let code = write_recovery(state, &key).map_err(failed)?;
    store_with_os(state, &key).map_err(failed)?;
    write_new_config(state, &key, None).map_err(failed)?;
    Ok((Some(code), key))
}

/// Writes the recovery copy of `key` under a new code, and gives the code.
fn write_recovery(state: &Path, key: &[u8; KEY_BYTES]) -> Result<String, String> {
    let code = new_recovery_code()?;
    let record = wrap_with_code(key, &code)?;
    write_atomic(&seal_dir(state).join("master.recovery.json"), record.to_string().as_bytes()).map_err(|e| e.to_string())?;
    Ok(code)
}

/// Undoes an enable that no backend heard of. A code that nobody saw goes, so the next enable makes
/// a new one. The key stays: the saved API keys can need it (`undoEnable`).
fn undo_enable(state: &Path, code: Option<&str>) {
    let _ = disable(state);
    if code.is_some() {
        let _ = fs::remove_file(seal_dir(state).join("master.recovery.json"));
    }
}

/// `seal.disable`: new sessions stay plain. The key stays, so sealed sessions stay readable.
fn disable(state: &Path) -> Value {
    match read_config(state) {
        Some(config) => set(state, config, "enabled", false),
        None => json!({"ok": true}),
    }
}

/// `seal.setStrict`: a new encrypted session has no feature that keeps its own plain files.
fn set_strict(state: &Path, strict: bool) -> Value {
    match read_config(state) {
        Some(config) => set(state, config, "strict", strict),
        None => error("SEAL_NOT_CONFIGURED"),
    }
}

fn set(state: &Path, mut config: Value, switch: &str, on: bool) -> Value {
    config[switch] = json!(on);
    match write_atomic(&config_path(state), config.to_string().as_bytes()) {
        Ok(()) => json!({"ok": true}),
        Err(e) => json!({"ok": false, "code": "SEAL_FAILED", "error": e.to_string()}),
    }
}

/// `seal.recover(code)`: unwraps the key with the recovery code and keeps it in memory. The caller
/// sends it to the backend.
fn recover(state: &Path, code: &str) -> Result<[u8; KEY_BYTES], Value> {
    let config = read_config(state).ok_or_else(|| error("SEAL_NOT_CONFIGURED"))?;
    let record = read_json(&state.join("seal").join("master.recovery.json")).unwrap_or(Value::Null);
    let key = unwrap_with_code(&record, code).map_err(error)?;
    if config["key_id"].as_str() != Some(key_id(&key).as_str()) {
        return Err(error("SEAL_RECOVERY_REJECTED"));
    }
    *KEY.lock().unwrap() = Some(key);
    // The code is for a key store that refuses its key: a copy that it does not take is no error.
    if crate::safe_storage::protection() == "os" {
        let _ = store_with_os(state, &key);
    }
    Ok(key)
}

/// Runs seal call `op` (`status`, `enable`, `disable`, `setStrict`, `recover`) with the `args` of `body`.
/// `send` posts the key to the backend (`POST /api/seal/unlock`).
pub(crate) fn call(op: &str, body: &Value, send: impl FnOnce(&Value) -> Result<Value, String>) -> Value {
    let state = state_dir();
    match op {
        "status" => status(&state),
        "enable" => match enable(&state) {
            Ok((code, key)) => match send(&json!({"master_key": B64.encode(key)})) {
                Ok(_) => json!({"ok": true, "recoveryCode": code}),
                Err(e) => {
                    // A switch that is on while the backend has no key blocks each new session.
                    undo_enable(&state, code.as_deref());
                    json!({"ok": false, "code": "SEAL_FAILED", "error": e})
                }
            },
            Err(e) => e,
        },
        "disable" => disable(&state),
        "setStrict" => set_strict(&state, body["args"][0] == true),
        "recover" => {
            let code = body["args"][0].as_str().unwrap_or("");
            match recover(&state, code) {
                Ok(key) => match send(&json!({"master_key": B64.encode(key)})) {
                    Ok(_) => json!({"ok": true}),
                    Err(e) => json!({"ok": false, "code": "SEAL_FAILED", "error": e}),
                },
                Err(e) => e,
            }
        }
        _ => json!({"ok": false, "error": format!("unknown desktop call seal.{op}")}),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_later_state_folder_does_not_hide_the_chats_of_a_new_user() {
        let root = std::env::temp_dir().join(format!("mn-pick-state-{}", std::process::id()));
        let state = root.join("state");
        fs::create_dir_all(&root).unwrap();
        assert_eq!(pick_state(root.clone()), root);
        fs::create_dir_all(&state).unwrap();
        assert_eq!(pick_state(root.clone()), state);
        fs::write(root.join("harness_sessions.json"), "{}").unwrap();
        assert_eq!(pick_state(root.clone()), root);
        fs::write(state.join("harness_sessions.json"), "{}").unwrap();
        assert_eq!(pick_state(root.clone()), state);
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn a_blank_state_folder_counts_as_not_set() {
        assert_eq!(trimmed("   ".into()), None);
        let here = std::env::current_dir().unwrap();
        assert_eq!(trimmed(format!(" {} ", here.display()).into()), Some(here.clone()));
        assert_eq!(trimmed(" rel ".into()), Some(here.join("rel")));
    }

    /// A recovery record in the form of Electron's `wrapWithCode` for a known key and code, with
    /// N 2^10 to keep the test fast.
    fn fixture() -> (Value, [u8; KEY_BYTES], &'static str) {
        let key: [u8; KEY_BYTES] = core::array::from_fn(|i| i as u8);
        let code = "ABCD-EFGH-JKLM-NPQR-STUV-WXYZ";
        let salt = [7u8; 16];
        let nonce = [9u8; 12];
        let params = scrypt::Params::new(10, 8, 1, KEY_BYTES).unwrap();
        let mut wrap = [0u8; KEY_BYTES];
        scrypt::scrypt(normalize_code(code).as_bytes(), &salt, &params, &mut wrap).unwrap();
        let ct = Aes256Gcm::new_from_slice(&wrap).unwrap().encrypt(Nonce::from_slice(&nonce), Payload { msg: &key, aad: RECOVERY_AAD }).unwrap();
        let record = json!({"v": 1, "kdf": "scrypt", "N": 1024, "r": 8, "p": 1, "salt": B64.encode(salt), "nonce": B64.encode(nonce), "ct": B64.encode(ct), "key_id": key_id(&key)});
        (record, key, code)
    }

    #[test]
    fn the_code_unwraps_the_key_with_any_case_and_dashes() {
        let (record, key, code) = fixture();
        assert_eq!(unwrap_with_code(&record, code), Ok(key));
        assert_eq!(unwrap_with_code(&record, &code.to_lowercase().replace('-', " ")), Ok(key));
        assert_eq!(unwrap_with_code(&record, "WRONG-CODE"), Err("SEAL_RECOVERY_REJECTED"));
        assert_eq!(unwrap_with_code(&json!({}), code), Err("SEAL_RECOVERY_MISSING"));
    }

    #[test]
    fn a_huge_scrypt_cost_is_refused() {
        let (mut record, _, code) = fixture();
        record["N"] = json!(1u64 << 30);
        assert_eq!(unwrap_with_code(&record, code), Err("SEAL_RECOVERY_REJECTED"));
    }

    /// The key id of Electron's `keyId` for the key 0..32 (Node: `crypto.createHmac("sha256",
    /// key).update("marionette-seal-key-id").digest().subarray(0, 8).toString("hex")`).
    #[test]
    fn the_key_id_matches_node() {
        let key: [u8; KEY_BYTES] = core::array::from_fn(|i| i as u8);
        assert_eq!(key_id(&key), NODE_KEY_ID);
    }

    const NODE_KEY_ID: &str = include_str!("seal_key_id.txt");

    /// A record that Node wrote with the Electron algorithm and cost (N 2^15), for the key 0..32
    /// and the code of [`fixture`].
    #[test]
    fn a_node_record_unwraps() {
        let record: Value = serde_json::from_str(include_str!("seal_record.json")).unwrap();
        let (_, key, code) = fixture();
        assert_eq!(unwrap_with_code(&record, code), Ok(key));
        assert_eq!(record["key_id"], key_id(&key));
    }

    #[test]
    fn status_disable_and_recover_use_the_state_files() {
        crate::safe_storage::use_test_key();
        let dir = std::env::temp_dir().join(format!("mn-seal-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(dir.join("seal")).unwrap();
        assert_eq!(status(&dir)["configured"], false);
        let (record, key, code) = fixture();
        fs::write(dir.join("seal/master.recovery.json"), record.to_string()).unwrap();
        fs::write(dir.join("seal/config.json"), json!({"v": 1, "enabled": true, "key_id": key_id(&key)}).to_string()).unwrap();
        let st = status(&dir);
        let os = crate::safe_storage::protection();
        assert_eq!((st["configured"].clone(), st["enabled"].clone(), st["protection"].clone()), (json!(true), json!(true), json!(os)));
        assert_eq!(st["keyAvailable"], false);
        assert_eq!(disable(&dir), json!({"ok": true}));
        assert_eq!(status(&dir)["enabled"], false);
        assert_eq!(recover(&dir, "NOPE").unwrap_err()["code"], "SEAL_RECOVERY_REJECTED");
        // The copy for the OS key store cannot be stored: the code opens the key all the same.
        fs::create_dir(dir.join("seal/master.os")).unwrap();
        assert_eq!(recover(&dir, code), Ok(key));
        fs::remove_dir(dir.join("seal/master.os")).unwrap();
        assert_eq!(recover(&dir, code), Ok(key));
        assert_eq!(unlock_body(), Some(json!({"master_key": B64.encode(key)})));
        assert!(spawn_line(&dir).unwrap().starts_with("{\"master_key\":"));
        // Later tests of this process start with no key in memory.
        *KEY.lock().unwrap() = None;
        // Where an OS key store exists, the recovered key is stored there, as Electron does.
        assert_eq!(dir.join("seal/master.os").exists(), os == "os");
        assert_eq!(status(&dir)["keyAvailable"], os == "os");
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn enable_makes_a_key_that_the_os_copy_and_the_code_both_open() {
        crate::safe_storage::use_test_key();
        let dir = std::env::temp_dir().join(format!("mn-seal-enable-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        if crate::safe_storage::protection() != "os" {
            assert_eq!(enable(&dir).unwrap_err()["code"], "SEAL_NO_OS_PROTECTION");
            return;
        }
        let (code, key) = enable(&dir).unwrap();
        let code = code.unwrap();
        assert_eq!(code.len(), 29);
        assert!(code.split('-').all(|g| g.len() == 4 && g.bytes().all(|b| CODE_ALPHABET.contains(&b))));
        assert_eq!(load_master_key(&dir), Some(key));
        let record = read_json(&dir.join("seal/master.recovery.json")).unwrap();
        assert_eq!((record["N"].clone(), record["key_id"].clone()), (json!(32768), json!(key_id(&key))));
        assert_eq!(unwrap_with_code(&record, &code), Ok(key));
        let st = status(&dir);
        assert_eq!((st["enabled"].clone(), st["keyAvailable"].clone()), (json!(true), json!(true)));
        // A second enable after a disable keeps the key and gives no new code.
        disable(&dir);
        let (again, same) = enable(&dir).unwrap();
        assert_eq!((again, same), (None, key));
        // A failed enable keeps the key. A code that nobody saw goes.
        undo_enable(&dir, Some(&code));
        assert_eq!((load_master_key(&dir), status(&dir)["recoverable"].clone()), (Some(key), json!(false)));
        assert!(enable(&dir).unwrap().0.is_some());
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn the_first_start_makes_a_key_with_the_switch_on() {
        crate::safe_storage::use_test_key();
        let dir = std::env::temp_dir().join(format!("mn-seal-ensure-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        let made = crate::safe_storage::protection() == "os";
        assert_eq!(ensure_key(&dir), made);
        if !made {
            assert!(!dir.exists());
            return;
        }
        let key = load_master_key(&dir).unwrap();
        let st = status(&dir);
        assert_eq!((st["enabled"].clone(), st["recoverable"].clone()), (json!(true), json!(false)));
        assert!(!ensure_key(&dir));
        assert_eq!(load_master_key(&dir), Some(key));

        // The copy of another key store does not open: a new key, and the old copy stays beside it.
        let old = read_config(&dir).unwrap()["key_id"].as_str().unwrap().to_owned();
        fs::write(dir.join("seal/master.os"), b"v10 not from this key store").unwrap();
        assert!(ensure_key(&dir));
        assert_ne!(load_master_key(&dir).unwrap(), key);
        assert!(dir.join(format!("seal/master.os.{old}")).exists());

        // The first key store is back: its earlier copy opens, and its key is used again.
        fs::write(dir.join("seal/master.os"), b"v10 not from this key store").unwrap();
        fs::write(dir.join(format!("seal/master.os.{old}")), crate::safe_storage::encrypt(B64.encode(key).as_bytes()).unwrap()).unwrap();
        fs::remove_file(dir.join(format!("seal/master.os.{}", read_config(&dir).unwrap()["key_id"].as_str().unwrap()))).ok();
        let now = earlier_key(&dir);
        assert_eq!(now, Some(key));
        assert!(ensure_key(&dir));
        assert_eq!(load_master_key(&dir), Some(key));

        // The switches of the config stay with a new key.
        set_strict(&dir, true);
        disable(&dir);
        fs::write(dir.join("seal/master.os"), b"v10 not from this key store").unwrap();
        for f in fs::read_dir(dir.join("seal")).unwrap().flatten() {
            if f.file_name().to_string_lossy().starts_with("master.os.") {
                fs::remove_file(f.path()).unwrap();
            }
        }
        assert!(ensure_key(&dir));
        assert_eq!((status(&dir)["enabled"].clone(), status(&dir)["strict"].clone()), (json!(false), json!(true)));

        // A recovery copy of another key is not one of this key.
        fs::write(dir.join("seal/master.recovery.json"), fixture().0.to_string()).unwrap();
        assert_eq!(status(&dir)["recoverable"], false);

        // A key with a recovery copy is never replaced.
        enable(&dir).unwrap();
        assert_eq!(status(&dir)["strict"], true); // The switch keeps the choice.
        fs::remove_file(dir.join("seal/master.os")).unwrap();
        assert!(!ensure_key(&dir));
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn two_apps_that_start_together_make_one_key() {
        crate::safe_storage::use_test_key();
        let dir = std::env::temp_dir().join(format!("mn-seal-two-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(dir.join("seal/.creating")).unwrap();
        assert!(!ensure_key(&dir));
        assert!(!configured(&dir));
        fs::remove_dir_all(&dir).unwrap();
    }
}
