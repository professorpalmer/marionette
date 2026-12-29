//! The two read-only peeks of the chat: the spill preview and the image lightbox.
//!
//! React sources: `components/conversation/SpillPreviewModal.tsx` and `ImageLightbox.tsx`, both
//! in the shared `Modal` (a Base UI `Dialog`), opened by `Conversation.tsx` on the
//! `harness-open-spill` and `harness-open-image` events of `lib/agentLinks.ts`.
//!
//! - A link to `spill://<session>/<tool call>` opens the spill preview. It shows "Loading…" until
//!   the host gives the reply of `GET /api/spill/read?uri=<uri>` to [`spill_reply`]
//!   ([`TimelineHost::read_spill`] asks for it).
//! - A call of [`open_image`] opens the lightbox. A `data:` image
//!   decodes here. The host gives the bytes of any other image to [`image_bytes`]
//!   ([`TimelineHost::load_peek_image`] asks for them).
//!
//! Each peek belongs to the session that opened it (`shouldApplySpillPreview`,
//! `clearedSessionOverlays`): a reply for another session is dropped, and a peek does not show
//! over another session.

use rune::{Color, El, Icon, Image, Key, KeyEvent, TextStyle, Tx, col, el, icon, row, text};
use serde_json::Value;

use crate::TimelineHost;
use crate::style::{MN_SANS, MN_TRACKING, mn_color, mn_rem};

/// The open peeks of a window. At most one of each shows.
#[derive(Default)]
pub struct Peek {
    pub spill: Option<Spill>,
    pub image: Option<Lightbox>,
}

/// The open spill preview (React `SpillPreviewState`).
#[derive(Clone, Debug, PartialEq)]
pub struct Spill {
    pub uri: String,
    /// The session that opened it.
    pub session: Option<String>,
    pub body: SpillBody,
    /// The key of the element that gets the focus back at the close.
    pub opener: Option<String>,
}

#[derive(Clone, Debug, PartialEq)]
pub enum SpillBody {
    /// The read is in flight: the body says "Loading…" and the size line says "0 chars".
    Loading,
    Ready { content: String, chars: u64, truncated: bool },
    Failed(String),
}

/// The open lightbox.
#[derive(Clone)]
pub struct Lightbox {
    pub url: String,
    pub session: Option<String>,
    /// None until the bytes arrive.
    pub image: Option<Image>,
    /// The pixel size from the image header. The decode runs on another thread, so the first
    /// view after the bytes arrive has no decoded size yet.
    pub natural: Option<[f32; 2]>,
    pub opener: Option<String>,
}

/// The pixel size in the header of a PNG, GIF or JPEG image.
fn header_size(b: &[u8]) -> Option<[f32; 2]> {
    let be32 = |i: usize| b.get(i..i + 4).map(|s| u32::from_be_bytes([s[0], s[1], s[2], s[3]]) as f32);
    let be16 = |i: usize| b.get(i..i + 2).map(|s| u16::from_be_bytes([s[0], s[1]]) as f32);
    if b.starts_with(b"\x89PNG\r\n\x1a\n") && b.get(12..16) == Some(b"IHDR") {
        return Some([be32(16)?, be32(20)?]);
    }
    if b.starts_with(b"GIF8") {
        let le = |i: usize| b.get(i..i + 2).map(|s| u16::from_le_bytes([s[0], s[1]]) as f32);
        return Some([le(6)?, le(8)?]);
    }
    if b.starts_with(&[0xff, 0xd8]) {
        let mut i = 2;
        while i + 4 <= b.len() {
            if b[i] != 0xff {
                return None;
            }
            let m = b[i + 1];
            if m == 0xff {
                i += 1;
                continue;
            }
            let len = be16(i + 2)? as usize;
            // SOF0..SOF15, not DHT (C4), JPG (C8) or DAC (CC).
            if (0xc0..=0xcf).contains(&m) && !matches!(m, 0xc4 | 0xc8 | 0xcc) {
                return Some([be16(i + 7)?, be16(i + 5)?]);
            }
            i += 2 + len;
        }
    }
    None
}

