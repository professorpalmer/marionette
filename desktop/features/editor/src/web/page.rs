//! One engine tab for one open HTML or PDF file, and the script that puts the content in it.
//!
//! The engine policy opens only `about:blank` and `http(s):` at the top level, so a tab opens at
//! `about:blank`. Then `Runtime.evaluate` builds the iframe of React in that page:
//!
//! - HTML: `<iframe srcdoc={content} sandbox="allow-same-origin">`, so no script of the file runs.
//! - PDF: `<iframe src={raw}>`, with the bytes of `GET /api/file/raw` from the loopback server of
//!   `serve.rs` at the same path shape, so the viewer title is "raw" as in React. As React, the
//!   URL has no viewer parameter, so the first zoom is the default of the viewer of the engine.

use marionette_web::Web;
use serde_json::{Value, json};

/// What a tab shows.
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub enum Content {
    /// The text of an HTML file.
    Html(String),
    /// The URL of a PDF (`serve::url`).
    Pdf(String),
}

/// The engine tab of one file.
#[derive(Debug, Default)]
pub struct Page {
    pub tab: Option<u64>,
    /// The hash of the content that the tab shows (or that the call in flight sends).
    sent: Option<u64>,
    /// The `Runtime.evaluate` in flight and the hash it sends.
    call: Option<(u64, u64)>,
    /// The frame id of the surface when the content landed. A newer frame shows the content.
    landed_frame: Option<Option<u64>>,
    /// When the loaded tab started to wait for a frame of the size of the box.
    size_wait: Option<std::time::Instant>,
}

/// The longest the content waits for a frame of the size of the box. After it, the content goes
/// at the size that the engine paints, so a preview does not stay blank.
const SIZE_WAIT: std::time::Duration = std::time::Duration::from_secs(3);

pub(super) fn hash(c: &Content) -> u64 {
    use std::hash::{Hash, Hasher};
    let mut h = std::collections::hash_map::DefaultHasher::new();
    c.hash(&mut h);
    h.finish()
}

/// The policy of the page around an HTML file. The `srcdoc` frame gets it too, so the file loads
/// nothing from the network.
const POLICY: &str = "default-src 'none'; img-src data: blob:; style-src 'unsafe-inline'; font-src data:; media-src data: blob:";

/// The page script: a full-size iframe with the content. The panel color is the page fill of
/// the PDF (`bg-panel`); the HTML frame is white (`bg-white`).
pub fn script(c: &Content, panel: &str) -> String {
    let (fill, set) = match c {
        Content::Html(text) => (
            "#ffffff".to_owned(),
            format!(
                "if(!d.getElementById('mn-policy')){{const m=d.createElement('meta');m.id='mn-policy';\
                 m.httpEquiv='Content-Security-Policy';m.content={};d.head.appendChild(m)}}\
                 f.removeAttribute('src');f.setAttribute('sandbox','allow-same-origin');f.title='HTML preview';f.srcdoc={};",
                Value::String(POLICY.to_owned()),
                Value::String(text.clone())
            ),
        ),
        Content::Pdf(url) => (
            panel.to_owned(),
            format!(
                "f.removeAttribute('sandbox');f.removeAttribute('srcdoc');f.title='PDF preview';f.src={};",
                Value::String(url.clone())
            ),
        ),
    };
    format!(
        "(()=>{{const d=document;d.documentElement.style.cssText='height:100%;margin:0;background:{fill}';\
         d.body.style.cssText='height:100%;margin:0;overflow:hidden;background:{fill}';\
         let f=d.getElementById('mn-frame');if(f)f.remove();f=d.createElement('iframe');f.id='mn-frame';\
         f.style.cssText='display:block;width:100%;height:100%;border:0;background:{fill}';\
         {set}d.body.appendChild(f);return true}})()"
    )
}

