//! The Settings overlay: its `shell.local` keys and the parts that every Settings page builds
//! from (React `SettingsLayout.tsx`, `SettingsSwitch.tsx` with `ui/Switch.tsx`,
//! `SettingsCollapse.tsx`).
//!
//! The overlay crate (`features/settings`) draws the title bar, the nav and the content box. A
//! page crate (`features/settings-<id>`) draws only its page, from the parts here, so every page
//! has the same sizes and colors as React.
//!
//! Text sizes are Tailwind `text-ui-*` (px, they do not scale with the window). Spacing and radii
//! are Tailwind rem, so they use `tokens::rem`.

use crate::tokens::{self, colors, rem};
use crate::{Action, ShellHost};
use rune::tok::TextStyle;
use rune::{Anim, Color, Curve, Easing, El, Icon, Tx, col, el, icon, row, text};
use serde_json::{Value, json};

/// `shell.local` key: true while the overlay shows (React `settingsOverlay.ts`).
pub const OPEN: &str = "settings.open";
/// `shell.local` key: the id of the page that shows. No value: `models` (React
/// `useState(() => initialPage || takePendingSettingsPage() || "models")`). The overlay clears it
/// when it closes, so the next open starts on `models` again.
pub const PAGE: &str = "settings.page";
/// The text field of the nav search (`ShellHost::field`).
pub const SEARCH: &str = "settings.search";
/// `shell.local` key: true while the search field has the keyboard focus.
pub const SEARCH_FOCUS: &str = "settings.search_focus";
/// `shell.local` key: the id of the popover (a select menu, a confirm) that a page shows, or no
/// value. A page sets it when it opens a popover and clears it when the popover closes. While it
/// is set, Escape closes the popover first (Base UI closes the inner popup first), then the
/// search, then the overlay.
pub const POPOVER: &str = "settings.popover";
/// `shell.local` key: the open state of each collapse by its id, a JSON object (React
/// `localStorage["pmharness.settings.sectionOpen"]`). The app loads it from that storage key and
/// saves it there.
pub const SECTION_OPEN: &str = "settings.sectionOpen";
/// The React storage key of [`SECTION_OPEN`].
pub const SECTION_OPEN_STORAGE: &str = "pmharness.settings.sectionOpen";
/// The page that shows when nothing asked for another one.
pub const FIRST_PAGE: &str = "models";

/// Is the overlay open?
pub fn is_open(shell: &crate::Shell) -> bool {
    shell.local(OPEN).and_then(Value::as_bool).unwrap_or(false)
}

/// The id of the page that shows.
pub fn current_page(shell: &crate::Shell) -> &str {
    shell.local(PAGE).and_then(Value::as_str).unwrap_or(FIRST_PAGE)
}

/// `shell.local` key: how the overlay opened and its first focus is still to come: `"pointer"`
/// (the gear) or `"key"` (the chord, a page request, the parity storage). The overlay focuses its
/// close button once and clears the key. Chromium draws the ring of that focus (`:focus-visible`)
/// only when a pointer did not open the dialog.
pub const OPENED_BY: &str = "settings.opened_by";

/// Opens the overlay (Ctrl/Cmd+Shift+J). An open overlay stays as it is.
pub fn open<S: ShellHost>(s: &mut S) {
    open_as(s, "key");
}

/// Opens the overlay from a pointer (the gear of the panel bar).
pub fn open_by_pointer<S: ShellHost>(s: &mut S) {
    open_as(s, "pointer");
}

fn open_as<S: ShellHost>(s: &mut S, by: &str) {
    if !is_open(s.shell()) {
        s.act(Action::Local(OPENED_BY.into(), json!(by)));
        s.act(Action::Local(OPEN.into(), json!(true)));
    }
}

/// Opens the overlay on page `id` and clears the search (React `focusSettingsPage`).
pub fn focus_page<S: ShellHost>(s: &mut S, id: &str) {
    *s.field_mut(SEARCH) = rune::TextEdit::new("");
    s.act(Action::Local(PAGE.into(), json!(id)));
    open_as(s, "key");
}

