//! The app hotkeys (React `App.tsx`, the `keydown` effect "hotkeys", and the Cmd+K listener of
//! `CommandPalette.tsx`).
//!
//! React reads a chord when the Meta key or the Control key is down, on every platform:
//!
//! | Chord | React | Here |
//! | --- | --- | --- |
//! | Cmd/Ctrl+K (no Shift, no Alt) | open or close the palette | [`Hotkey::Palette`] |
//! | Cmd/Ctrl+B | `setLeftOpen((v) => !v)` | [`Hotkey::ToggleRail`] |
//! | Cmd/Ctrl+J | `toggleRight()` | [`Hotkey::ToggleBoard`] |
//! | Cmd/Ctrl+L, Cmd/Ctrl+I | `focusComposer()` | [`Hotkey::FocusComposer`] |
//! | Cmd/Ctrl+N, Cmd/Ctrl+R | `harness-new-session` | [`Hotkey::NewSession`] |
//! | Cmd/Ctrl+` | `openRightTo("terminal")` | [`Hotkey::Terminal`] |
//! | Cmd/Ctrl+W (no Shift, no Alt) | `requestCloseFocusedTab()`, else close the window | [`Hotkey::CloseTab`] |
//! | Cmd/Ctrl+F (no Shift, no Alt) | `useTranscriptFind` | [`Hotkey::Find`] |
//! | Cmd/Ctrl+Plus, Minus, 0 | the View menu of Electron (zoom) | [`Hotkey::Zoom`] |
//! | Cmd/Ctrl+, or Cmd/Ctrl+Shift+J | Settings | `mn_settings::on_key_capture` |
//!
//! Cmd/Ctrl+Shift+M ([`Hotkey::Mono`]) is new here: Mono, the blank screen with floating panels.
//!
//! React ignores each other chord with Shift (`if (e.shiftKey) { ...; return; }`).

use rune::{Key, KeyEvent};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Hotkey {
    Palette,
    ToggleRail,
    ToggleBoard,
    FocusComposer,
    NewSession,
    Terminal,
    CloseTab,
    /// Cmd/Ctrl+Shift+M: Mono, the blank screen with floating panels, and back.
    Mono,
    /// Find in chat (`useTranscriptFind.tsx`).
    Find,
    /// The View menu of Electron: Zoom In (1), Zoom Out (-1), Actual Size (0).
    Zoom(i32),
}

/// The character of a chord with the Meta key or the Control key, lower case.
pub fn chord_char(ev: &KeyEvent) -> Option<char> {
    if !(ev.mods.cmd || ev.mods.ctrl || ev.mods.logo) {
        return None;
    }
    let c = match &ev.key {
        Key::Command(c) => *c,
        Key::Text(t) => {
            let mut chars = t.chars();
            let c = chars.next()?;
            if chars.next().is_some() {
                return None;
            }
            c
        }
        _ => return None,
    };
    Some(c.to_ascii_lowercase())
}

/// The hotkey of `ev`, if it is one.
pub fn hotkey(ev: &KeyEvent) -> Option<Hotkey> {
    let c = chord_char(ev)?;
    // Cmd+` comes first in React, with any other modifier.
    if c == '`' {
        return Some(Hotkey::Terminal);
    }
    if !ev.mods.alt {
        match c {
            '=' | '+' => return Some(Hotkey::Zoom(1)),
            '-' if !ev.mods.shift => return Some(Hotkey::Zoom(-1)),
            '0' if !ev.mods.shift => return Some(Hotkey::Zoom(0)),
            _ => {}
        }
    }
    if ev.mods.shift {
        return (c == 'm' && !ev.mods.alt).then_some(Hotkey::Mono);
    }
    match c {
        // The palette and the close key refuse Alt (`isPaletteShortcut`, `isCloseTabKey`).
        'k' if !ev.mods.alt => Some(Hotkey::Palette),
        'w' if !ev.mods.alt => Some(Hotkey::CloseTab),
        'f' if !ev.mods.alt => Some(Hotkey::Find),
        'b' => Some(Hotkey::ToggleRail),
        'j' => Some(Hotkey::ToggleBoard),
        'i' | 'l' => Some(Hotkey::FocusComposer),
        'n' | 'r' => Some(Hotkey::NewSession),
        _ => None,
    }
}

/// The board tab of the card that holds the focus: a segment `card-<tab>` of the focused path
/// (`features/board` keys each card `card-<tab>`). React `focusedCloseSurface` reads the
/// `right-pane-card-<tab>` id of the focused element's card.
pub fn focused_card(path: Option<&str>) -> Option<&str> {
    path?.split('/').find_map(|seg| seg.strip_prefix("card-")).filter(|t| !t.is_empty())
}

/// Whether Cmd/Ctrl+K stays with the focused code editor (its inline edit, React `Mod-k`, a
/// CodeMirror key of `FileEditorPane.tsx`). Only the file text takes it: `editor-area` of the
/// file pane. The chat also sits in the editor center (`editor-center/chat/...`), and there the
/// key opens the palette, as the React window listener does.
pub fn editor_keeps_mod_k(path: Option<&str>) -> bool {
    path.is_some_and(|p| p.split('/').any(|seg| seg == "editor-area"))
}

