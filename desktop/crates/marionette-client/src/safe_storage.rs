//! The Electron `safeStorage` of the Marionette app (Chromium `os_crypt`), so this client reads
//! and writes the same values as Electron: the connector vault (`secret-vault.enc.json`) and the
//! seal key copy `seal/master.os`.
//!
//! - macOS: the password of the Keychain item "Marionette Safe Storage" / "Marionette Key".
//!   A value is `v10` + AES-128-CBC (PKCS#7) with the key PBKDF2-HMAC-SHA1(password,
//!   "saltysalt", 1003 rounds, 16 bytes) and an IV of 16 spaces.
//! - Windows: a 32-byte key in `%APPDATA%\Marionette\Local State` (`os_crypt.encrypted_key`,
//!   `DPAPI` + a DPAPI blob of the user). A value is `v10` + a 12-byte nonce + AES-256-GCM.
//! - Linux: `v11` with the password that the Electron app keeps in the Secret Service or in KWallet
//!   (AES-128-CBC as on macOS, 1 round). This app only reads that password. Without it Electron
//!   uses the `basic_text` form (`v10`, the fixed password "peanuts") and calls the protection "none".
//!
//! The key is read one time, at the first value that needs it, and kept for the life of the
//! process. The first value that is written makes the key when this system has none, as Chromium
//! does. A Keychain read can show a macOS prompt, so nothing reads the key until a value needs
//! it, and a parity run (`MARIONETTE_FIXTURES`) never reads it.

use std::sync::Mutex;

/// The Electron app name (`productName` of the Marionette `webapp/package.json`).
const APP: &str = "Marionette";

/// The key of this system, or the reason it is not available.
static KEY: Mutex<Option<Result<Key, NoKey>>> = Mutex::new(None);

#[derive(Clone)]
enum NoKey {
    /// This system has no key yet. A write makes one (not on Linux).
    Missing(String),
    /// The key store did not give the key: the user refused, or a fault.
    Refused(String),
}

impl NoKey {
    fn reason(self) -> String {
        match self {
            NoKey::Missing(e) | NoKey::Refused(e) => e,
        }
    }
}

#[derive(Clone)]
enum Key {
    /// The 16-byte AES-128 key of a `v10` value (macOS, Linux `basic_text`).
    #[cfg_attr(windows, allow(dead_code))]
    Cbc([u8; 16]),
    /// The 16-byte AES-128 key of a `v11` value (Linux keyring).
    #[cfg_attr(any(target_os = "macos", windows), allow(dead_code))]
    Keyring([u8; 16]),
    /// The 32-byte AES-256-GCM key of a `v10` value (Windows).
    #[cfg_attr(not(windows), allow(dead_code))]
    Gcm([u8; 32]),
}

impl Key {
    /// The start of each value under this key.
    fn tag(&self) -> &'static [u8] {
        if matches!(self, Key::Keyring(_)) { b"v11" } else { b"v10" }
    }
}

/// The `protection` of a value that Electron writes on this system (`protectionOf`): "os" when
/// an OS key store holds the key, "none" when it does not. On Linux this reads the keyring.
pub fn protection() -> &'static str {
    if cfg!(any(target_os = "macos", windows)) || key().is_ok() { "os" } else { "none" }
}

/// Tests use a fixed key, so no test reads a real key store.
#[cfg(test)]
pub(crate) fn use_test_key() {
    let key = cbc_key(b"test-password", 1003);
    *KEY.lock().unwrap() = Some(Ok(if cfg!(target_os = "linux") { Key::Keyring(key) } else { Key::Cbc(key) }));
}

/// The key, read at the first call.
fn key() -> Result<Key, NoKey> {
    KEY.lock()
        .unwrap()
        .get_or_insert_with(|| {
            if std::env::var_os("MARIONETTE_FIXTURES").is_some() {
                return Err(NoKey::Refused("a parity run does not read the key store".into()));
            }
            load(false)
        })
        .clone()
}

/// Can this system seal a value: it has a key, or a write can make one? False when the key store
/// refused the key.
pub fn usable() -> bool {
    !matches!(key(), Err(NoKey::Refused(_)))
}

