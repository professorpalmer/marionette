//! The "Window" group (React `WindowGlassSettings.tsx`, `lib/windowGlass.ts`).
//!
//! React reads the capabilities (`translucency.capabilities`) and the state
//! (`translucency.get`) from Electron when it mounts, and sends each change with
//! `translucency.set`. The group shows only when the window can be translucent.

use crate::{bridge, call, no_electron};
use marionette_ui::settings::{self, Row};
use marionette_ui::tokens::{self, colors, rem};
use marionette_ui::{Action, ShellHost};
use rune::{Color, Drag, El, Phase, Tx, el, row, text};
use serde_json::{Value, json};

/// `shell.local` key: the state of the last change, until `translucency.set` answers.
const PENDING: &str = "general.glass";

/// `DEFAULT_INTENSITY` and `ENABLE_INTENSITY`.
const DEFAULT_INTENSITY: i64 = 40;
/// `DEFAULT_GLASS_MATERIAL`.
const DEFAULT_MATERIAL: &str = "popover";

/// `FROST_LABELS`.
fn frost_label(material: &str) -> &str {
    match material {
        "under-window" => "Deep",
        "popover" => "Soft",
        "titlebar" => "Bright",
        "header" => "Glare",
        other => other,
    }
}

/// `TranslucencyState`.
#[derive(Clone, Debug, PartialEq)]
struct Glass {
    intensity: i64,
    fade: i64,
    mode: &'static str,
    material: &'static str,
}

impl Glass {
    fn json(&self) -> Value {
        json!({"intensity": self.intensity, "fade": self.fade, "mode": self.mode, "material": self.material})
    }
}

/// `defaultTranslucencyState`.
fn default_state() -> Glass {
    Glass { intensity: DEFAULT_INTENSITY, fade: 0, mode: "glass", material: DEFAULT_MATERIAL }
}

/// `clampIntensity`: a whole number from 0 to 100, else 0.
fn clamp(v: &Value) -> i64 {
    let n = match v {
        Value::Number(n) => n.as_f64(),
        Value::String(t) => t.trim().parse::<f64>().ok().or_else(|| t.trim().is_empty().then_some(0.0)),
        Value::Bool(b) => Some(if *b { 1.0 } else { 0.0 }),
        Value::Null => Some(0.0),
        _ => None,
    };
    n.filter(|n| n.is_finite()).map_or(0, |n| (n + 0.5).floor().clamp(0.0, 100.0) as i64)
}

/// `normalizeRendererState`. A material that no Frost choice has becomes the default.
fn normalize(v: &Value) -> Glass {
    if !v.is_object() {
        return default_state();
    }
    let material = match v["material"].as_str() {
        Some("under-window") => "under-window",
        Some("popover") => "popover",
        Some("titlebar") => "titlebar",
        Some("header") => "header",
        _ => DEFAULT_MATERIAL,
    };
    Glass { intensity: clamp(&v["intensity"]), fade: clamp(&v["fade"]), mode: if v["mode"] == "clear" { "clear" } else { "glass" }, material }
}

/// A reply of Electron call `name`, when Electron answered.
fn reply<'a, S: ShellHost>(s: &'a S, name: &str) -> Option<&'a Value> {
    match s.shell().posted(&bridge(name)) {
        Some(Ok(v)) if !no_electron(v) => Some(v),
        _ => None,
    }
}

/// The state that shows: the last change (its `set` reply when it came), else the `get` reply,
/// else the defaults.
fn state<S: ShellHost>(s: &S) -> Glass {
    let pending = s.shell().local(PENDING).filter(|v| v.is_object()).map(normalize);
    if let Some(p) = pending {
        if s.shell().is_posting(&bridge("translucency.set")) {
            return p;
        }
        return reply(s, "translucency.set").map(normalize).unwrap_or(p);
    }
    reply(s, "translucency.get").map(|v| normalize(&v["state"])).unwrap_or_else(default_state)
}

