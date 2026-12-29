//! Window glass (Electron `translucency.cjs`, React `lib/windowGlass.ts`).
//!
//! One owner of the glass state of the window:
//!
//! - The data: [`Translucency`] with the normalize, defaults, `defaultsVersion` 2 migration and
//!   capabilities of `translucency.cjs`.
//! - The file: `translucency.json`, the same file and format as Electron (`configPath`:
//!   `~/.pmharness/translucency.json`). `HARNESS_STATE_DIR` moves it, as it moves the other state
//!   of the backend. [`init`] reads it once in `setup`. A write runs on a thread of its own.
//! - The bridge: `translucency.get`, `translucency.set` and `translucency.capabilities`
//!   ([`take_post`]).
//! - The window: [`sync`] makes the window transparent while glass shows, and sets its opacity
//!   (`windowOpacityFor`). [`frame`] gives the view the native material and the tint of the frame.
//!
//! Only the window frame thins (`index.css`, `:root[data-marionette-glass]`): the window
//! background is `#0f1113` at `100 - intensity` percent over the material, and the rail, its
//! title band and the gutters are transparent over it (`marionette_ui::tokens::frame_fill`). The
//! chat card, the composer, the status bar, tool cards and flyouts keep opaque fills.
//!
//! A headless run and a parity run (`MARIONETTE_FIXTURES` set) never reach this module: no file
//! is read or written, the fixtures answer the bridge, and the frame stays opaque.

use std::path::{Path, PathBuf};
use std::sync::Mutex;

use rune::{MacVisualEffectMaterial, Tx};
use serde_json::{Value, json};

/// `GLASS_MATERIALS`, in order.
pub const MATERIALS: [Material; 4] = [Material::UnderWindow, Material::Popover, Material::Titlebar, Material::Header];
/// `DEFAULT_INTENSITY` (Soft 40).
pub const DEFAULT_INTENSITY: u8 = 40;
/// `TRANSLUCENCY_DEFAULTS_VERSION`: an older file gets the factory defaults one time.
pub const DEFAULTS_VERSION: u32 = 2;
/// `TRANSLUCENCY_OPACITY_FLOOR` and `TRANSLUCENCY_CURVE` of `opacityRamp`.
const OPACITY_FLOOR: f32 = 0.3;
const CURVE: i32 = 2;

const GET: &str = "/bridge/desktop/translucency.get";
const SET: &str = "/bridge/desktop/translucency.set";
const CAPABILITIES: &str = "/bridge/desktop/translucency.capabilities";

/// `mode`: `clear` (no material) or `glass`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mode {
    Clear,
    Glass,
}

/// `material`: the native material of the frame (React `FROST_LABELS`: Deep, Soft, Bright, Glare).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Material {
    UnderWindow,
    Popover,
    Titlebar,
    Header,
}

impl Material {
    /// The id in the file and on the bridge.
    pub fn id(self) -> &'static str {
        match self {
            Material::UnderWindow => "under-window",
            Material::Popover => "popover",
            Material::Titlebar => "titlebar",
            Material::Header => "header",
        }
    }

    /// `normalizeMaterial`: an unknown value is `popover` (`DEFAULT_GLASS_MATERIAL`).
    fn parse(v: &Value) -> Material {
        MATERIALS.into_iter().find(|m| v.as_str() == Some(m.id())).unwrap_or(Material::Popover)
    }

    /// The `NSVisualEffectView` material that Electron `setVibrancy` gives for this id.
    pub fn mac(self) -> MacVisualEffectMaterial {
        match self {
            Material::UnderWindow => MacVisualEffectMaterial::UnderWindowBackground,
            Material::Popover => MacVisualEffectMaterial::Popover,
            Material::Titlebar => MacVisualEffectMaterial::Titlebar,
            Material::Header => MacVisualEffectMaterial::HeaderView,
        }
    }
}

/// `TranslucencyState`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Translucency {
    /// 0 to 100. 0 is off. In glass mode: the percent of the frame tint that goes away.
    pub intensity: u8,
    /// 0 to 100. In glass mode: the fade of the whole window (`windowOpacityFor`).
    pub fade: u8,
    pub mode: Mode,
    pub material: Material,
}