/// `looksLikeSpillUri`: `spill://{session}/{tool_call}` with safe ids, 200 characters at most.
pub fn looks_like_spill_uri(href: &str) -> bool {
    let t = href.trim();
    let ok = |p: &str| !p.is_empty() && p.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'));
    match t.strip_prefix("spill://").and_then(|r| r.split_once('/')) {
        Some((a, b)) => t.len() <= 200 && ok(a) && ok(b),
        None => false,
    }
}

/// Opens a link of the timeline in a peek when it is one. Returns false for any other link.
pub fn route<S: TimelineHost>(s: &mut S, url: &str, tx: &mut Tx) -> bool {
    let u = url.trim();
    // `classifyTranscriptTarget`: only a spill link opens a peek. React opens the lightbox from a
    // press on a reply image or a `view_image` goal, not from a link.
    if looks_like_spill_uri(u) {
        open_spill(s, u, tx);
        return true;
    }
    false
}

/// The goal of the row `key` of call `id` as React `ActionCard` draws it: a button when a press
/// opens something (`classifyActionGoal`, `lib/agentLinks.ts`), else plain text. `shown` is the
/// text of the row, and `goal` is the exact path, address or command. The button is the opener, so
/// the focus comes back to it at the close.
pub fn goal_link<S: TimelineHost>(key: &str, id: &str, kind: &str, goal: &str, shown: String) -> El {
    let goal = goal.trim().to_owned();
    if goal.is_empty() || !S::goal_opens(kind, &goal) {
        return crate::style::mn_goal_text(shown);
    }
    let tip = goal_tip(kind, &goal);
    // `hover:text-accent/85 hover:underline underline-offset-2`.
    let hover = accent().alpha(0.85);
    let (id, kind) = (id.to_owned(), kind.to_owned());
    el().key(format!("{key}:goal"))
        .shrink()
        .min_w(0.0)
        .role("button")
        .label(tip.clone())
        .help(tip)
        .focusable(true)
        .press_on_return()
        // The global `:focus-visible` outline of `index.css`: 2 px accent, offset -2 px.
        .focus_ring(2.0, -2.0, accent())
        .cursor(rune::Cursor::Pointer)
        .hover_group_pointer()
        .on_press(move |s: &mut S, tx: &mut Tx| {
            tx.instant();
            s.open_goal(&id, &kind, &goal, tx);
        })
        .child(text(shown).key("goal").font(crate::style::MN_FOLD).color(crate::style::mn_goal_color()).group_color(hover).single_line().truncate())
        .child(el().key("underline").pin(Some(0.0), None, Some(0.0), Some(1.0)).h(1.0).fill(hover).group_opacity(0.0, 1.0))
}

/// The title of the goal button. The exact text of a long command stops at 500 letters.
fn goal_tip(kind: &str, goal: &str) -> String {
    let cut = || if goal.chars().count() > 500 { format!("{}...", goal.chars().take(500).collect::<String>()) } else { goal.to_owned() };
    match kind {
        "view_image" => "View image".into(),
        "run_command" | "run_ipython" | "shell" | "bash" | "execute" => cut(),
        "read_file" | "write_file" | "edit_file" | "hash_edit" => format!("Open {goal}"),
        _ if looks_like_spill_uri(goal) => "Open spilled output".into(),
        _ => format!("Open {}", cut()),
    }
}

/// React `isRedundantToolGoal` (`lib/turnProgress.ts`): a model-junk goal ("tool", "null | tail
/// -40") or a goal that only repeats the tool name or its label shows no goal.
pub(crate) fn redundant_goal(tool: &str, goal: &str) -> bool {
    let norm = |s: &str| s.trim().to_lowercase().replace('_', " ").split_whitespace().collect::<Vec<_>>().join(" ");
    let g = norm(goal);
    // Only a command can be "null | tail -40". A search for "null" is a real goal.
    let command = matches!(tool.trim(), "" | "run_command" | "run_command_batch" | "run_terminal");
    let first = goal.split('|').next().filter(|_| command).unwrap_or("").trim().to_lowercase();
    if g.is_empty() || matches!(g.as_str(), "tool" | "function" | "unknown") || matches!(first.as_str(), "null" | "none" | "undefined") {
        return true;
    }
    let kind = norm(tool);
    let label = norm(&crate::style::mn_tool_label(tool));
    (!kind.is_empty() && g == kind) || (!label.is_empty() && g == label)
}