/// `loadTranslucencyCapabilities`: the `capabilities` reply, else the capabilities in the `get`
/// reply.
fn capabilities<S: ShellHost>(s: &S) -> Option<&Value> {
    reply(s, "translucency.capabilities").filter(|v| v.is_object()).or_else(|| reply(s, "translucency.get").map(|v| &v["capabilities"]).filter(|v| v.is_object()))
}

/// Reads the capabilities and the state when the page mounts.
pub(crate) fn mount<S: ShellHost>(s: &mut S) {
    s.act(Action::Local(PENDING.into(), Value::Null));
    s.act(Action::ForgetPost(bridge("translucency.set")));
    call(s, "translucency.capabilities", json!([]));
    call(s, "translucency.get", json!([]));
}

/// `setWindowGlass(partial)`.
fn commit<S: ShellHost>(s: &mut S, partial: Value) {
    let mut next = state(s).json();
    if let (Some(n), Some(p)) = (next.as_object_mut(), partial.as_object()) {
        n.extend(p.clone());
    }
    let next = normalize(&next).json();
    s.act(Action::Local(PENDING.into(), next.clone()));
    call(s, "translucency.set", json!([next]));
}

/// The group, or nothing when the window cannot be translucent.
pub(crate) fn group<S: ShellHost>(s: &S) -> Option<El> {
    let caps = capabilities(s)?;
    if caps["translucencySupported"] != true {
        return None;
    }
    if caps["glassSupported"] != true {
        let build = caps["windowsBuild"].as_i64().filter(|b| *b > 0).map(|b| format!(" This PC has build {b}.")).unwrap_or_default();
        let row = Row::new("glass-row-switch", "Glass window").description(&format!("Glass needs Windows 11 22H2 or later.{build}")).state("Not available").build();
        return Some(settings::group("window-glass-settings", Some("Window"), None, vec![row]));
    }
    let st = state(s);
    let on = st.mode == "glass" && st.intensity > 0;
    let selected = if caps["isWindows"] == true && st.material == "header" { "titlebar" } else { st.material };
    let intensity = st.intensity;
    let mut rows = vec![Row::new("glass-row-switch", "Glass window")
        .description("The desktop shows through a matte blur.")
        .control(crate::switch::<S>("glass-switch", on, "Glass window", false, false, move |s, next| {
            commit(s, json!({"mode": "glass", "intensity": if next { intensity.max(DEFAULT_INTENSITY) } else { 0 }}));
        }))
        .build()];
    if on {
        let state_el = text(st.intensity.to_string()).key("glass-row-tint-state").font(crate::mono11()).color(colors().muted).single_line();
        rows.push(Row::new("glass-row-tint", "Tint").description("Higher values show more of the desktop.").state_el(state_el).control(slider::<S>(st.intensity)).build());
        let materials: Vec<String> = caps["materials"].as_array().into_iter().flatten().filter_map(Value::as_str).map(str::to_owned).collect();
        let buttons = row()
            .key("glass-frost")
            .role("radiogroup")
            .label("Frost")
            .gap(rem(0.25))
            .children(materials.into_iter().map(|m| frost_button::<S>(m.clone(), selected == m)));
        rows.push(Row::new("glass-row-frost", "Frost").description("The native material: macOS vibrancy, or Windows acrylic and mica.").control(buttons).build());
    }
    Some(settings::group("window-glass-settings", Some("Window"), None, rows))
}