/// The key of this system. With `create`, macOS makes the Keychain item, and Windows the `Local
/// State` key, when it is missing, as Chromium does on its first write.
#[cfg(target_os = "macos")]
fn load(create: bool) -> Result<Key, NoKey> {
    mac::password(create).map(|p| Key::Cbc(cbc_key(&p, 1003)))
}

#[cfg(windows)]
fn load(create: bool) -> Result<Key, NoKey> {
    win::key(create).map(Key::Gcm)
}

#[cfg(not(any(target_os = "macos", windows)))]
fn load(_create: bool) -> Result<Key, NoKey> {
    let password = keyring::password().ok_or_else(|| NoKey::Missing("no keyring has a Marionette safe storage key".into()))?;
    Ok(Key::Keyring(cbc_key(&password, 1)))
}

/// PBKDF2-HMAC-SHA1(password, "saltysalt", rounds), 16 bytes.
#[cfg_attr(windows, allow(dead_code))]
fn cbc_key(password: &[u8], rounds: u32) -> [u8; 16] {
    let mut key = [0u8; 16];
    pbkdf2::pbkdf2_hmac::<sha1::Sha1>(password, b"saltysalt", rounds, &mut key);
    key
}

/// `safeStorage.decryptString`: the plain bytes of an Electron value, or the reason it does not
/// open.
pub fn decrypt(blob: &[u8]) -> Result<Vec<u8>, String> {
    // The `basic_text` form has no key in a keyring.
    if cfg!(not(any(target_os = "macos", windows))) && blob.starts_with(b"v10") {
        return open(&Key::Cbc(cbc_key(b"peanuts", 1)), blob);
    }
    open(&key().map_err(NoKey::reason)?, blob)
}

/// `safeStorage.encryptString`. It makes the key when this system has none.
pub fn encrypt(plain: &[u8]) -> Result<Vec<u8>, String> {
    let key = match key() {
        Ok(key) => key,
        Err(NoKey::Missing(_)) => {
            let made = load(true);
            *KEY.lock().unwrap() = Some(made.clone());
            made.map_err(NoKey::reason)?
        }
        Err(e) => return Err(e.reason()),
    };
    seal(&key, plain)
}

fn open(key: &Key, blob: &[u8]) -> Result<Vec<u8>, String> {
    let body = blob.strip_prefix(key.tag()).ok_or("the value is not in the form of this key")?;
    match key {
        Key::Cbc(k) | Key::Keyring(k) => cbc_decrypt(k, body),
        Key::Gcm(k) => {
            use aes_gcm::aead::{Aead, KeyInit};
            if body.len() < 12 + 16 {
                return Err("the value is too short".into());
            }
            let (nonce, ct) = body.split_at(12);
            let cipher = aes_gcm::Aes256Gcm::new_from_slice(k).map_err(|e| e.to_string())?;
            cipher.decrypt(aes_gcm::Nonce::from_slice(nonce), ct).map_err(|_| "the value does not open with this key".into())
        }
    }
}

fn seal(key: &Key, plain: &[u8]) -> Result<Vec<u8>, String> {
    let mut out = key.tag().to_vec();
    match key {
        Key::Cbc(k) | Key::Keyring(k) => out.extend(cbc_encrypt(k, plain)),
        Key::Gcm(k) => {
            use aes_gcm::aead::{Aead, KeyInit};
            let mut nonce = [0u8; 12];
            getrandom::fill(&mut nonce).map_err(|e| e.to_string())?;
            let cipher = aes_gcm::Aes256Gcm::new_from_slice(k).map_err(|e| e.to_string())?;
            out.extend(nonce);
            out.extend(cipher.encrypt(aes_gcm::Nonce::from_slice(&nonce), plain).map_err(|e| e.to_string())?);
        }
    }
    Ok(out)
}

const IV: [u8; 16] = [b' '; 16];

fn cbc_decrypt(key: &[u8; 16], body: &[u8]) -> Result<Vec<u8>, String> {
    use aes::cipher::{BlockDecrypt, KeyInit};
    if body.is_empty() || body.len() % 16 != 0 {
        return Err("the value is not whole AES blocks".into());
    }
    let cipher = aes::Aes128::new(key.into());
    let mut prev = IV;
    let mut out = Vec::with_capacity(body.len());
    for chunk in body.chunks(16) {
        let mut block = aes::Block::clone_from_slice(chunk);
        cipher.decrypt_block(&mut block);
        out.extend(block.iter().zip(prev).map(|(b, p)| b ^ p));
        prev.copy_from_slice(chunk);
    }
    let pad = *out.last().unwrap_or(&0) as usize;
    if pad == 0 || pad > 16 || out[out.len() - pad..].iter().any(|&b| b as usize != pad) {
        return Err("the value does not open with this key".into());
    }
    out.truncate(out.len() - pad);
    Ok(out)
}