/// `openAgentSpill`: the preview with "Loading…", and the read.
pub fn open_spill<S: TimelineHost>(s: &mut S, uri: &str, tx: &mut Tx) {
    let session = s.active_session_id().map(str::to_owned);
    let opener = tx.focused().map(str::to_owned);
    s.peek_mut().spill = Some(Spill { uri: uri.to_owned(), session, body: SpillBody::Loading, opener });
    tx.focus_when_shown(SPILL_CLOSE, tx.focus_visible());
    s.read_spill(uri, tx);
}

/// The reply of `GET /api/spill/read` for `uri`, read for session `session`. The open preview
/// takes it only when it shows that read and its session is still the active one.
pub fn spill_reply<S: TimelineHost>(s: &mut S, uri: &str, session: Option<&str>, reply: Result<Value, String>) {
    let active = s.active_session_id().map(str::to_owned);
    let Some(open) = s.peek_mut().spill.as_mut() else { return };
    if open.uri != uri || open.body != SpillBody::Loading || open.session.as_deref() != session || active.as_deref() != session {
        return;
    }
    open.body = match reply {
        Ok(v) if v["ok"].as_bool() == Some(true) => {
            if let Some(u) = v["uri"].as_str().filter(|u| !u.is_empty()) {
                open.uri = u.to_owned();
            }
            let content = v["content"].as_str().unwrap_or("").to_owned();
            let chars = v["chars"].as_u64().unwrap_or(content.encode_utf16().count() as u64);
            SpillBody::Ready { content, chars, truncated: v["truncated"].as_bool().unwrap_or(false) }
        }
        Ok(v) => SpillBody::Failed(v["error"].as_str().filter(|e| !e.is_empty()).unwrap_or("Failed to read spill").to_owned()),
        Err(e) => SpillBody::Failed(match http_error_text(&e) {
            "" => "Failed to read spill".into(),
            m => m.to_owned(),
        }),
    };
}

/// The server text of a failed read. `getJSONSoft` gives React the error body of an HTTP error,
/// so the preview shows its `error` alone. The client error text is `<path>: HTTP <code>: <msg>`.
fn http_error_text(e: &str) -> &str {
    let Some(i) = e.find(": HTTP ") else { return e.trim() };
    let rest = &e[i + 7..];
    rest.split_once(": ").map_or(rest, |(_, m)| m).trim()
}

/// `openAgentImage`: the lightbox for an image URL (`http(s)`, `data:` or a path that the host
/// resolves, as `api.imageUrl`).
pub fn open_image<S: TimelineHost>(s: &mut S, url: &str, tx: &mut Tx) {
    let session = s.active_session_id().map(str::to_owned);
    let opener = tx.focused().map(str::to_owned);
    let bytes = data_bytes(url);
    let natural = bytes.as_deref().and_then(header_size);
    let image = bytes.map(|b| s.media_store().image_cache().load(b));
    s.peek_mut().image = Some(Lightbox { url: url.to_owned(), session, image: image.clone(), natural, opener });
    tx.focus_when_shown(IMAGE_CLOSE, tx.focus_visible());
    if image.is_none() {
        s.load_peek_image(url, tx);
    }
}

/// The bytes of the image at `url`, for the open lightbox.
pub fn image_bytes<S: TimelineHost>(s: &mut S, url: &str, bytes: Vec<u8>) {
    let natural = header_size(&bytes);
    let img = s.media_store().image_cache().load(bytes);
    if let Some(open) = s.peek_mut().image.as_mut().filter(|o| o.url == url) {
        open.image = Some(img);
        open.natural = natural;
    }
}