/// Closes the overlay. The search and the page start fresh at the next open, as React mounts a
/// new `SettingsShell`.
pub fn close<S: ShellHost>(s: &mut S) {
    *s.field_mut(SEARCH) = rune::TextEdit::new("");
    s.act(Action::Local(PAGE.into(), Value::Null));
    s.act(Action::Local(SEARCH_FOCUS.into(), json!(false)));
    s.act(Action::Local(OPENED_BY.into(), Value::Null));
    s.act(Action::Local(POPOVER.into(), Value::Null));
    s.act(Action::Local(OPEN.into(), json!(false)));
}

// ---- Text styles ----

/// The body letter spacing: `letter-spacing: 0.005em` of the body size (`0.8125rem`), inherited
/// in px by every element.
pub fn body_tracking() -> f32 {
    tokens::body_size() * 0.005
}

/// `text-ui-<size>` with `font-weight: <weight>`: line height 1.5 (Tailwind preflight), the
/// body letter spacing.
pub fn font(size: f32, weight: f32) -> TextStyle {
    tokens::ui(size, weight).lh(size * 1.5).tracking(body_tracking())
}

/// `uppercase tracking-wide` (0.025em) or `tracking-wider` (0.05em) on `text-ui-<size>`.
pub fn caps(size: f32, weight: f32, em: f32) -> TextStyle {
    tokens::ui(size, weight).lh(size * 1.5).tracking(size * em)
}

/// The hover fade: `transition` with `duration-fast` and the one easing curve.
pub fn fade() -> Anim {
    let [a, b, c, d] = tokens::EASE;
    Anim::new(Curve::tween(tokens::DURATION_FAST, Easing::cubic(a, b, c, d)))
}

/// `rounded-md`: 0.375rem.
pub fn radius_md() -> f32 {
    rem(0.375)
}

/// `rounded`: 0.25rem.
pub fn radius() -> f32 {
    rem(0.25)
}

// ---- SettingsPage, SettingsGroup, SettingsRow ----

/// `SettingsPage`: `max-w-2xl space-y-5`, a header (`text-ui-15 font-semibold` title, `text-ui-12
/// text-muted` description, `space-y-1`), then the groups.
pub fn page(key: &str, title: &str, description: Option<&str>, children: Vec<El>) -> El {
    let c = colors();
    let header = col()
        .key(format!("{key}-header"))
        .w_full()
        .gap(rem(0.25))
        .child(text(title.to_owned()).key(format!("{key}-title")).font(font(15.0, 600.0)).color(c.txt).wrap())
        .children(description.map(|d| text(d.to_owned()).key(format!("{key}-description")).font(font(12.0, 400.0)).color(c.muted).wrap()));
    col().key(key.to_owned()).w_full().max_w(rem(42.0)).gap(rem(1.25)).child(header).children(children)
}

/// `SettingsGroup`: `space-y-1.5`, an optional `text-ui-11 font-medium uppercase tracking-wide
/// text-faint` title and `text-ui-11 text-faint` description, then the rows in a box (`border
/// border-edge/40 rounded-md bg-panel2/40`, `divide-y divide-edge/30`).
pub fn group(key: &str, title: Option<&str>, description: Option<&str>, rows: Vec<El>) -> El {
    let c = colors();
    let rows: Vec<El> = rows
        .into_iter()
        .enumerate()
        .map(|(i, r)| if i > 0 { r.border_sides([1.0, 0.0, 0.0, 0.0], c.edge.alpha(0.3)).border_layout() } else { r })
        .collect();
    let list = col()
        .key(format!("{key}-rows"))
        .role("list")
        .w_full()
        .radius(radius_md())
        .fill(c.panel2.alpha(0.4))
        .border(1.0, c.edge.alpha(0.4))
        .border_layout()
        .children(rows);
    col()
        .key(key.to_owned())
        .role("group")
        .w_full()
        .gap(rem(0.375))
        .children(title.map(|t| text(t.to_uppercase()).key(format!("{key}-title")).font(caps(11.0, 500.0, 0.025)).color(c.faint).wrap()))
        .children(description.map(|d| text(d.to_owned()).key(format!("{key}-description")).font(font(11.0, 400.0)).color(c.faint).wrap()))
        .child(list)
}