fn cbc_encrypt(key: &[u8; 16], plain: &[u8]) -> Vec<u8> {
    use aes::cipher::{BlockEncrypt, KeyInit};
    let cipher = aes::Aes128::new(key.into());
    let pad = 16 - plain.len() % 16;
    let mut data = plain.to_vec();
    data.extend(std::iter::repeat_n(pad as u8, pad));
    let mut prev = IV;
    for chunk in data.chunks_mut(16) {
        for (b, p) in chunk.iter_mut().zip(prev) {
            *b ^= p;
        }
        let block = aes::Block::from_mut_slice(chunk);
        cipher.encrypt_block(block);
        prev.copy_from_slice(chunk);
    }
    data
}

#[cfg(target_os = "macos")]
mod mac {
    use super::NoKey;
    use security_framework::os::macos::keychain::SecKeychain;
    use security_framework::os::macos::passwords::find_generic_password;

    const SERVICE: &str = concat!("Marionette", " Safe Storage");
    const ACCOUNT: &str = concat!("Marionette", " Key");
    /// `errSecItemNotFound`.
    const NOT_FOUND: i32 = -25300;

    /// The keychains to search: the default list, or in a debug build the file in
    /// `MARIONETTE_KEYCHAIN` (a test keychain).
    fn keychains() -> Result<Option<Vec<SecKeychain>>, String> {
        #[cfg(debug_assertions)]
        if let Some(path) = std::env::var_os("MARIONETTE_KEYCHAIN") {
            return SecKeychain::open(path).map(|k| Some(vec![k])).map_err(|e| e.to_string());
        }
        Ok(None)
    }

    pub fn password(create: bool) -> Result<Vec<u8>, NoKey> {
        debug_assert_eq!(super::APP, "Marionette");
        let list = keychains().map_err(NoKey::Refused)?;
        match find_generic_password(list.as_deref(), SERVICE, ACCOUNT) {
            Ok((password, _)) => Ok(password.to_vec()),
            Err(e) if e.code() == NOT_FOUND && create => make(list).map_err(NoKey::Refused),
            Err(e) if e.code() == NOT_FOUND => Err(NoKey::Missing("the Keychain has no Marionette safe storage key".into())),
            Err(e) => Err(NoKey::Refused(format!("the Keychain refused the Marionette safe storage key: {e}"))),
        }
    }

    /// Chromium: 12 random bytes in base64 (`KeychainPassword::GetPassword`).
    fn make(list: Option<Vec<SecKeychain>>) -> Result<Vec<u8>, String> {
        use base64::Engine;
        let mut raw = [0u8; 12];
        getrandom::fill(&mut raw).map_err(|e| e.to_string())?;
        let password = base64::engine::general_purpose::STANDARD.encode(raw).into_bytes();
        let keychain = match list {
            Some(mut l) => l.remove(0),
            None => SecKeychain::default().map_err(|e| e.to_string())?,
        };
        keychain.add_generic_password(SERVICE, ACCOUNT, &password).map_err(|e| e.to_string())?;
        Ok(password)
    }
}

#[cfg(windows)]
mod win {
    use super::NoKey;
    use base64::Engine;
    use windows_sys::Win32::Foundation::LocalFree;
    use windows_sys::Win32::Security::Cryptography::{CRYPT_INTEGER_BLOB, CryptProtectData, CryptUnprotectData};

    /// `%APPDATA%\Marionette\Local State`, the Electron user data folder.
    fn local_state() -> Result<std::path::PathBuf, String> {
        let appdata = std::env::var_os("APPDATA").ok_or("APPDATA is not set")?;
        Ok(std::path::PathBuf::from(appdata).join(super::APP).join("Local State"))
    }

    pub fn key(create: bool) -> Result<[u8; 32], NoKey> {
        key_or_new(&local_state().map_err(NoKey::Refused)?, create)
    }