/// The bytes of a base64 `data:` URL.
fn data_bytes(url: &str) -> Option<Vec<u8>> {
    let (head, body) = url.strip_prefix("data:")?.split_once(',')?;
    if !head.ends_with(";base64") {
        return None;
    }
    let mut out = Vec::with_capacity(body.len() * 3 / 4);
    let (mut acc, mut bits) = (0u32, 0u32);
    for c in body.bytes() {
        let v = match c {
            b'A'..=b'Z' => c - b'A',
            b'a'..=b'z' => c - b'a' + 26,
            b'0'..=b'9' => c - b'0' + 52,
            b'+' | b'-' => 62,
            b'/' | b'_' => 63,
            b'=' => break,
            b' ' | b'\n' | b'\r' | b'\t' => continue,
            _ => return None,
        };
        acc = (acc << 6) | u32::from(v);
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((acc >> bits) as u8);
            acc &= (1 << bits) - 1;
        }
    }
    Some(out)
}

/// Closes both peeks. The focus goes back to the element that opened the peek, with its ring
/// when a key closed it.
fn close<S: TimelineHost>(s: &mut S, tx: &mut Tx, by_key: bool) {
    let p = s.peek_mut();
    let opener = p.spill.take().and_then(|o| o.opener).or_else(|| p.image.take().and_then(|o| o.opener));
    p.image = None;
    tx.instant();
    if let Some(key) = opener {
        tx.focus_when_shown(key, by_key);
    }
}

/// A peek shows only over the session that opened it.
fn shown<S: TimelineHost>(s: &S, session: &Option<String>) -> bool {
    s.active_session_id() == session.as_deref()
}

/// `backdrop-blur-sm` (`blur(4px)`, Tailwind 3.4).
const SCRIM_BLUR: f32 = 4.0;

const SPILL_CLOSE: &str = "spill-preview-close";
const IMAGE_CLOSE: &str = "image-lightbox-close";

// The Marionette colors (`marionette_ui::tokens::colors`). This crate does not depend on
// `marionette-ui`, so the values are copied here.
fn panel() -> Color {
    mn_color("#181a1d")
}
fn edge() -> Color {
    mn_color("#2c3036")
}
fn txt() -> Color {
    mn_color("#ececef")
}
fn faint() -> Color {
    mn_color("#8b919a")
}
pub(crate) fn accent() -> Color {
    mn_color("#e0a45a")
}

/// `text-ui-<n>` on the inherited 1.5 line, with the body letter spacing.
fn ui(size: f32) -> TextStyle {
    TextStyle::new(size, 400.0).family(MN_SANS).lh(size * 1.5).tracking(MN_TRACKING)
}

/// The `body` text of `index.css`: `0.8125rem`, `letter-spacing: 0.005em`, line 1.5.
fn body_text() -> TextStyle {
    let size = mn_rem(0.8125);
    TextStyle::new(size, 400.0).family(MN_SANS).lh(size * 1.5).tracking(size * 0.005)
}

/// `font-mono text-ui-11` with a `line` line height. Rune draws SF Mono about 0.016 em a glyph
/// wider than Chrome draws `ui-monospace`, so the tracking takes that back. Measured at 2x on
/// `dialogs-spill-truncated`: an 80-glyph body line ends at x 1532 in React, and 0.0175 em gave
/// 1529 in Rune (pitch 0.27% short); the URI line was 1 px short with 0.0175 em.
fn mono(line: f32) -> TextStyle {
    TextStyle::new(11.0, 400.0).family(rune::tok::Family::SystemMono).lh(11.0 * line).tracking(MN_TRACKING - 11.0 * 0.016)
}