/// A Frost choice: `rounded px-2 py-0.5 text-ui-10 border transition-colors`, chosen
/// `bg-accent/15 border-accent/30 text-accent`, else `border-edge text-muted hover:text-txt`.
fn frost_button<S: ShellHost>(material: String, chosen: bool) -> El {
    let c = colors();
    let (fg, hover, fill, border) = if chosen { (c.accent, c.accent, c.accent.alpha(0.15), c.accent.alpha(0.3)) } else { (c.muted, c.txt, Color::TRANSPARENT, c.edge) };
    let label = frost_label(&material).to_owned();
    row()
        .key(format!("glass-frost-{material}"))
        .role("radio")
        .label(label.clone())
        .checked(chosen)
        .focusable(true)
        .cursor(rune::Cursor::Pointer)
        .items_center()
        .px(rem(0.5))
        .py(rem(0.125))
        .radius(settings::radius())
        .fill(fill)
        .border(1.0, border)
        .border_layout()
        .hover_group_pointer()
        .child(text(label).key(format!("glass-frost-{material}-text")).font(settings::font(10.0, 400.0)).color(fg).group_color(hover).hover_motion(settings::fade(), settings::fade()).single_line())
        .on_press(move |s: &mut S, _tx: &mut Tx| commit(s, json!({ "material": material })))
}

/// The Tint range: `<input type="range" min=1 max=100 className="w-32 accent-accent">`, drawn as
/// Chrome draws a range with an accent color on macOS.
fn slider<S: ShellHost>(value: i64) -> El {
    let c = colors();
    let w = rem(8.0);
    let (track_h, thumb) = (SLIDER_TRACK, SLIDER_THUMB);
    let frac = (value.clamp(1, 100) - 1) as f32 / 99.0;
    let x = frac * (w - thumb);
    let top = (thumb - track_h) / 2.0;
    let b = SLIDER_BORDER;
    let track = el().key("glass-tint-track").absolute(0.0, top).w(w).h(track_h).radius(track_h / 2.0).fill(slider_rest()).border(b, slider_edge());
    // The accent part sits inside the border, from the left end to the middle of the thumb.
    let inner_h = track_h - 2.0 * b;
    let filled = el().key("glass-tint-fill").absolute(b, top + b).w((x + thumb / 2.0 - b).max(0.0)).h(inner_h).radius(inner_h / 2.0).fill(c.accent);
    let knob = el().key("glass-tint-thumb").absolute(x, 0.0).size(thumb, thumb).radius(thumb / 2.0).fill(c.accent);
    let pick = move |s: &mut S, d: &Drag| {
        let f = ((d.x - thumb / 2.0) / (d.w - thumb)).clamp(0.0, 1.0);
        let v = (1.0 + f * 99.0).round() as i64;
        commit(s, json!({ "intensity": v }));
    };
    el()
        .key("glass-tint")
        .role("slider")
        .label("Glass tint")
        .range_value(value as f64, 1.0, 100.0)
        .focusable(true)
        .w(w)
        .h(thumb)
        .child(track)
        .child(filled)
        .child(knob)
        .on_drag(move |s: &mut S, d: &mut Drag, _tx: &mut Tx| {
            if matches!(d.phase, Phase::Down | Phase::Move) {
                pick(s, d);
            }
        })
        .on_step(move |s: &mut S, step: i32, _tx: &mut Tx| commit(s, json!({ "intensity": (value + step as i64).clamp(1, 100) })))
}

/// The Chrome range on macOS in the dark scheme (measured on the 2x references): an 8 px track
/// with a 1 px gray border, a dark gray rest, and a 16 px thumb.
const SLIDER_TRACK: f32 = 8.0;
const SLIDER_BORDER: f32 = 1.0;
const SLIDER_THUMB: f32 = 16.0;
fn slider_rest() -> Color {
    tokens::hex("#3b3b3b")
}
fn slider_edge() -> Color {
    tokens::hex("#858585")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalize_keeps_each_frost_choice() {
        assert_eq!(normalize(&json!({"intensity": 40.4, "mode": "glass", "material": "titlebar"})).material, "titlebar");
        assert_eq!(normalize(&json!({"material": "under-window"})).material, "under-window");
        assert_eq!(normalize(&json!({"material": "sheet"})).material, "popover");
        assert_eq!(normalize(&json!({"intensity": 250})).intensity, 100);
        assert_eq!(normalize(&json!({"intensity": "x"})).intensity, 0);
        assert_eq!(normalize(&json!({"mode": "clear"})).mode, "clear");
        assert_eq!(normalize(&Value::Null), default_state());
    }
}