    /// The key in `path`. With no such file the Electron app never ran for this user: `create`
    /// makes the file in its form, so a later Electron app uses the same key.
    pub(super) fn key_or_new(path: &std::path::Path, create: bool) -> Result<[u8; 32], NoKey> {
        if path.exists() {
            key_at(path).map_err(NoKey::Refused)
        } else if create {
            make(path).map_err(NoKey::Refused)
        } else {
            Err(NoKey::Missing(format!("{} does not exist", path.display())))
        }
    }

    fn make(path: &std::path::Path) -> Result<[u8; 32], String> {
        let mut key = [0u8; 32];
        getrandom::fill(&mut key).map_err(|e| e.to_string())?;
        let mut stored = b"DPAPI".to_vec();
        stored.extend(protect(&key)?);
        let state = serde_json::json!({"os_crypt": {"encrypted_key": base64::engine::general_purpose::STANDARD.encode(stored)}});
        if let Some(dir) = path.parent() {
            std::fs::create_dir_all(dir).map_err(|e| e.to_string())?;
        }
        let tmp = path.with_extension(format!("{}.tmp", std::process::id()));
        std::fs::write(&tmp, state.to_string()).map_err(|e| e.to_string())?;
        std::fs::rename(&tmp, path).map_err(|e| e.to_string())?;
        Ok(key)
    }

    fn protect(plain: &[u8]) -> Result<Vec<u8>, String> {
        let input = CRYPT_INTEGER_BLOB { cbData: plain.len() as u32, pbData: plain.as_ptr() as *mut u8 };
        let mut output = CRYPT_INTEGER_BLOB { cbData: 0, pbData: std::ptr::null_mut() };
        // SAFETY: as in `unprotect`.
        unsafe {
            if CryptProtectData(&input, std::ptr::null(), std::ptr::null(), std::ptr::null(), std::ptr::null(), 0, &mut output) == 0 {
                return Err(format!("DPAPI refused the new key ({})", std::io::Error::last_os_error()));
            }
            let blob = std::slice::from_raw_parts(output.pbData, output.cbData as usize).to_vec();
            LocalFree(output.pbData as _);
            Ok(blob)
        }
    }

    pub(super) fn key_at(path: &std::path::Path) -> Result<[u8; 32], String> {
        let text = std::fs::read_to_string(&path).map_err(|e| format!("{}: {e}", path.display()))?;
        let state: serde_json::Value = serde_json::from_str(&text).map_err(|e| e.to_string())?;
        let encoded = state["os_crypt"]["encrypted_key"].as_str().ok_or("Local State has no os_crypt key")?;
        let raw = base64::engine::general_purpose::STANDARD.decode(encoded).map_err(|e| e.to_string())?;
        let blob = raw.strip_prefix(b"DPAPI").ok_or("the os_crypt key is not a DPAPI key")?;
        let plain = unprotect(blob)?;
        plain.try_into().map_err(|_| "the os_crypt key is not 32 bytes".into())
    }

    fn unprotect(blob: &[u8]) -> Result<Vec<u8>, String> {
        let input = CRYPT_INTEGER_BLOB { cbData: blob.len() as u32, pbData: blob.as_ptr() as *mut u8 };
        let mut output = CRYPT_INTEGER_BLOB { cbData: 0, pbData: std::ptr::null_mut() };
        // SAFETY: `input` points at `blob` for the length of the call. On success the system
        // gives `output` a buffer of `cbData` bytes, which is copied, then freed with LocalFree.
        unsafe {
            if CryptUnprotectData(&input, std::ptr::null_mut(), std::ptr::null(), std::ptr::null(), std::ptr::null(), 0, &mut output) == 0 {
                return Err(format!("DPAPI refused the os_crypt key ({})", std::io::Error::last_os_error()));
            }
            let plain = std::slice::from_raw_parts(output.pbData, output.cbData as usize).to_vec();
            LocalFree(output.pbData as _);
            Ok(plain)
        }
    }
}

/// The password that Chromium keeps for the Electron app (`KeyStorageLibsecret`, `KeyStorageKWallet`).
#[cfg(not(any(target_os = "macos", windows)))]
mod keyring {
    use std::ffi::{CStr, c_char, c_int, c_void};
    use std::path::{Path, PathBuf};
    use std::process::{Command, Stdio};