/// Whether hotkey `key` of `ev` is a key of the shell in a focused terminal (Ctrl+R, Ctrl+L,
/// Ctrl+B, Ctrl+W): xterm takes the Ctrl letters before the React window listener. Ctrl+K stays the
/// palette, which React takes first.
pub fn shell_keeps(ev: &KeyEvent, key: Hotkey) -> bool {
    ev.mods.ctrl && !ev.mods.logo && matches!(key, Hotkey::ToggleRail | Hotkey::ToggleBoard | Hotkey::FocusComposer | Hotkey::NewSession | Hotkey::CloseTab)
}

#[cfg(test)]
mod tests {
    use super::*;
    use rune::Mods;

    fn ev(key: &str, cmd: bool, ctrl: bool, shift: bool, alt: bool) -> KeyEvent {
        KeyEvent { key: Key::Text(key.into()), mods: Mods { cmd, ctrl, shift, alt, ..Default::default() } }
    }

    #[test]
    fn the_react_chords() {
        assert_eq!(hotkey(&ev("k", true, false, false, false)), Some(Hotkey::Palette));
        assert_eq!(hotkey(&ev("K", false, true, false, false)), Some(Hotkey::Palette));
        assert_eq!(hotkey(&ev("b", true, false, false, false)), Some(Hotkey::ToggleRail));
        assert_eq!(hotkey(&ev("j", false, true, false, false)), Some(Hotkey::ToggleBoard));
        assert_eq!(hotkey(&ev("l", true, false, false, false)), Some(Hotkey::FocusComposer));
        assert_eq!(hotkey(&ev("i", true, false, false, false)), Some(Hotkey::FocusComposer));
        assert_eq!(hotkey(&ev("n", true, false, false, false)), Some(Hotkey::NewSession));
        assert_eq!(hotkey(&ev("r", true, false, false, false)), Some(Hotkey::NewSession));
        assert_eq!(hotkey(&ev("`", true, false, false, false)), Some(Hotkey::Terminal));
        assert_eq!(hotkey(&ev("`", true, false, true, false)), Some(Hotkey::Terminal));
        assert_eq!(hotkey(&ev("w", true, false, false, false)), Some(Hotkey::CloseTab));
        assert_eq!(hotkey(&KeyEvent { key: Key::Command('b'), mods: Mods { cmd: true, ..Default::default() } }), Some(Hotkey::ToggleRail));
    }

    #[test]
    fn the_zoom_keys_of_the_view_menu() {
        assert_eq!(hotkey(&ev("=", true, false, false, false)), Some(Hotkey::Zoom(1)));
        assert_eq!(hotkey(&ev("+", true, false, true, false)), Some(Hotkey::Zoom(1)));
        assert_eq!(hotkey(&ev("-", true, false, false, false)), Some(Hotkey::Zoom(-1)));
        assert_eq!(hotkey(&ev("0", true, false, false, false)), Some(Hotkey::Zoom(0)));
        assert_eq!(hotkey(&ev("0", true, false, false, true)), None);
        assert_eq!(hotkey(&ev("-", false, false, false, false)), None);
    }

    #[test]
    fn guards() {
        // No Meta or Control: no hotkey.
        assert_eq!(hotkey(&ev("b", false, false, false, false)), None);
        assert_eq!(hotkey(&ev("m", true, false, true, false)), Some(Hotkey::Mono));
        assert_eq!(hotkey(&ev("m", true, false, false, false)), None);
        // Shift: only Cmd+` and Cmd+Shift+M (and Cmd+Shift+J, which Settings owns).
        assert_eq!(hotkey(&ev("b", true, false, true, false)), None);
        assert_eq!(hotkey(&ev("j", true, false, true, false)), None);
        // Alt: the palette and the close key refuse it, the App keys do not.
        assert_eq!(hotkey(&ev("k", true, false, false, true)), None);
        assert_eq!(hotkey(&ev("w", true, false, false, true)), None);
        assert_eq!(hotkey(&ev("b", true, false, false, true)), Some(Hotkey::ToggleRail));
        assert_eq!(hotkey(&ev("x", true, false, false, false)), None);
        assert_eq!(hotkey(&KeyEvent { key: Key::Escape, mods: Mods { cmd: true, ..Default::default() } }), None);
    }

    #[test]
    fn the_shell_keeps_its_ctrl_letters() {
        let kept = |c: char, mods: Mods| {
            let ev = KeyEvent { key: Key::Command(c), mods };
            shell_keeps(&ev, hotkey(&ev).unwrap())
        };
        // Off macOS, Ctrl is also the primary key (`cmd`).
        let ctrl = Mods { ctrl: true, cmd: true, ..Default::default() };
        assert!("bijlnrw".chars().all(|c| kept(c, ctrl)));
        assert!(!kept('k', ctrl) && !kept('`', ctrl));
        assert!(!kept('r', Mods { logo: true, cmd: true, ..Default::default() }));
    }

    #[test]
    fn mod_k_stays_with_the_file_text_only() {
        let center = "root/window/body/chat-pane/main-col/chat-box/chat-col/editor-center";
        assert!(editor_keeps_mod_k(Some(&format!("{center}/editor-pane/editor-area/code-src/app.ts"))));
        assert!(!editor_keeps_mod_k(Some(&format!("{center}/chat/composer/composer-card/composer-field-box/composer-field"))));
        assert!(!editor_keeps_mod_k(Some(&format!("{center}/editor-pane/header/revert"))));
        assert!(!editor_keeps_mod_k(None));
    }

    #[test]
    fn the_focused_card() {
        assert_eq!(focused_card(Some("root/window/body/board-side/board/card-git/git-list/#3")), Some("git"));
        assert_eq!(focused_card(Some("root/window/body/chat-pane")), None);
        assert_eq!(focused_card(None), None);
    }
}