impl Translucency {
    /// `defaultTranslucencyState`.
    pub fn defaults(glass_supported: bool) -> Self {
        if glass_supported {
            Self { intensity: DEFAULT_INTENSITY, fade: 0, mode: Mode::Glass, material: Material::Popover }
        } else {
            Self { intensity: 0, fade: 0, mode: Mode::Clear, material: Material::Popover }
        }
    }

    /// `normalizeState`.
    pub fn normalize(payload: &Value, glass_supported: bool) -> Self {
        if !(payload.is_object() || payload.is_array()) {
            return Self::defaults(glass_supported);
        }
        let intensity = clamp(field(payload, "intensity"));
        Self {
            intensity,
            fade: clamp(field(payload, "fade")),
            mode: normalize_mode(field(payload, "mode"), glass_supported, intensity),
            material: Material::parse(field(payload, "material")),
        }
    }

    /// `glassActive`.
    pub fn glass_active(&self) -> bool {
        self.mode == Mode::Glass && self.intensity > 0
    }

    /// `windowOpacityFor`: the fade lever in glass mode, the intensity in clear mode.
    pub fn window_opacity(&self) -> f32 {
        opacity_ramp(if self.mode == Mode::Glass { self.fade } else { self.intensity })
    }

    /// `glassFrameKeep`: the percent of the frame tint that stays over the material.
    pub fn frame_keep(&self) -> u8 {
        100 - self.intensity.min(100)
    }

    /// The state with `defaultsVersion` (`withDefaultsVersion`): the file and the bridge replies.
    pub fn json(&self) -> Value {
        json!({
            "intensity": self.intensity,
            "fade": self.fade,
            "mode": if self.mode == Mode::Glass { "glass" } else { "clear" },
            "material": self.material.id(),
            "defaultsVersion": DEFAULTS_VERSION,
        })
    }
}

/// A field of a JSON object. An array has no fields (as `[].intensity` in JavaScript).
fn field<'a>(v: &'a Value, key: &str) -> &'a Value {
    v.get(key).unwrap_or(&Value::Null)
}

/// JavaScript `Number(value)` for a JSON value. A missing field reads as `Null` here
/// (`Number(undefined)` is NaN, `Number(null)` is 0). Each caller maps both to 0.
fn js_number(v: &Value) -> f64 {
    match v {
        Value::Null => 0.0,
        Value::Bool(b) => f64::from(u8::from(*b)),
        Value::Number(n) => n.as_f64().unwrap_or(f64::NAN),
        Value::String(t) => {
            let t = t.trim();
            match t {
                "" => 0.0,
                "Infinity" | "+Infinity" => f64::INFINITY,
                "-Infinity" => f64::NEG_INFINITY,
                // Rust also reads "inf" and "nan". JavaScript does not.
                _ if t.chars().any(|c| c.is_ascii_alphabetic() && !matches!(c, 'e' | 'E')) => f64::NAN,
                _ => t.parse::<f64>().unwrap_or(f64::NAN),
            }
        }
        Value::Array(a) if a.is_empty() => 0.0,
        Value::Array(a) if a.len() == 1 => js_number(&a[0]),
        _ => f64::NAN,
    }
}

/// `clampIntensity`: `Math.round(Number(value))` into 0 to 100. NaN and infinity give 0
/// (`Number.isFinite` fails on both).
fn clamp(v: &Value) -> u8 {
    let n = js_number(v);
    // `Math.round` rounds a half up (to plus infinity).
    let n = (n + 0.5).floor();
    if n.is_finite() { n.clamp(0.0, 100.0) as u8 } else { 0 }
}

/// `normalizeMode`.
fn normalize_mode(v: &Value, glass_supported: bool, legacy_intensity: u8) -> Mode {
    if !glass_supported {
        return Mode::Clear;
    }
    match v.as_str() {
        Some("glass") => Mode::Glass,
        Some("clear") => Mode::Clear,
        _ if legacy_intensity > 0 => Mode::Clear,
        _ => Mode::Glass,
    }
}

/// `opacityRamp`.
fn opacity_ramp(lever: u8) -> f32 {
    let ratio = f32::from(lever.min(100)) / 100.0;
    1.0 - (1.0 - OPACITY_FLOOR) * ratio.powi(CURVE)
}