/// lucide `X`.
static X: Icon = Icon {
    name: "peek-close-x",
    view: 24.0,
    body: r#"<path d="M18 6 6 18M6 6l12 12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// The broken-image icon of Chromium: a page with a folded corner, sky, cloud and hill, torn at
/// the lower right. It names its own colors.
static BROKEN_IMAGE: Icon = Icon {
    name: "peek-broken-image",
    view: 16.0,
    body: r##"<path d="M1 1h10l4 4v10H1z" fill="#c8d9ee"/><path d="M11 1v4h4z" fill="#f4f4f4"/><path d="M11 1l4 4h-4z" fill="#dddddd"/><circle cx="5.5" cy="5.5" r="2.2" fill="#ffffff"/><path d="M1 13c3-4 7-4 10-2l-3 4H1z" fill="#5daa48"/><path d="M8 15l7-7v2l-5 5z" fill="#000000"/><path d="M10 15l5-5v5z" fill="#5daa48"/>"##,
};

/// The round close button: `p-1.5 text-faint hover:text-txt border rounded-full`, `title="Close"`.
fn close_button<S: TimelineHost>(key: &'static str, size: f32, border: Color, fill: Option<Color>) -> El {
    let pad = mn_rem(0.375);
    let mut b = row()
        .key(key)
        .role("button")
        // React `title="Close"`: a native tooltip, which the page does not draw.
        .label("Close")
        .focusable(true)
        .press_on_return()
        .padding(pad)
        .radius(size)
        .border(1.0, border)
        .border_layout()
        .cursor(rune::Cursor::Pointer)
        .hover_group()
        .child(icon(&X, size).key(format!("{key}-x")).color(faint()).group_color(txt()))
        .on_press(|s: &mut S, tx: &mut Tx| close(s, tx, false));
    if let Some(f) = fill {
        b = b.fill(f);
    }
    b
}

/// The dialog layer: the backdrop, and `popup` centered over it. A press outside, Escape and
/// the Close button close it.
fn frame<S: TimelineHost>(key: &str, label: &str, backdrop: f32, popup: El) -> El {
    let popup = popup.role("dialog").label(label.to_owned()).modal_tx(true, |s: &mut S, tx: &mut Tx| close(s, tx, true)).on_key(|s: &mut S, k: &KeyEvent, tx: &mut Tx| {
        if k.key == Key::Escape {
            close(s, tx, true);
            return true;
        }
        false
    });
    let viewport = col().key(format!("{key}-viewport")).pin(Some(0.0), Some(0.0), Some(0.0), Some(0.0)).center().child(popup);
    // `backdrop-blur-sm`: `blur(4px)` in Tailwind 3.4. Rune's sigma is the CSS blur radius in
    // points.
    let scrim = el().key(format!("{key}-backdrop")).pin(Some(0.0), Some(0.0), Some(0.0), Some(0.0)).backdrop_blur(SCRIM_BLUR).fill(Color::BLACK.alpha(backdrop));
    el().key(key.to_owned()).pin(Some(0.0), Some(0.0), Some(0.0), Some(0.0)).paint_order(1000).child(scrim).child(viewport)
}

/// The spill preview: `w-[min(920px,92vw)] max-h-[85vh] bg-panel border border-edge rounded-lg`.
fn spill_view<S: TimelineHost>(o: &Spill, window: [f32; 2]) -> El {
    let (size_line, body) = match &o.body {
        SpillBody::Loading => ("0 chars".to_owned(), "Loading\u{2026}".to_owned()),
        SpillBody::Ready { content, chars, truncated } => {
            (format!("{} chars{}", group(*chars), if *truncated { " \u{b7} preview truncated" } else { "" }), if content.is_empty() { "(empty)".into() } else { content.clone() })
        }
        SpillBody::Failed(e) => ("Failed to load".to_owned(), e.clone()),
    };
    let head = row()
        .key("spill-preview-head")
        .w_full()
        .items_center()
        .gap(mn_rem(0.5))
        .px(mn_rem(0.75))
        .py(mn_rem(0.5))
        .border_sides([0.0, 0.0, 1.0, 0.0], edge().alpha(0.6))
        .border_layout()
        .child(
            col()
                .key("spill-preview-title")
                .grow(1.0)
                .shrink()
                .min_w(0.0)
                .child(text(o.uri.clone()).key("spill-preview-uri").font(mono(1.5)).color(accent().alpha(0.9)).single_line().truncate().help(o.uri.clone()))
                .child(text(size_line).key("spill-preview-size").font(ui(10.0)).font_features([(*b"tnum", 1)]).color(faint().alpha(0.7)).single_line()),
        )
        .child(close_button::<S>(SPILL_CLOSE, 14.0, edge().alpha(0.5), None));
    // Chromium draws no empty last line for one final line break of a `pre`; Rune does.
    let body = pre_lines(&body).to_owned();
    let panel_w = 920.0_f32.min(window[0] * 0.92);
    let bar = overflows(&body, panel_w, window[1] * 0.85);
    // `whitespace-pre-wrap break-all`: Rune wraps at spaces, then inside a word that is too long.
    let pre = col()
        .child(text(body).key("spill-preview-text").font(mono(1.375)).color(txt().alpha(0.9)).wrap().selectable(true))
        .scroll(rune::ScrollSpec::default())
        .on_scroll_offset(place_thumb)
        .key("spill-preview-body")
        .grow(1.0)
        .min_w(0.0)
        .min_h(mn_rem(12.0))
        .px(mn_rem(0.75))
        // `py-2`. Rune puts the glyphs of a 15.125 px line half a point lower than Chromium
        // (each row 1 device px lower at 2x, dialogs-spill-truncated), so the top pad is 7.5.
        .pt(mn_rem(0.5) - 0.5)
        .pb(mn_rem(0.5) + 0.5);
    // The `pre` scrolls with the 7 px scrollbar of `index.css`, which takes layout width in
    // Chromium while the text overflows.
    let mut frame = row().key("spill-preview-frame").w_full().min_h(0.0).shrink().child(pre);
    if bar {
        let thumb = THUMB.with(|t| {
            el().key("spill-preview-thumb")
                .w(SCROLLBAR)
                .live_height(&t.height)
                .live_offset(&t.offset)
                .live_opacity(&t.opacity)
                .radius(4.0)
                .fill(edge())
                .hover_fill(mn_color("#3b4046"))
        });
        frame = frame.child(col().key("spill-preview-scrollbar").w(SCROLLBAR).h_full().child(thumb));
    }
    col()
        .key("spill-preview")
        .w(panel_w)
        .max_h(window[1] * 0.85)
        .fill(panel())
        .border(1.0, edge())
        .border_layout()
        .radius(8.0)
        .clip_rounded(8.0)
        // `shadow-2xl`: 0 25px 50px -12px black at 0.25.
        .shadow(25.0, 50.0, Color::BLACK.alpha(0.25))
        .child(head)
        .child(frame)
}

/// The text of a `pre` as Chromium lays it out: one final line break makes no line.
fn pre_lines(s: &str) -> &str {
    s.strip_suffix("\r\n").or_else(|| s.strip_suffix('\n')).unwrap_or(s)
}

/// `*::-webkit-scrollbar { width: 7px }` of `index.css`.
const SCROLLBAR: f32 = 7.0;

/// The thumb of the spill body: its offset, height and opacity follow the scroll box each frame.
struct Thumb {
    offset: rune::Live<[f32; 2]>,
    height: rune::Live<f32>,
    opacity: rune::Live<f32>,
}

thread_local! {
    static THUMB: Thumb = Thumb { offset: rune::Live::new([0.0, 0.0]), height: rune::Live::new(0.0), opacity: rune::Live::new(0.0) };
}

/// Chromium thumb geometry: length `track * viewport / content`, at `offset / max` of the rest.
fn place_thumb(at: rune::ScrollPos) {
    let (view, max) = (at.viewport[1], at.max[1]);
    THUMB.with(|t| {
        if max <= 0.5 || view <= 0.0 {
            t.opacity.set(0.0);
            return;
        }
        let len = (view * view / (view + max)).max(2.0 * SCROLLBAR);
        t.height.set(len);
        t.offset.set([0.0, (at.offset[1] / max).clamp(0.0, 1.0) * (view - len)]);
        t.opacity.set(1.0);
    });
}

/// Does the spill text pass the height of its box? The scrollbar column changes the text width,
/// so the answer comes from the text before layout: each line wraps at the glyphs that fit in
/// the box (`break-all`), at the 6.7 px pitch of 11 px SF Mono. The box gets `max-h-[85vh]` less
/// the borders (2), the head (8 + 16.5 + 15 + 8 + 1) and the `py-2` of the body (16).
fn overflows(body: &str, panel_w: f32, max_h: f32) -> bool {
    let per_row = ((panel_w - 2.0 - 24.0 - SCROLLBAR) / 6.7).floor().max(1.0) as usize;
    let rows: usize = body.split('\n').map(|l| l.chars().count().div_ceil(per_row).max(1)).sum();
    let room = max_h - 2.0 - 48.5 - 16.0;
    rows as f32 * 11.0 * 1.375 > room.max(mn_rem(12.0) - 16.0)
}

/// `toLocaleString()` of a count in the en-US form: `12,345`.
fn group(n: u64) -> String {
    let d = n.to_string();
    let mut out = String::new();
    for (i, ch) in d.chars().enumerate() {
        if i > 0 && (d.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(ch);
    }
    out
}

/// The lightbox: `relative max-w-[90vw] max-h-[90vh]`, the close button at `-top-10 right-0`
/// over the image (`max-h-[80vh] object-contain rounded-lg border border-edge shadow-2xl`).
fn image_view<S: TimelineHost>(o: &Lightbox, window: [f32; 2]) -> El {
    let max = [window[0] * 0.9, window[1] * 0.8];
    let picture = match &o.image {
        Some(img) => {
            let [w, h] = o.natural.or_else(|| img.intrinsic_size()).unwrap_or([0.0, 0.0]);
            let k = if w > 0.0 && h > 0.0 { (max[0] / w).min(max[1] / h).min(1.0) } else { 0.0 };
            el().size(w * k, h * k).border_layout().pixels_fit(img.pixels(), rune::SurfaceFit::Fill)
        }
        // While the image loads, or when it fails, Chromium draws the `<img>` as its broken-image
        // icon (16 px) and the alt text, 20 px high, with the border over them.
        None => row()
            .h(20.0)
            .center_y()
            .child(icon(&BROKEN_IMAGE, 16.0).key("image-lightbox-broken"))
            // The alt text has the `body` font: `0.8125rem` of the root that scales with the
            // window (12.22 px at 1280), with `letter-spacing: 0.005em`.
            .child(text("Enlarged screenshot").font(body_text()).color(txt()).single_line()),
    };
    let picture = picture.key("image-lightbox-image").role("img").label("Enlarged screenshot").radius(8.0).border(1.0, edge()).clip_rounded(8.0).shadow(25.0, 50.0, Color::BLACK.alpha(0.25));
    // `-top-10`. Over the alt look the React button sits 2.5 px lower (measured at 2x: 75 device
    // px above the alt box, not 80).
    let top = if o.image.is_some() { -40.0 } else { -37.5 };
    el().key("image-lightbox")
        .child(picture)
        .child(close_button::<S>(IMAGE_CLOSE, 16.0, edge(), Some(panel())).pin(None, Some(top), Some(0.0), None))
}

/// The open peeks over the whole window, for the active session.
pub fn view<S: TimelineHost>(s: &S, window: [f32; 2]) -> Vec<El> {
    let p = s.peek();
    let mut out = Vec::new();
    if let Some(o) = p.spill.as_ref().filter(|o| shown(s, &o.session)) {
        out.push(frame::<S>("spill-preview-modal", "Spill preview", 0.7, spill_view::<S>(o, window)));
    }
    if let Some(o) = p.image.as_ref().filter(|o| shown(s, &o.session)) {
        out.push(frame::<S>("image-lightbox-modal", "Image preview", 0.85, image_view::<S>(o, window)));
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn spill_uri_shape() {
        assert!(looks_like_spill_uri("spill://abc123/call_1"));
        assert!(!looks_like_spill_uri("spill://abc123"));
        assert!(!looks_like_spill_uri("spill://abc/x/y"));
        assert!(!looks_like_spill_uri("spill://a b/c"));
        assert!(!looks_like_spill_uri("https://x/y"));
    }

    #[test]
    fn counts_group_like_en_us() {
        assert_eq!(group(0), "0");
        assert_eq!(group(999), "999");
        assert_eq!(group(12345), "12,345");
        assert_eq!(group(1234567), "1,234,567");
    }

    #[test]
    fn header_sizes() {
        let mut png = b"\x89PNG\r\n\x1a\n\0\0\0\x0dIHDR".to_vec();
        png.extend_from_slice(&240u32.to_be_bytes());
        png.extend_from_slice(&150u32.to_be_bytes());
        assert_eq!(header_size(&png), Some([240.0, 150.0]));
        assert_eq!(header_size(b"GIF89a\x10\x00\x20\x00"), Some([16.0, 32.0]));
        let jpg = [0xff, 0xd8, 0xff, 0xe0, 0, 4, 0, 0, 0xff, 0xc0, 0, 11, 8, 0, 50, 0, 100, 3];
        assert_eq!(header_size(&jpg), Some([100.0, 50.0]));
        assert_eq!(header_size(b"nope"), None);
    }

    #[test]
    fn http_errors_show_the_server_text() {
        assert_eq!(http_error_text("/api/spill/read?uri=x: HTTP 404: spill not found: call_7"), "spill not found: call_7");
        assert_eq!(http_error_text("GET /api/x: connection refused"), "GET /api/x: connection refused");
        assert_eq!(http_error_text(""), "");
    }

    #[test]
    fn goals_shorten_like_react() {
        use crate::style::{mn_shorten_goal as short, mn_tool_verb};
        assert_eq!(short("/Users/dev/work/shot.png", 72, ""), "shot.png");
        assert_eq!(short("spill://f3caa9860da7/call_7", 72, "run_command"), "spill://f3caa9860da7/call_7");
        assert_eq!(short("/Users/dev/My Work/a.ts", 72, "edit_file"), "a.ts");
        assert_eq!(short("cd /x && cargo  test", 72, "run_command"), "cargo test");
        assert_eq!(short("cd \"a b\"; cd c && ls -la", 72, "run_command"), "ls -la");
        assert_eq!(short("scripts/build.sh", 72, "run_command"), "scripts/build.sh");
        assert_eq!(short("/Users/dev/work/src/", 72, "read_file"), "src");
        assert_eq!(short(".", 72, "run_command"), ".");
        assert_eq!(short("abcdef", 4, "run_command"), "abc\u{2026}");
        assert_eq!(mn_tool_verb("view_image"), "Viewed");
        assert_eq!(mn_tool_verb("read_output"), "Read Output");
        assert_eq!(mn_tool_verb("bash"), "Ran");
        assert_eq!(mn_tool_verb("read"), "Read");
        assert_eq!(mn_tool_verb("grep"), "Search Files");
        assert_eq!(mn_tool_verb("run_swarm"), "Ran swarm");
        assert_eq!(mn_tool_verb("query_wiki"), "Queried wiki");
    }

    #[test]
    fn junk_goals_are_redundant_as_react() {
        assert!(redundant_goal("read_file", "read file"));
        assert!(redundant_goal("read_file", "tool"));
        assert!(redundant_goal("run_command", "null"));
        assert!(redundant_goal("run_command", "None"));
        assert!(redundant_goal("run_command", "UNDEFINED"));
        assert!(redundant_goal("run_command", "null | tail -40"));
        assert!(!redundant_goal("run_command", "pytest -q"));
        assert!(!redundant_goal("read_file", "harness/server.py"));
        assert!(!redundant_goal("view_image", "/Users/dev/work/shot.png"));
    }

    #[test]
    fn a_final_line_break_makes_no_line() {
        assert_eq!(pre_lines("a\nb\n"), "a\nb");
        assert_eq!(pre_lines("a\n\n"), "a\n");
        assert_eq!(pre_lines("a\r\n"), "a");
        assert_eq!(pre_lines("a"), "a");
    }

    #[test]
    fn long_spills_get_the_scrollbar() {
        let line = "line 0001: worker output text for the spill preview, wrapped at the width of the panel";
        let many = vec![line; 120].join("\n");
        assert!(overflows(&many, 920.0, 820.0 * 0.85));
        assert!(!overflows("(empty)", 920.0, 820.0 * 0.85));
        assert!(!overflows(&vec![line; 10].join("\n"), 920.0, 820.0 * 0.85));
        // One long word wraps by glyphs (`break-all`).
        assert!(overflows(&"x".repeat(200 * 130), 920.0, 820.0 * 0.85));
    }

    #[test]
    fn data_urls_decode() {
        assert_eq!(data_bytes("data:image/png;base64,aGk="), Some(b"hi".to_vec()));
        assert_eq!(data_bytes("data:image/png,hi"), None);
    }
}
