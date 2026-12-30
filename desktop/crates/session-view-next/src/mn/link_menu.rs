//! The right-click menu of a chat link (Electron `linkContextMenuTemplate`, `main.cjs:1722`):
//! "Open in system browser", "Open in-app browser", "Copy link". Only an allowed external URL
//! gets it (`isAllowedExternalUrl`, `browser-url.cjs:13`).

use rune::{PointerPress, PopupItem, PopupMenu, Tx};

use crate::TimelineHost;

const SYSTEM: &str = "link-open-system";
const IN_APP: &str = "link-open-in-app";
const COPY: &str = "link-copy";

/// `isAllowedExternalUrl`: `mailto:`, `http://` or `https://`, any case, after a trim.
pub fn allowed(url: &str) -> bool {
    let t = url.trim();
    let lower = |n: usize| t.get(..n).map(str::to_ascii_lowercase);
    !t.is_empty() && (lower(7).as_deref() == Some("mailto:") || lower(7).as_deref() == Some("http://") || lower(8).as_deref() == Some("https://"))
}

/// Opens the menu for `url`. False when `url` gets no menu.
pub fn open<S: TimelineHost>(_s: &mut S, url: &str, press: PointerPress, tx: &mut Tx) -> bool {
    if !allowed(url) {
        return false;
    }
    let menu = PopupMenu::new()
        .item(PopupItem::new(SYSTEM, "Open in system browser"))
        .item(PopupItem::new(IN_APP, "Open in-app browser"))
        .item(PopupItem::new(COPY, "Copy link"));
    let url = url.to_owned();
    tx.popup_menu(menu, press, move |s: &mut S, picked, tx| match picked.as_deref() {
        Some(SYSTEM) => s.open_external(&url, tx),
        Some(IN_APP) => s.open_in_app_browser(&url, tx),
        Some(COPY) => tx.copy(url.clone()),
        _ => {}
    });
    true
}

#[cfg(test)]
mod tests {
    use super::allowed;

    #[test]
    fn allowed_urls() {
        for u in ["https://example.com", " HTTP://x ", "mailto:dev@example.com", "MailTo:x"] {
            assert!(allowed(u), "{u}");
        }
        for u in ["", "  ", "file:///etc/hosts", "javascript:x", "ftp://x", "http:/x", "/Users/dev/work/a.rs"] {
            assert!(!allowed(u), "{u}");
        }
    }
}