/// `persistedDefaultsVersion`: 0 for a value that is not an object or has no finite version.
fn persisted_defaults_version(payload: &Value) -> f64 {
    if !(payload.is_object() || payload.is_array()) {
        return 0.0;
    }
    let version = js_number(field(payload, "defaultsVersion"));
    if version.is_finite() { version } else { 0.0 }
}

/// The platform facts of `capabilities(platform, ...)`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Capabilities {
    pub translucency_supported: bool,
    pub glass_supported: bool,
}

impl Capabilities {
    /// macOS has the window materials. Linux and Windows get the Electron Linux answer: Rune
    /// hosts no window material for this app there (the Windows material needs the
    /// `windows-system-material` feature of Rune, which this app does not build).
    pub fn here() -> Self {
        Self::for_platform(cfg!(target_os = "macos"))
    }

    pub fn for_platform(mac: bool) -> Self {
        Self { translucency_supported: mac, glass_supported: mac }
    }

    /// The transparency and the opacity of the window. Without support the window stays solid: the
    /// file can come from the Electron app on Windows, where it asks for glass.
    fn window(&self, state: &Translucency) -> (bool, f32) {
        let opacity = if self.translucency_supported { state.window_opacity() } else { 1.0 };
        (self.glass_supported && state.glass_active(), opacity)
    }

    /// The `capabilities` reply. `isWindows` is false and `windowsBuild` 0 on each platform of
    /// this client (see [`Capabilities::here`]), so `materials` is the full list
    /// (`glassMaterialsFor(false)`).
    pub fn json(&self) -> Value {
        json!({
            "translucencySupported": self.translucency_supported,
            "glassSupported": self.glass_supported,
            "isWindows": false,
            "windowsBuild": 0,
            "materials": MATERIALS.iter().map(|m| m.id()).collect::<Vec<_>>(),
        })
    }
}

/// `loadPersistedTranslucency`: the state of the file, or the factory defaults when the file is
/// missing, is not JSON, or is older than [`DEFAULTS_VERSION`]. The bool is true for the
/// defaults case (`factoryFlipped`): the caller writes them back.
pub fn load_from(raw: Option<&str>, glass_supported: bool) -> (Translucency, bool) {
    let raw = raw.and_then(|t| serde_json::from_str::<Value>(t).ok()).filter(|v| !v.is_null());
    match raw {
        Some(v) if persisted_defaults_version(&v) >= f64::from(DEFAULTS_VERSION) => (Translucency::normalize(&v, glass_supported), false),
        _ => (Translucency::defaults(glass_supported), true),
    }
}

/// The file of the state (Electron `configPath`). `HARNESS_STATE_DIR` moves it with the rest of
/// the backend state.
pub fn config_path() -> PathBuf {
    if let Some(dir) = std::env::var_os("HARNESS_STATE_DIR").filter(|v| !v.is_empty()) {
        return PathBuf::from(dir).join("translucency.json");
    }
    let home = std::env::var_os("HOME").or_else(|| std::env::var_os("USERPROFILE")).map(PathBuf::from).unwrap_or_default();
    home.join(".pmharness").join("translucency.json")
}

/// `writePersistedTranslucency`: pretty JSON with two spaces, as `JSON.stringify(state, null, 2)`.
fn write(path: &Path, state: &Translucency) -> std::io::Result<()> {
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    let text = serde_json::to_string_pretty(&state.json()).map_err(std::io::Error::other)?;
    std::fs::write(path, text)
}

/// The glass of this window: its state, the facts of the platform, the file, and what the window
/// shows now.
struct Glass {
    state: Translucency,
    caps: Capabilities,
    path: PathBuf,
    /// The transparency and the opacity last given to the window. `None`: not given yet.
    applied: Option<(bool, f32)>,
}

/// Set by [`init`] in a window run. `None` in a headless or parity run.
static GLASS: Mutex<Option<Glass>> = Mutex::new(None);
/// The state that waits for its write. A write thread takes it under this lock and writes it
/// before it lets go, so the last state is the last one on disk.
static PENDING: Mutex<Option<(PathBuf, Translucency)>> = Mutex::new(None);

/// Is this a parity run? The fixtures answer the bridge there.
fn fixtures() -> bool {
    std::env::var_os("MARIONETTE_FIXTURES").is_some()
}