/// `SettingsRow`: one setting. Build it with the setters, then `build`.
pub struct Row {
    key: String,
    label: El,
    description: Option<El>,
    state: Option<El>,
    control: Option<El>,
    extra: Vec<El>,
}

impl Row {
    /// A row with a `text-ui-12 text-txt` label.
    pub fn new(key: &str, label: &str) -> Self {
        let l = text(label.to_owned()).key(format!("{key}-label")).font(font(12.0, 400.0)).color(colors().txt).wrap();
        Self::with_label(key, l)
    }

    /// A row with a label that the page draws (React `label: ReactNode`).
    pub fn with_label(key: &str, label: El) -> Self {
        Self { key: key.to_owned(), label, description: None, state: None, control: None, extra: Vec::new() }
    }

    /// The `text-ui-11 text-faint` help line under the label.
    pub fn description(mut self, d: &str) -> Self {
        self.description = Some(text(d.to_owned()).key(format!("{}-description", self.key)).font(font(11.0, 400.0)).color(colors().faint).wrap());
        self
    }

    /// A help line that the page draws.
    pub fn description_el(mut self, d: El) -> Self {
        self.description = Some(d);
        self
    }

    /// The current value in words: `text-ui-11 text-muted`, left of the control.
    pub fn state(mut self, s: &str) -> Self {
        self.state = Some(text(s.to_owned()).key(format!("{}-state", self.key)).font(font(11.0, 400.0)).color(colors().muted).single_line());
        self
    }

    /// A state that the page draws (a colored word, a monospace commit).
    pub fn state_el(mut self, s: El) -> Self {
        self.state = Some(s);
        self
    }

    /// The control at the right end (a switch, a button).
    pub fn control(mut self, c: El) -> Self {
        self.control = Some(c);
        self
    }

    /// Content under the row (`mt-1.5`): an open editor, a result line. Each call adds one.
    pub fn child(mut self, c: El) -> Self {
        self.extra.push(c);
        self
    }

    /// `li.px-3.py-2`: the label column (`min-w-0`) and the right cluster (`gap-2 shrink-0`),
    /// `justify-between gap-3 items-center`, then the content.
    pub fn build(self) -> El {
        let left = col().key(format!("{}-text", self.key)).grow(1.0).min_w(0.0).shrink().child(self.label).children(self.description);
        let right = (self.state.is_some() || self.control.is_some())
            .then(|| row().key(format!("{}-right", self.key)).items_center().gap(rem(0.5)).children(self.state).children(self.control));
        let line = row().key(format!("{}-line", self.key)).w_full().items_center().justify_between().gap(rem(0.75)).child(left).children(right);
        col()
            .key(self.key.clone())
            .role("listitem")
            .w_full()
            .px(rem(0.75))
            .py(rem(0.5))
            .child(line)
            .children((!self.extra.is_empty()).then(|| col().key(format!("{}-extra", self.key)).w_full().mt(rem(0.375)).children(self.extra)))
    }
}

// ---- Buttons ----

/// The three button styles of `SettingsLayout.tsx`.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum ButtonKind {
    /// `SETTINGS_BUTTON`: `rounded px-2.5 py-0.5 font-medium text-ui-10 border`, with the
    /// default border color (Tailwind `gray-200`). The text has the color of its parent, so the
    /// page gives that color (`c.txt` under a `text-txt` parent, `c.muted` under `text-muted`).
    Plain(Color),
    /// `SETTINGS_PRIMARY_BUTTON`: the plain shape with `bg-accent/15 hover:bg-accent/25
    /// text-accent border-accent/30`.
    Primary,
    /// `SETTINGS_QUIET_BUTTON`: `text-muted hover:text-txt text-ui-10`, no box.
    Quiet,
}