    use super::APP;

    /// None when the Electron app never ran for this user: then no keyring opens a prompt.
    pub fn password() -> Option<Vec<u8>> {
        let config = std::env::var_os("XDG_CONFIG_HOME").map(PathBuf::from).filter(|p| p.is_absolute());
        let config = config.or_else(|| Some(crate::home()?.join(".config")))?;
        if !config.join(APP).is_dir() {
            return None;
        }
        let kde = std::env::var("XDG_CURRENT_DESKTOP").is_ok_and(|d| d.split(':').any(|d| d == "KDE"));
        kde.then(|| kwallet(&config)).flatten().or_else(secret_service)
    }

    fn kwallet(config: &Path) -> Option<Vec<u8>> {
        use base64::Engine;
        let rc = std::fs::read_to_string(config.join("kwalletrc")).unwrap_or_default();
        let wallet = rc.lines().find_map(|l| l.strip_prefix("Default Wallet=")).filter(|w| !w.is_empty()).unwrap_or("kdewallet");
        let (entry, folder) = (format!("{APP} Safe Storage"), format!("{APP} Keys"));
        let out = Command::new("kwallet-query").args(["-r", &entry, "-f", &folder, wallet]).stdin(Stdio::null()).stderr(Stdio::null()).output().ok()?;
        let password = out.stdout.trim_ascii().to_vec();
        // The tool writes its errors to stdout. Chromium makes the password in base64.
        let whole = base64::engine::general_purpose::STANDARD.decode(&password).is_ok_and(|p| !p.is_empty());
        (out.status.success() && whole).then_some(password)
    }

    /// `SecretSchema` of libsecret.
    #[repr(C)]
    struct Schema {
        name: *const c_char,
        flags: c_int,
        attributes: [Attribute; 32],
        reserved: c_int,
        reserved_pointers: [*const c_void; 7],
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    struct Attribute {
        name: *const c_char,
        kind: c_int,
    }

    /// `SECRET_SCHEMA_DONT_MATCH_NAME`.
    const DONT_MATCH_NAME: c_int = 2;
    const RTLD_NOW: c_int = 2;

    #[link(name = "dl")]
    unsafe extern "C" {
        fn dlopen(file: *const c_char, mode: c_int) -> *mut c_void;
        fn dlsym(library: *mut c_void, name: *const c_char) -> *mut c_void;
    }

    /// `secret_password_lookup_sync(schema, cancellable, error, attributes..., NULL)`.
    type Lookup = unsafe extern "C" fn(*const Schema, *mut c_void, *mut *mut c_void, ...) -> *mut c_char;
    type Free = unsafe extern "C" fn(*mut c_char);