/// Reads the file once (`createTranslucencyController`), in `setup`, before the first frame. A
/// headless or parity run does nothing: it must not read or write the real state.
pub fn init(headless: bool) {
    if headless || fixtures() {
        return;
    }
    let caps = Capabilities::here();
    let path = config_path();
    let raw = std::fs::read_to_string(&path).ok();
    let (state, flipped) = load_from(raw.as_deref(), caps.glass_supported);
    eprintln!("glass: {} {:?} (file {})", if caps.glass_supported { "on" } else { "off" }, state, path.display());
    if flipped {
        persist(path.clone(), state);
    }
    *lock(&GLASS) = Some(Glass { state, caps, path, applied: None });
}

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(std::sync::PoisonError::into_inner)
}

/// Writes `state` on a thread of its own (Electron `persistSoon`).
fn persist(path: PathBuf, state: Translucency) {
    *lock(&PENDING) = Some((path, state));
    std::thread::spawn(|| {
        let mut pending = lock(&PENDING);
        if let Some((path, state)) = pending.take() {
            if let Err(e) = write(&path, &state) {
                eprintln!("glass: write failed: {e}");
            }
        }
    });
}

/// The reply of one bridge call, and the change of state of a `set`.
fn answer(g: &mut Glass, path: &str, body: &Value) -> Value {
    match path {
        GET => json!({"state": g.state.json(), "capabilities": g.caps.json()}),
        CAPABILITIES => g.caps.json(),
        _ => {
            // `translucency.set(args[0])`: the bridge body is `{"args": [state]}` (the Settings
            // page `call`). A missing state reads as `null`, which gives the defaults.
            let arg = body.get("args").and_then(|a| a.get(0)).unwrap_or(&Value::Null);
            g.state = Translucency::normalize(arg, g.caps.glass_supported);
            persist(g.path.clone(), g.state);
            g.state.json()
        }
    }
}

/// The seam in `Host::act` (`Action::Post`): answers a `translucency.*` call. True when it took
/// the post. The reply comes as `Ev::Posted`, as a backend post does, so the Settings page reads
/// it from `shell.posted`.
pub fn take_post(h: &mut crate::host::Host, path: &str, body: &Value) -> bool {
    if ![GET, SET, CAPABILITIES].contains(&path) {
        return false;
    }
    let reply = {
        let mut g = lock(&GLASS);
        let Some(g) = g.as_mut() else { return false };
        answer(g, path, body)
    };
    h.shell.posting.insert(path.to_owned());
    let _ = h.ev_tx.send(crate::net::Ev::Posted(path.to_owned(), Ok(reply)));
    if let Some(w) = &h.waker {
        w();
    }
    true
}

/// Runs in each poll: gives the window its transparency and opacity when the state changed
/// (`applyWindowTranslucency`). True when it changed the window, so the view draws again.
pub fn sync(tx: &mut Tx) -> bool {
    let mut g = lock(&GLASS);
    let Some(g) = g.as_mut() else { return false };
    let want = g.caps.window(&g.state);
    if g.applied == Some(want) {
        return false;
    }
    let (transparent, opacity) = want;
    if g.applied.is_none_or(|(t, _)| t != transparent) {
        tx.set_window_transparent(transparent);
    }
    if g.applied.is_none_or(|(_, o)| o != opacity) {
        tx.set_window_opacity(opacity);
    }
    g.applied = Some(want);
    true
}

/// What the frame of the window shows now: the material and the percent of the `#0f1113` tint
/// that stays over it. `None`: no glass, the frame is opaque.
/// React `glassActive(state)`: glass is on in the saved state. The page sets
/// `data-marionette-glass` from the state alone, so the rail text and the panel border follow it
/// even where the material does not show. With no state yet the defaults (glass) apply.
pub fn mode() -> bool {
    lock(&GLASS).as_ref().is_none_or(|g| g.state.glass_active())
}

pub fn frame() -> Option<(Material, u8)> {
    let g = lock(&GLASS);
    let g = g.as_ref()?;
    (g.caps.glass_supported && g.state.glass_active() && g.applied.is_some_and(|(t, _)| t)).then(|| (g.state.material, g.state.frame_keep()))
}