/// A Settings button. `disabled` draws it at `opacity-30` and drops the press (React
/// `disabled:opacity-30`). The press handler gets the `Tx`. React gives these buttons no focus
/// style, so the button keeps the default focus ring (Chromium's default `:focus-visible` ring).
pub fn button<S: ShellHost>(key: &str, label: &str, kind: ButtonKind, disabled: bool, on_press: impl Fn(&mut S, &mut Tx) + 'static) -> El {
    let c = colors();
    let (fg, hover_fg, fill, hover_fill, border) = match kind {
        ButtonKind::Plain(parent) => (parent, parent, Color::TRANSPARENT, Color::TRANSPARENT, Some(tokens::hex("#e5e7eb"))),
        ButtonKind::Primary => (c.accent, c.accent, c.accent.alpha(0.15), c.accent.alpha(0.25), Some(c.accent.alpha(0.3))),
        ButtonKind::Quiet => (c.muted, c.txt, Color::TRANSPARENT, Color::TRANSPARENT, None),
    };
    let weight = if kind == ButtonKind::Quiet { 400.0 } else { 500.0 };
    let name = label.to_owned();
    let label = text(label.to_owned()).key(format!("{key}-text")).font(font(10.0, weight)).color(fg).single_line();
    let label = if disabled { label } else { label.group_color(hover_fg) };
    let mut b = row()
        .key(key.to_owned())
        .role("button")
        .label(name)
        .focusable(!disabled)
        .disabled(disabled)
        .items_center()
        .fill(fill)
        .child(label);
    if let Some(border) = border {
        b = b.px(rem(0.625)).py(rem(0.125)).radius(radius()).border(1.0, border).border_layout();
    }
    if disabled {
        return b.opacity(0.3);
    }
    b.cursor(rune::Cursor::Pointer)
        .hover(hover_fill)
        .hover_group_pointer()
        .hover_motion(fade(), fade())
        .on_press(on_press)
}

// ---- SettingsSwitch ----

/// `SettingsSwitch` with `SwitchTrack`: a `w-9 h-5 rounded-full` track (`bg-accent/80` on,
/// `bg-edge` off) and a `w-4 h-4` knob at `top-0.5 left-0.5` (`translate-x-4 bg-txt` on,
/// `bg-muted` off). A press calls `on_change` with the next value.
///
/// The React button is taller than the track: the track is an inline block on the text baseline,
/// so the button also holds the descent of the line under it (probed 2026-12-12: button 33.8 x
/// 23.6 CSS px, track 18.8 px tall at the top). The row centers the button, not the track.
/// The focus ring (`outline-1 outline-accent`, with the `index.css` offset of -2 px) goes around
/// the button, and the track (`relative`) paints over it, so only the arc under the track shows.
pub fn switch<S: ShellHost>(key: &str, on: bool, label: &str, disabled: bool, on_change: impl Fn(&mut S, bool) + 'static) -> El {
    let c = colors();
    let (w, h, knob, inset) = (rem(2.25), rem(1.25), rem(1.0), rem(0.125));
    let box_h = h + rem(SWITCH_BELOW_REM);
    let knob_el = el()
        .key(format!("{key}-knob"))
        .absolute(inset + if on { rem(1.0) } else { 0.0 }, inset)
        .w(knob)
        .h(knob)
        .radius(knob / 2.0)
        .fill(if on { c.txt } else { c.muted });
    let track = el()
        .key(format!("{key}-track"))
        .absolute(0.0, 0.0)
        .w(w)
        .h(h)
        .radius(h / 2.0)
        .fill(if on { c.accent.alpha(0.8) } else { c.edge })
        .child(knob_el);
    // The ring of the button, painted before the track.
    let ring = el().key(format!("{key}-ring")).absolute(0.0, 0.0).w(w).h(box_h).radius(box_h / 2.0).inert();
    let ring = if disabled { ring } else { ring.focus_ring_for(key.to_owned(), 1.0, -2.0, c.accent) };
    let b = el()
        .key(key.to_owned())
        .role("switch")
        .label(label.to_owned())
        .checked(on)
        .focusable(!disabled)
        .disabled(disabled)
        .no_focus_ring()
        .w(w)
        .h(box_h)
        .radius(box_h / 2.0)
        .child(ring)
        .child(track);
    if disabled {
        return b.opacity(0.3);
    }
    b.cursor(rune::Cursor::Pointer).on_press(move |s: &mut S, _tx: &mut Tx| on_change(s, !on))
}