    fn secret_service() -> Option<Vec<u8>> {
        let app = std::ffi::CString::new(APP).ok()?;
        let none = Attribute { name: std::ptr::null(), kind: 0 };
        let mut schema = Schema {
            name: c"chrome_libsecret_os_crypt_password_v2".as_ptr(),
            flags: DONT_MATCH_NAME,
            attributes: [none; 32],
            reserved: 0,
            reserved_pointers: [std::ptr::null(); 7],
        };
        // Kind 0 is a string.
        schema.attributes[0].name = c"application".as_ptr();
        // SAFETY: the two types are those of the libsecret functions, whose library stays loaded.
        // The pointers live for the length of the call, and a null pointer ends the attributes. The
        // reply is null or a C string, which is copied, then freed with the function of libsecret.
        unsafe {
            let library = dlopen(c"libsecret-1.so.0".as_ptr(), RTLD_NOW);
            if library.is_null() {
                return None;
            }
            let (lookup, free) = (dlsym(library, c"secret_password_lookup_sync".as_ptr()), dlsym(library, c"secret_password_free".as_ptr()));
            if lookup.is_null() || free.is_null() {
                return None;
            }
            let (lookup, free) = (std::mem::transmute::<*mut c_void, Lookup>(lookup), std::mem::transmute::<*mut c_void, Free>(free));
            let found = lookup(&schema, std::ptr::null_mut(), std::ptr::null_mut(), c"application".as_ptr(), app.as_ptr(), std::ptr::null::<c_char>());
            if found.is_null() {
                return None;
            }
            let password = CStr::from_ptr(found).to_bytes().to_vec();
            free(found);
            Some(password)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A value made with the Chromium recipe outside this code (Python `hashlib.pbkdf2_hmac` for
    /// PBKDF2-SHA1("test-password", "saltysalt", 1003), then `openssl enc -aes-128-cbc` with an IV
    /// of spaces), plain "hello marionette".
    const MAC_VALUE: &str = "djEwIenpQw9btt9EncmVdWN3aIyS9WJtN9ZS+ORgJC8X7d4=";

    #[test]
    fn a_chromium_mac_value_opens_and_seals_again() {
        use base64::Engine;
        let key = Key::Cbc(cbc_key(b"test-password", 1003));
        let blob = base64::engine::general_purpose::STANDARD.decode(MAC_VALUE).unwrap();
        assert_eq!(open(&key, &blob).unwrap(), b"hello marionette");
        assert_eq!(seal(&key, b"hello marionette").unwrap(), blob);
        assert!(open(&Key::Cbc(cbc_key(b"other", 1003)), &blob).is_err());
        // The value of a Linux keyring differs only in its start.
        let v11 = [b"v11", &blob[3..]].concat();
        let keyring = Key::Keyring(cbc_key(b"test-password", 1003));
        assert_eq!(open(&keyring, &v11).unwrap(), b"hello marionette");
        assert_eq!(seal(&keyring, b"hello marionette").unwrap(), v11);
    }

    #[test]
    fn a_gcm_value_opens_after_a_seal() {
        let key = Key::Gcm([7u8; 32]);
        for plain in [&b""[..], b"x", b"a longer value with many bytes in it"] {
            let blob = seal(&key, plain).unwrap();
            assert_eq!(&blob[..3], b"v10");
            assert_eq!(open(&key, &blob).unwrap(), plain);
        }
        assert!(open(&Key::Gcm([8u8; 32]), &seal(&key, b"x").unwrap()).is_err());
    }

    /// A `Local State` key in the Chromium form (`DPAPI` + a DPAPI blob of this user) opens.
    #[cfg(windows)]
    #[test]
    fn a_dpapi_local_state_key_opens() {
        use base64::Engine;
        use windows_sys::Win32::Foundation::LocalFree;
        use windows_sys::Win32::Security::Cryptography::{CRYPT_INTEGER_BLOB, CryptProtectData};
        let key = [5u8; 32];
        let input = CRYPT_INTEGER_BLOB { cbData: 32, pbData: key.as_ptr() as *mut u8 };
        let mut output = CRYPT_INTEGER_BLOB { cbData: 0, pbData: std::ptr::null_mut() };
        // SAFETY: as in `win::unprotect`.
        let blob = unsafe {
            assert_ne!(CryptProtectData(&input, std::ptr::null(), std::ptr::null(), std::ptr::null(), std::ptr::null(), 0, &mut output), 0);
            let b = std::slice::from_raw_parts(output.pbData, output.cbData as usize).to_vec();
            LocalFree(output.pbData as _);
            b
        };
        let mut stored = b"DPAPI".to_vec();
        stored.extend(blob);
        let dir = std::env::temp_dir().join(format!("mn-local-state-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let file = dir.join("Local State");
        let state = serde_json::json!({"os_crypt": {"encrypted_key": base64::engine::general_purpose::STANDARD.encode(stored)}});
        std::fs::write(&file, state.to_string()).unwrap();
        let got = win::key_at(&file);
        let _ = std::fs::remove_dir_all(&dir);
        assert_eq!(got.unwrap(), key);
    }

    /// With no `Local State`, a write makes it, and the next read gives the same key.
    #[cfg(windows)]
    #[test]
    fn a_missing_local_state_is_made_on_a_write_only() {
        let dir = std::env::temp_dir().join(format!("mn-new-local-state-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let file = dir.join("Marionette").join("Local State");
        assert!(matches!(win::key_or_new(&file, false), Err(NoKey::Missing(_))));
        assert!(!file.exists());
        let made = win::key_or_new(&file, true).map_err(NoKey::reason).unwrap();
        assert_eq!(win::key_or_new(&file, false).map_err(NoKey::reason).unwrap(), made);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_value_without_the_prefix_does_not_open() {
        assert!(open(&Key::Cbc([0; 16]), b"v11abcdabcdabcdabcd").is_err());
    }
}