#[cfg(test)]
mod tests {
    use super::*;

    // The cases of `webapp/electron/translucency.test.cjs` that apply to this client.

    fn state(intensity: u8, fade: u8, mode: Mode, material: Material) -> Translucency {
        Translucency { intensity, fade, mode, material }
    }

    #[test]
    fn defaults_are_soft_40_glass_where_glass_works() {
        assert_eq!(Translucency::defaults(true), state(40, 0, Mode::Glass, Material::Popover));
        assert_eq!(Translucency::defaults(false), state(0, 0, Mode::Clear, Material::Popover));
    }

    #[test]
    fn clamp_rounds_and_bounds_the_lever() {
        assert_eq!(clamp(&json!(40.4)), 40);
        assert_eq!(clamp(&json!(40.5)), 41);
        assert_eq!(clamp(&json!(-5)), 0);
        assert_eq!(clamp(&json!(250)), 100);
        assert_eq!(clamp(&json!("72")), 72);
        assert_eq!(clamp(&json!("x")), 0);
        assert_eq!(clamp(&Value::Null), 0);
        assert_eq!(clamp(&json!(true)), 1);
        assert_eq!(clamp(&json!({})), 0);
    }

    #[test]
    fn normalize_keeps_known_values_and_fixes_others() {
        let v = json!({"intensity": 70, "fade": 20, "mode": "glass", "material": "under-window"});
        assert_eq!(Translucency::normalize(&v, true), state(70, 20, Mode::Glass, Material::UnderWindow));
        let v = json!({"intensity": 30, "mode": "clear", "material": "header"});
        assert_eq!(Translucency::normalize(&v, true), state(30, 0, Mode::Clear, Material::Header));
        // An unknown material is the default.
        assert_eq!(Translucency::normalize(&json!({"material": "frost"}), true).material, Material::Popover);
        // Not an object: the defaults.
        assert_eq!(Translucency::normalize(&Value::Null, true), Translucency::defaults(true));
        assert_eq!(Translucency::normalize(&json!("glass"), true), Translucency::defaults(true));
    }

    #[test]
    fn normalize_mode_reads_legacy_files_and_unsupported_platforms() {
        // A file from before the mode field: a lever above 0 was the clear fade.
        assert_eq!(Translucency::normalize(&json!({"intensity": 50}), true).mode, Mode::Clear);
        assert_eq!(Translucency::normalize(&json!({"intensity": 0}), true).mode, Mode::Glass);
        // Without glass the mode is always clear, and the lever stays.
        assert_eq!(Translucency::normalize(&json!({"intensity": 50, "mode": "glass"}), false), state(50, 0, Mode::Clear, Material::Popover));
    }

    #[test]
    fn the_glass_file_of_the_windows_app_keeps_the_window_solid() {
        let file = r#"{"intensity": 40, "fade": 0, "mode": "glass", "material": "popover", "defaultsVersion": 2}"#;
        let caps = Capabilities::for_platform(false);
        let (loaded, _) = load_from(Some(file), caps.glass_supported);
        assert_eq!(caps.window(&loaded), (false, 1.0));
        let mac = Capabilities::for_platform(true);
        assert_eq!(mac.window(&load_from(Some(file), true).0), (true, 1.0));
        assert!(mac.window(&state(100, 0, Mode::Clear, Material::Popover)).1 < 0.31);
    }

    #[test]
    fn glass_is_active_only_in_glass_mode_above_zero() {
        assert!(state(40, 0, Mode::Glass, Material::Popover).glass_active());
        assert!(!state(0, 0, Mode::Glass, Material::Popover).glass_active());
        assert!(!state(40, 0, Mode::Clear, Material::Popover).glass_active());
    }

    #[test]
    fn window_opacity_follows_the_fade_in_glass_and_the_lever_in_clear() {
        let near = |a: f32, b: f32| (a - b).abs() < 1e-6;
        assert!(near(state(40, 0, Mode::Glass, Material::Popover).window_opacity(), 1.0));
        assert!(near(state(40, 100, Mode::Glass, Material::Popover).window_opacity(), 0.3));
        assert!(near(state(40, 50, Mode::Glass, Material::Popover).window_opacity(), 1.0 - 0.7 * 0.25));
        assert!(near(state(100, 0, Mode::Clear, Material::Popover).window_opacity(), 0.3));
        assert!(near(state(0, 100, Mode::Clear, Material::Popover).window_opacity(), 1.0));
    }