/// The switch of a row that is not a `SettingsSwitch` (Models, Accounts worker platforms): a
/// `flex rounded-full aria-disabled:opacity-50 focus-visible:outline-2 outline-accent` button
/// around a `SwitchTrack`. A flex button has no line box, so it is as tall as the track. Its ring
/// (`outline-2` with the `index.css` offset of -2 px) lies in the outer 2 px of the button, and the
/// track (`relative`) paints over it, as in [`switch`]. A busy switch (`busy`) is half opaque and
/// still takes focus; `on_change` decides what a press does then.
pub fn switch_flex<S: ShellHost>(key: &str, on: bool, label: &str, busy: bool, on_change: impl Fn(&mut S, bool) + 'static) -> El {
    let c = colors();
    let (w, h, knob, inset) = (rem(2.25), rem(1.25), rem(1.0), rem(0.125));
    let knob_el = el()
        .key(format!("{key}-knob"))
        .absolute(inset + if on { rem(1.0) } else { 0.0 }, inset)
        .w(knob)
        .h(knob)
        .radius(knob / 2.0)
        .fill(if on { c.txt } else { c.muted });
    let track = el()
        .key(format!("{key}-track"))
        .absolute(0.0, 0.0)
        .w(w)
        .h(h)
        .radius(h / 2.0)
        .fill(if on { c.accent.alpha(0.8) } else { c.edge })
        .child(knob_el);
    let ring = el().key(format!("{key}-ring")).absolute(0.0, 0.0).w(w).h(h).radius(h / 2.0).inert().focus_ring_for(key.to_owned(), 2.0, -2.0, c.accent);
    let b = el()
        .key(key.to_owned())
        .role("switch")
        .label(label.to_owned())
        .checked(on)
        .focusable(true)
        .no_focus_ring()
        .w(w)
        .h(h)
        .radius(h / 2.0)
        .cursor(rune::Cursor::Pointer)
        .on_press(move |s: &mut S, _tx: &mut Tx| on_change(s, !on))
        .child(ring)
        .child(track);
    if busy { b.opacity(0.5) } else { b }
}

/// The line descent under the switch track (see [`switch`]): the half leading plus the font
/// descent of the 12.2 px system font with an 18.3 px line, 4.82 CSS px at a 15.02 px root.
const SWITCH_BELOW_REM: f32 = 0.321;

// ---- SettingsCollapse ----

/// The open state of collapse `id`: the stored value, else `default_open`.
pub fn section_open(shell: &crate::Shell, id: &str, default_open: bool) -> bool {
    shell.local(SECTION_OPEN).and_then(|m| m.get(id)).and_then(Value::as_bool).unwrap_or(default_open)
}

/// Stores the open state of collapse `id` (React `persistSettingsSectionOpen`).
pub fn set_section_open<S: ShellHost>(s: &mut S, id: &str, open: bool) {
    let mut map = s.shell().local(SECTION_OPEN).cloned().filter(Value::is_object).unwrap_or_else(|| json!({}));
    map[id] = json!(open);
    s.act(Action::Local(SECTION_OPEN.into(), map));
}