impl Page {
    /// Opens the tab, sends `content` when the tab is ready (loaded, and its frame has the size
    /// `size` in device pixels) and does not show it yet, and reads the reply of the call. True
    /// when the view must draw again.
    pub fn step(&mut self, web: &mut Web, content: &Content, panel: &str, size: Option<[u32; 2]>) -> bool {
        let mut changed = false;
        if self.tab.is_none() {
            // The engine gives a waiting pop-up to the next tab with the same address, and the page
            // that opened it could then read this file. No page opens this address.
            self.tab = web.open_tab("about:blank#marionette-preview");
            changed |= self.tab.is_some();
        }
        let Some(tab) = self.tab else { return changed };
        let want = hash(content);
        // The host holds a reply until each CDP event queued before it is taken. The app has no
        // other consumer of CDP events, so drop them while the call waits.
        if self.call.is_some()
            && let Some(host) = web.host_mut()
        {
            while host.pop_cdp_event().is_some() {}
        }
        // The reply of the call in flight.
        if let Some((req, h)) = self.call
            && let Some(host) = web.host_mut()
            && let Some(res) = host.take_cdp_response(req)
        {
            self.call = None;
            let ok = res.as_ref().is_ok_and(|v| v.get("exceptionDetails").is_none());
            if ok && h == want {
                self.landed_frame = Some(frame_id(web, tab));
                changed = true;
            } else {
                self.sent = None;
            }
        }
        if self.sent == Some(want) {
            return changed;
        }
        if !web.tab(tab).is_some_and(|t| t.engine_confirmed() && !t.loading) {
            return changed;
        }
        if !sized(web, tab, size) {
            let since = *self.size_wait.get_or_insert_with(std::time::Instant::now);
            if since.elapsed() < SIZE_WAIT {
                return changed;
            }
        }
        self.size_wait = None;
        let Some(host) = web.host_mut() else { return changed };
        if let Some((req, _)) = self.call.take() {
            host.cancel_cdp(req);
        }
        let params = json!({ "expression": script(content, panel), "returnByValue": true });
        if let Ok(req) = host.send_cdp(tab, "Runtime.evaluate", params, None) {
            self.call = Some((req, want));
            self.sent = Some(want);
            self.landed_frame = None;
        }
        changed
    }

    /// True while the loaded tab waits for a frame of the size of the box.
    pub fn waits_for_size(&self) -> bool {
        self.size_wait.is_some()
    }

    /// The tab shows the content: the call landed and the engine painted a frame after it.
    pub fn shown(&self, web: &Web) -> bool {
        match (self.tab, &self.landed_frame) {
            (Some(tab), Some(at)) => frame_id(web, tab).is_some_and(|id| at.is_none_or(|a| id > a)),
            _ => false,
        }
    }

    /// Closes the tab and drops the call in flight.
    pub fn close(&mut self, web: &mut Web) {
        if let Some((req, _)) = self.call.take()
            && let Some(host) = web.host_mut()
        {
            host.cancel_cdp(req);
        }
        if let Some(tab) = self.tab.take() {
            web.close_tab(tab);
        }
        self.sent = None;
        self.landed_frame = None;
        self.size_wait = None;
    }
}

/// True when the latest frame of `tab` has the size `size` (device pixels), within 2 px.
pub(super) fn sized(web: &Web, tab: u64, size: Option<[u32; 2]>) -> bool {
    size.is_some_and(|[w, h]| {
        web.tab(tab)
            .and_then(|t| t.surface.latest())
            .is_some_and(|f| f.size[0].abs_diff(w) <= 2 && f.size[1].abs_diff(h) <= 2)
    })
}

pub(super) fn frame_id(web: &Web, tab: u64) -> Option<u64> {
    web.tab(tab).and_then(|t| t.surface.latest()).map(|f| f.id)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_html_script_sandboxes_the_frame_and_quotes_the_text() {
        let s = script(&Content::Html("<p>a 'b' \"c\"</p>\n<script>x()</script>".into()), "#1e1e1e");
        assert!(s.contains("f.setAttribute('sandbox','allow-same-origin')"));
        assert!(s.contains(r#"f.srcdoc="<p>a 'b' \"c\"</p>\n<script>x()</script>";"#));
        assert!(s.contains("background:#ffffff"));
        // The policy is in the page before the frame.
        assert!(s.find("default-src 'none'").unwrap() < s.find("f.srcdoc=").unwrap());
    }

    #[test]
    fn the_pdf_script_has_no_sandbox_and_the_panel_fill() {
        let s = script(&Content::Pdf("http://127.0.0.1:1/api/file/raw?path=a.pdf&k=x&v=1".into()), "#1e1e1e");
        assert!(s.contains("f.removeAttribute('sandbox')"));
        assert!(s.contains("f.src=\"http://127.0.0.1:1/api/file/raw?path=a.pdf&k=x&v=1\";"));
        assert!(s.contains("background:#1e1e1e"));
    }

    #[test]
    fn no_engine_opens_no_tab() {
        let mut web = Web::default();
        let mut p = Page::default();
        assert!(!p.step(&mut web, &Content::Html("x".into()), "#000", Some([10, 10])));
        assert_eq!(p.tab, None);
        assert!(!p.shown(&web));
    }
}