    #[test]
    fn frame_keep_is_the_rest_of_the_lever() {
        assert_eq!(state(40, 0, Mode::Glass, Material::Popover).frame_keep(), 60);
        assert_eq!(state(100, 0, Mode::Glass, Material::Popover).frame_keep(), 0);
    }

    #[test]
    fn load_migrates_old_files_to_the_factory_look() {
        // No file, a bad file, and a file before version 2 get the defaults and a write.
        assert_eq!(load_from(None, true), (Translucency::defaults(true), true));
        assert_eq!(load_from(Some("{"), true), (Translucency::defaults(true), true));
        assert_eq!(load_from(Some("null"), true), (Translucency::defaults(true), true));
        assert_eq!(load_from(Some(r#"{"intensity": 80, "mode": "glass", "material": "header"}"#), true), (Translucency::defaults(true), true));
        assert_eq!(load_from(Some(r#"{"intensity": 80, "mode": "glass", "defaultsVersion": 1}"#), true), (Translucency::defaults(true), true));
        // A version 2 file keeps the choice of the user.
        let (st, flipped) = load_from(Some(r#"{"intensity": 0, "fade": 0, "mode": "glass", "material": "titlebar", "defaultsVersion": 2}"#), true);
        assert_eq!((st, flipped), (state(0, 0, Mode::Glass, Material::Titlebar), false));
        let (st, flipped) = load_from(Some(r#"{"intensity": 65, "mode": "glass", "material": "header", "defaultsVersion": "2"}"#), true);
        assert_eq!((st, flipped), (state(65, 0, Mode::Glass, Material::Header), false));
        // Without glass the factory state is clear and off.
        assert_eq!(load_from(None, false), (Translucency::defaults(false), true));
    }

    #[test]
    fn json_round_trips_with_the_version() {
        let st = state(55, 10, Mode::Glass, Material::Titlebar);
        let v = st.json();
        assert_eq!(v, json!({"intensity": 55, "fade": 10, "mode": "glass", "material": "titlebar", "defaultsVersion": 2}));
        assert_eq!(load_from(Some(&v.to_string()), true), (st, false));
    }

    #[test]
    fn capabilities_match_electron_on_macos_and_linux() {
        let materials = json!(["under-window", "popover", "titlebar", "header"]);
        assert_eq!(
            Capabilities::for_platform(true).json(),
            json!({"translucencySupported": true, "glassSupported": true, "isWindows": false, "windowsBuild": 0, "materials": materials})
        );
        assert_eq!(
            Capabilities::for_platform(false).json(),
            json!({"translucencySupported": false, "glassSupported": false, "isWindows": false, "windowsBuild": 0, "materials": materials})
        );
    }

    #[test]
    fn set_normalizes_the_first_argument_and_writes_the_file() {
        let dir = std::env::temp_dir().join(format!("mn-glass-test-{}", std::process::id()));
        let path = dir.join("translucency.json");
        let mut g = Glass { state: Translucency::defaults(true), caps: Capabilities::for_platform(true), path: path.clone(), applied: None };
        let reply = answer(&mut g, SET, &json!({"args": [{"intensity": 140, "mode": "glass", "material": "header"}]}));
        assert_eq!(reply, json!({"intensity": 100, "fade": 0, "mode": "glass", "material": "header", "defaultsVersion": 2}));
        assert_eq!(answer(&mut g, GET, &json!([]))["state"], reply);
        assert_eq!(answer(&mut g, CAPABILITIES, &json!([])), Capabilities::for_platform(true).json());
        // The write runs on its own thread.
        for _ in 0..200 {
            if std::fs::read_to_string(&path).is_ok_and(|t| t.contains("header")) {
                break;
            }
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
        let text = std::fs::read_to_string(&path).expect("written");
        assert_eq!(load_from(Some(&text), true), (g.state, false));
        assert!(text.contains("\n  \"intensity\": 100"), "two-space JSON: {text}");
        let _ = std::fs::remove_dir_all(dir);
    }
}