/// `SettingsCollapse`: a chevron title (`uppercase tracking-wider text-ui-10 text-faint
/// font-semibold`, `group-hover:text-txt`), an optional summary (`· summary`, `text-faint/80`,
/// normal case, `tracking-normal`), and the body (`space-y-2`) while open.
pub struct Collapse {
    id: String,
    title: String,
    summary: Option<String>,
    default_open: bool,
    force_open: bool,
    framed: bool,
}

impl Collapse {
    pub fn new(id: &str, title: &str) -> Self {
        Self { id: id.to_owned(), title: title.to_owned(), summary: None, default_open: true, force_open: false, framed: true }
    }

    pub fn summary(mut self, s: &str) -> Self {
        self.summary = Some(s.to_owned());
        self
    }

    pub fn default_open(mut self, open: bool) -> Self {
        self.default_open = open;
        self
    }

    /// Open whatever the stored state is (React `forceOpen`).
    pub fn force_open(mut self, force: bool) -> Self {
        self.force_open = force;
        self
    }

    /// Drop the default frame `space-y-2 border-t border-edge pt-3` (a page that passes its own
    /// `className`). The body keeps `space-y-2`.
    pub fn unframed(mut self) -> Self {
        self.framed = false;
        self
    }

    /// Is it open in `shell`?
    pub fn is_open(&self, shell: &crate::Shell) -> bool {
        self.force_open || section_open(shell, &self.id, self.default_open)
    }

    /// Draws the collapse. `body` is drawn only while it is open.
    pub fn build<S: ShellHost>(self, s: &S, body: impl FnOnce() -> Vec<El>) -> El {
        let c = colors();
        let shown = self.is_open(s.shell());
        let id = self.id.clone();
        let key = format!("settings-collapse-{}", self.id);
        let chevron = icon(if shown { &CHEVRON_DOWN } else { &CHEVRON_RIGHT }, 12.0).key(format!("{key}-chevron")).color(c.faint).group_color(c.txt);
        let title = text(self.title.to_uppercase()).key(format!("{key}-title")).font(caps(10.0, 600.0, 0.05)).color(c.faint).group_color(c.txt).truncate().shrink();
        let summary = self
            .summary
            .as_ref()
            .map(|sum| text(format!("· {sum}")).key(format!("{key}-summary")).font(font(10.0, 400.0).tracking(0.0)).color(c.faint.alpha(0.8)).single_line());
        let default_open = self.default_open;
        let head = row()
            .key(format!("{key}-button"))
            .role("button")
            .label(self.title.clone())
            .expanded(shown)
            .focusable(true)
            .w_full()
            .items_center()
            .gap(rem(0.375))
            .radius(radius())
            .cursor(rune::Cursor::Pointer)
            .hover_group_pointer()
            // `focus-visible:outline outline-1 outline-accent`, offset 0.
            .focus_ring(1.0, 0.0, c.accent)
            .on_press(move |s: &mut S, _tx: &mut Tx| {
                let open = section_open(s.shell(), &id, default_open);
                set_section_open(s, &id, !open);
            })
            .child(chevron)
            .child(title)
            .children(summary);
        let body = shown.then(|| col().key(format!("{key}-body")).w_full().gap(rem(0.5)).children(body()));
        let out = col().key(key).w_full().gap(rem(0.5)).child(head).children(body);
        if self.framed {
            out.border_sides([1.0, 0.0, 0.0, 0.0], c.edge).border_layout().pt(rem(0.75))
        } else {
            out
        }
    }
}

/// Lucide `ChevronRight`.
pub static CHEVRON_RIGHT: Icon = Icon {
    name: "lucide-chevron-right",
    view: 24.0,
    body: r#"<path d="m9 18 6-6-6-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// Lucide `ChevronDown`.
pub static CHEVRON_DOWN: Icon = Icon {
    name: "lucide-chevron-down",
    view: 24.0,
    body: r#"<path d="m6 9 6 6 6-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// A box that a page crate draws in, while its crate is off: the content box stays empty.
pub fn empty_page() -> El {
    el().key("settings-page-empty").w_full()
}
