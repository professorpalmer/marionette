//! The server prompt queue above the composer card (`ComposerDock.tsx` lines 501-591): a
//! header with the count and "Clear all", one row for each queued prompt (grip, "next" tag,
//! text, image count, remove), and the queue error line under the context list.
//!
//! The app reads the queue (`marionette_ui::shell::QUEUE`) and runs each change
//! (`ComposerHost::queue_op`). The backend runs the head prompt when a turn ends.

use marionette_ui::tokens::{self, colors};
use marionette_ui::{Action, ShellHost};
use rune::tok::TextStyle;
use rune::{DragPayload, El, Icon, Key, KeyEvent, Tx, col, el, icon, row, text};
use serde_json::Value;

use crate::{ComposerHost, body, fast, hovered, track_hover};

/// A change of the queue, run by the app.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Op {
    /// `api.queueRemove`.
    Remove(String),
    /// `api.queueClear`.
    Clear,
    /// `api.queueReorder`: the item at `from` goes to `to`.
    Move { from: usize, to: usize },
    /// `handleQueueEdit`: the text goes into the field, then the item leaves the queue.
    Edit(String),
    /// `api.queueSendNow`: a running turn stops, and this message starts the next one.
    SendNow(String),
}

/// Why a message waits.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Wait {
    /// A turn of its own, after this one (`items`).
    Turn,
    /// A Stop or a restart kept it. Only the user sends it (`held_items`).
    Held,
}

/// The id of the message that a drag carries. The queue can change during the drag.
#[derive(Clone, Debug)]
struct RowDrag(String);

/// The row index under a drag (`queueDragOverIndex`), and the id of the dragged message.
const DRAG_OVER: &str = "composer.queue_drag_over";
const DRAG_FROM: &str = "composer.queue_drag_from";

/// `text-ui-10 uppercase tracking-wider font-semibold`.
const HEAD: TextStyle = tokens::ui(10.0, 600.0).lh(15.0).tracking(0.5);
/// `text-ui-10 font-semibold` ("Clear all").
const CLEAR: TextStyle = tokens::ui(10.0, 600.0).lh(15.0);
/// `text-ui-11`.
const ROW: TextStyle = tokens::ui(11.0, 400.0).lh(16.5);
/// `text-ui-9 uppercase font-bold` ("next", the image count).
const TAG: TextStyle = tokens::ui(9.0, 700.0).lh(13.5);
const TAG_COUNT: TextStyle = tokens::ui(9.0, 600.0).lh(13.5);
/// `text-ui-10` (the error line).
const NOTICE: TextStyle = tokens::ui(10.0, 400.0).lh(15.0);

static GRIP_VERTICAL: Icon = Icon {
    name: "lucide-grip-vertical",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="9" cy="12" r="1"/><circle cx="9" cy="5" r="1"/><circle cx="9" cy="19" r="1"/><circle cx="15" cy="12" r="1"/><circle cx="15" cy="5" r="1"/><circle cx="15" cy="19" r="1"/></g>"#,
};
static IMAGE: Icon = Icon {
    name: "lucide-image",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="18" height="18" x="3" y="3" rx="2" ry="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21"/></g>"#,
};
static ARROW_UP: Icon = Icon {
    name: "lucide-arrow-up",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m5 12 7-7 7 7"/><path d="M12 19V5"/></g>"#,
};
pub(crate) static X: Icon = Icon {
    name: "lucide-x",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></g>"#,
};

/// One queued prompt (`ServerQueueItem`), with the input receipt of the same id when the queue
/// read has one (`inputReceipts.find(r => r.id === item.id)` in `handleQueueEdit`).
#[derive(Clone, Debug, PartialEq)]
pub struct Item {
    pub id: String,
    pub wait: Wait,
    pub text: String,
    /// The count of `images` (the row tag).
    pub images: usize,
    /// The saved image paths of the item (`queued.images`).
    pub image_paths: Vec<String>,
    /// The saved document refs of the item (`queued.documents`).
    pub document_refs: Vec<String>,
    /// The receipt of the item, if the read has one.
    pub receipt: Option<Receipt>,
}

/// One saved attachment (`InputAttachment`): its ref (the path for the send) and its name.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Attachment {
    pub path: String,
    pub name: String,
}

/// An input receipt of the queue read (`InputReceipt`): the literal text (quote marks kept) and
/// the attachments by kind.
#[derive(Clone, Debug, PartialEq)]
pub struct Receipt {
    pub id: String,
    pub original_text: String,
    pub images: Vec<Attachment>,
    pub documents: Vec<Attachment>,
}

/// The content of a queued prompt as composer content (`OriginalDraft`): the quote items and
/// the typed text, the images and the documents.
#[derive(Clone, Debug, PartialEq)]
pub struct Original {
    pub input: marionette_wire::quoted::QuotedInput,
    pub images: Vec<Attachment>,
    pub documents: Vec<Attachment>,
}

/// `receiptDraft`: an attachment of another session.
pub const OTHER_SESSION: &str = "This original contains attachments from another session.";
/// `requireImageCapacity`.
pub const IMAGE_LIMIT: &str = "Maximum 8 images per message. Remove images from the draft before copying this original.";

/// The last part of a path (`path.split(/[\\/]/).pop() || path`).
fn base_name(path: &str) -> String {
    path.rsplit(['/', '\\']).next().filter(|n| !n.is_empty()).unwrap_or(path).to_owned()
}

/// The strings of an array field. Other values drop out.
fn strings(v: &Value) -> Vec<String> {
    v.as_array().map(|a| a.iter().filter_map(Value::as_str).map(str::to_owned).collect()).unwrap_or_default()
}

/// The `receipts` of a queue read. A receipt with no id cannot match an item and drops out.
pub fn receipts(v: &Value) -> Vec<Receipt> {
    let Some(list) = v["receipts"].as_array() else { return Vec::new() };
    list.iter()
        .filter_map(|r| {
            let id = r["id"].as_str().filter(|id| !id.is_empty())?.to_owned();
            let (mut images, mut documents) = (Vec::new(), Vec::new());
            for a in r["attachments"].as_array().map(Vec::as_slice).unwrap_or_default() {
                let Some(path) = a["ref"].as_str() else { continue };
                let att = Attachment { path: path.to_owned(), name: a["name"].as_str().unwrap_or_default().to_owned() };
                match a["kind"].as_str() {
                    Some("image") => images.push(att),
                    Some("document") => documents.push(att),
                    _ => {}
                }
            }
            Some(Receipt { id, original_text: r["original_text"].as_str().unwrap_or_default().to_owned(), images, documents })
        })
        .collect()
}

/// The items of a queue read. React reads the items and the receipts only from a read with
/// `ok` (`if (res.ok) setInputReceipts(res.receipts || [])`).
pub fn parse_items(v: &Value) -> Vec<Item> {
    if v["ok"] != true || v["available"] == false {
        return Vec::new();
    }
    let mut out = rows(v, "items", Wait::Turn);
    out.extend(rows(v, "held_items", Wait::Held));
    out
}

/// The message `id` that the running turn did not read yet, for [`Op::Edit`].
pub fn steer(v: &Value, id: &str) -> Option<Item> {
    rows(v, "steers", Wait::Turn).into_iter().find(|i| i.id == id)
}

fn rows(v: &Value, list: &str, wait: Wait) -> Vec<Item> {
    let found = receipts(v);
    let item = |i: &Value| {
        let id = i["id"].as_str()?.to_owned();
        let image_paths = strings(&i["images"]);
        Some(Item {
            receipt: found.iter().find(|r| r.id == id).cloned(),
            text: i["text"].as_str().unwrap_or_default().to_owned(),
            images: image_paths.len(),
            image_paths,
            document_refs: strings(&i["documents"]),
            wait,
            id,
        })
    };
    v[list].as_array().into_iter().flatten().filter_map(item).collect()
}

/// The items of the queue read of the active session. A failed or loading read has none.
pub fn items<S: ShellHost>(s: &S) -> Vec<Item> {
    s.shell().get(marionette_ui::shell::QUEUE).map(parse_items).unwrap_or_default()
}

impl Item {
    /// The literal text of the prompt: the receipt `original_text` (with the quote marks), else
    /// the item text.
    pub fn literal(&self) -> &str {
        self.receipt.as_ref().map_or(self.text.as_str(), |r| r.original_text.as_str())
    }

    /// `receiptDraft(receipt, session)`, else the item itself: no quote items, its text, its
    /// images and its documents. A receipt attachment whose ref does not start with
    /// `input:<session>:` fails with [`OTHER_SESSION`].
    pub fn original(&self, session: &str) -> Result<Original, String> {
        let Some(r) = &self.receipt else {
            let att = |p: &String| Attachment { path: p.clone(), name: base_name(p) };
            return Ok(Original {
                input: marionette_wire::quoted::QuotedInput { items: Vec::new(), text: self.text.clone() },
                images: self.image_paths.iter().map(att).collect(),
                documents: self.document_refs.iter().map(att).collect(),
            });
        };
        let prefix = format!("input:{session}:");
        if r.images.iter().chain(&r.documents).any(|a| !a.path.starts_with(&prefix)) {
            return Err(OTHER_SESSION.into());
        }
        Ok(Original { input: marionette_wire::quoted::parse_literal(&r.original_text), images: r.images.clone(), documents: r.documents.clone() })
    }
}

/// `requireImageCapacity(existing, incoming)`: a message holds at most 8 images.
pub fn image_capacity(existing: usize, incoming: usize) -> Result<(), String> {
    if existing + incoming > crate::attach::MAX_IMAGES { Err(IMAGE_LIMIT.into()) } else { Ok(()) }
}

/// The first half of `handleQueueEdit`: the content of the item, checked against the images on
/// the composer (`attachedImagesRef.current.length`: images only, not documents). On `Err` the
/// item stays in the queue, and the error text is the queue write error.
pub fn edit_original(item: &Item, session: &str, draft_images: usize) -> Result<Original, String> {
    let original = item.original(session)?;
    image_capacity(draft_images, original.images.len())?;
    Ok(original)
}

/// One file of the queue that needs a review (`QueueRecovery`).
#[derive(Clone, Debug, PartialEq)]
pub struct Recovery {
    /// `kind === "legacy"`.
    pub legacy: bool,
    pub path: String,
    /// None: the file could not be read.
    pub content: Option<String>,
}

/// The `recovery` entries of the queue read (`setQueueRecovery(res.recovery || [])`). A read in
/// the `loading` state has none here.
pub fn recovery(v: Option<&Value>) -> Vec<Recovery> {
    let Some(v) = v.filter(|v| v["state"] != "loading") else { return Vec::new() };
    v["recovery"]
        .as_array()
        .map(|a| {
            a.iter()
                .filter_map(|e| {
                    Some(Recovery { legacy: e["kind"] == "legacy", path: e["path"].as_str()?.to_owned(), content: e["content"].as_str().map(str::to_owned) })
                })
                .collect()
        })
        .unwrap_or_default()
}

/// `onCopyQueueRecovery`: the draft gets the text after a blank line (or is the text).
pub fn with_copy(draft: &str, text: &str) -> String {
    if draft.is_empty() { text.to_owned() } else { format!("{draft}\n\n{text}") }
}

/// The open `details` of the recovery notice: a list of paths.
const RECOVERY_OPEN: &str = "composer.recovery_open";
const SMALL: TextStyle = tokens::ui(12.0, 400.0).lh(19.5);
const SMALL_BOLD: TextStyle = tokens::ui(12.0, 500.0).lh(19.5);

/// `QueueRecoveryNotice`: one collapsed `details` for each entry.
fn recovery_view<S: ComposerHost>(s: &S) -> Vec<El> {
    let c = colors();
    let open: Vec<String> = s.shell().local(RECOVERY_OPEN).and_then(Value::as_array).map(|a| a.iter().filter_map(Value::as_str).map(str::to_owned).collect()).unwrap_or_default();
    recovery(s.shell().get(marionette_ui::shell::QUEUE))
        .into_iter()
        .map(|e| {
            let is_open = open.contains(&e.path);
            let path = e.path.clone();
            let summary = row()
                .key("summary")
                .role("button")
                .label(if e.legacy { "Unassigned legacy prompts" } else { "Prompt queue needs recovery" })
                .w_full()
                .min_h(tokens::rem(2.75))
                .py(tokens::rem(0.625))
                .center_y()
                .cursor(rune::Cursor::Pointer)
                .focusable(true)
                .focus_ring(2.0, 0.0, c.accent)
                .child(text(if e.legacy { "Unassigned legacy prompts" } else { "Prompt queue needs recovery" }).font(body(SMALL_BOLD)).color(c.txt))
                .on_press(move |s: &mut S, _: &mut Tx| {
                    let mut list: Vec<Value> = s.shell().local(RECOVERY_OPEN).and_then(Value::as_array).cloned().unwrap_or_default();
                    match list.iter().position(|v| v.as_str() == Some(path.as_str())) {
                        Some(i) => {
                            list.remove(i);
                        }
                        None => list.push(Value::from(path.clone())),
                    }
                    s.act(Action::Local(RECOVERY_OPEN.into(), Value::Array(list)));
                });
            let mut card = col()
                .key(format!("queue-recovery-{}", e.path))
                .w_full()
                .mb(tokens::rem(0.5))
                .px(tokens::rem(0.75))
                .pb(tokens::rem(0.75))
                .radius(tokens::rem(0.75))
                .border(1.0, c.edge)
                .fill(c.panel2.alpha(0.4))
                .child(summary);
            if is_open {
                card = card
                    .child(text("Original file retained. This content will not run automatically. Review it before sending.").font(body(SMALL)).color(c.muted).wrap())
                    .child(text(e.path.clone()).font(body(SMALL)).color(c.faint).wrap_anywhere());
                match e.content {
                    None => card = card.child(text("File could not be read. Restore read access to inspect it.").font(body(SMALL)).color(c.muted).wrap()),
                    Some(content) => {
                        let copy = content.clone();
                        card = card
                            .child(
                                col()
                                    .key("content")
                                    .w_full()
                                    .my(tokens::rem(0.5))
                                    .max_h(tokens::rem(12.0))
                                    .scroll(rune::ScrollSpec::default())
                                    .px(tokens::rem(0.75))
                                    .py(tokens::rem(0.5))
                                    .radius(tokens::rem(0.5))
                                    .border(1.0, c.edge)
                                    .fill(c.panel)
                                    .child(text(content).font(body(SMALL)).color(c.txt).wrap_anywhere()),
                            )
                            .child(
                                row()
                                    .key("copy")
                                    .role("button")
                                    .label("Copy to composer for review")
                                    .mt(tokens::rem(0.5))
                                    .min_h(tokens::rem(2.75))
                                    .px(tokens::rem(0.75))
                                    .center_y()
                                    .radius(tokens::rem(0.5))
                                    .border(1.0, c.edge2)
                                    .fill(c.panel)
                                    .hover(c.panel2)
                                    .cursor(rune::Cursor::Pointer)
                                    .focusable(true)
                                    .focus_ring(2.0, 2.0, c.accent)
                                    .child(text("Copy to composer for review").font(body(SMALL)).color(c.txt))
                                    .on_press(move |s: &mut S, tx: &mut Tx| {
                                        let next = with_copy(&s.edit().text, &copy);
                                        let end = next.len();
                                        let e = s.edit_mut();
                                        e.replace_text(next);
                                        e.set_caret(end);
                                        e.focused = true;
                                        tx.focus(crate::FIELD_KEY, false);
                                    }),
                            );
                    }
                }
            }
            card
        })
        .collect()
}

/// The recovery notice, then the queue list (`mb-2 space-y-1`). None when both are empty.
pub fn view<S: ComposerHost>(s: &S) -> Option<El> {
    let notes = recovery_view(s);
    let list = queue_list(s);
    if notes.is_empty() {
        return list;
    }
    Some(col().key("queue-dock").w_full().children(notes).children(list))
}

fn queue_list<S: ComposerHost>(s: &S) -> Option<El> {
    let list = items(s);
    if list.is_empty() {
        return None;
    }
    let c = colors();
    let n = list.len();
    let live = list.iter().any(|i| i.wait != Wait::Held);
    // The rows with a place in the order.
    let first = list.iter().position(|i| i.wait == Wait::Turn).unwrap_or(0);
    let turns = list.iter().filter(|i| i.wait == Wait::Turn).count();
    let mut head = row()
        .key("queue-head")
        .w_full()
        .px(tokens::rem(0.25))
        .center_y()
        .child(text(format!("{n} {}", if live { "QUEUED TO SEND" } else { "NOT SENT" })).font(body(HEAD)).color(c.faint))
        .child(el().grow(1.0));
    if n >= 2 {
        let hot = hovered(s, "queue-clear");
        let b = row()
            .key("queue-clear")
            .role("button")
            .label("Clear all")
            .cursor(rune::Cursor::Pointer)
            .focusable(true)
            .focus_ring(1.0, 1.0, c.accent)
            .child(text("Clear all").font(body(CLEAR)).color(if hot { c.muted } else { c.faint }))
            .on_key(|s: &mut S, key: &KeyEvent, tx: &mut Tx| {
                if key.key != Key::Enter || key.mods != rune::Mods::default() {
                    return false;
                }
                if !tx.key_repeat() {
                    s.queue_op(Op::Clear, tx);
                }
                true
            })
            .on_press(|s: &mut S, tx: &mut Tx| s.queue_op(Op::Clear, tx));
        head = head.child(track_hover::<S>(b, "queue-clear"));
    }
    let over = s.shell().local(DRAG_OVER).and_then(Value::as_u64).map(|i| i as usize);
    let from = s.shell().local(DRAG_FROM).and_then(Value::as_str);
    let rows = list.iter().enumerate().map(|(i, item)| match item.wait {
        Wait::Turn => item_row(s, i, Some((i - first, turns)), item, over == Some(i - first), from == Some(item.id.as_str())),
        _ => item_row(s, i, None, item, false, false),
    });
    Some(col().key("queue").w_full().gap(tokens::rem(0.25)).mb(tokens::rem(0.5)).child(head).children(rows))
}

/// `QueueRow.tsx`. `place`: the index and the count of the prompts that have an order.
fn item_row<S: ComposerHost>(s: &S, i: usize, place: Option<(usize, usize)>, item: &Item, over: bool, dragging: bool) -> El {
    let c = colors();
    let key = format!("queue-row-{i}");
    let hot = hovered(s, &key);
    let edge = if over {
        c.accent.alpha(0.4)
    } else if hot {
        c.edge2
    } else {
        c.edge.alpha(0.6)
    };
    let fill = if over { c.accent.alpha(0.05) } else { c.panel2.alpha(0.6) };
    let drag_id = item.id.clone();
    let grip = place.map(|_| row()
        .key("grip")
        .center()
        .cursor(rune::Cursor::Grab)
        .child(icon(&GRIP_VERTICAL, 11.0).color(c.faint))
        .drag_payload(RowDrag(drag_id.clone()))
        .on_payload_drag_start(move |s: &mut S, _: &DragPayload, _: &mut Tx| {
            s.act(Action::Local(DRAG_FROM.into(), Value::from(drag_id.clone())));
        })
        .on_payload_drag_end(|s: &mut S, _, _: &mut Tx| {
            s.act(Action::Local(DRAG_FROM.into(), Value::Null));
            s.act(Action::Local(DRAG_OVER.into(), Value::Null));
        }));
    let tag = match item.wait {
        Wait::Turn => place.is_some_and(|p| p.0 == 0).then(|| ("NEXT", "Runs next", c.accent, c.accent.alpha(0.15))),
        Wait::Held => Some(("NOT SENT", "The agent stopped before it read this", c.muted, c.edge.alpha(0.6))),
    };
    let next = tag.map(|(words, help, ink, fill)| {
        row()
            .key("next")
            .help(help)
            .px(tokens::rem(0.25))
            .py(tokens::rem(0.125))
            .radius(tokens::rem(0.25))
            .fill(fill)
            .child(text(words).font(body(TAG)).color(ink))
    });
    let text_hot = hovered(s, &format!("{key}-text"));
    let edit_id = item.id.clone();
    let words = row()
        .key("text")
        .role("button")
        .label(format!("Edit waiting message: {}", item.text))
        .help(format!("{}\nEdit{}", item.text, if place.is_some() { "; Alt+Up or Alt+Down to reorder" } else { "" }))
        .grow(1.0)
        .min_w(0.0)
        .min_h(tokens::rem(1.5))
        .center_y()
        .radius(tokens::rem(0.25))
        .cursor(rune::Cursor::Pointer)
        .focusable(true)
        .focus_ring(1.0, 1.0, c.accent)
        .child(
            text(item.text.replace('\n', " "))
                .font(body(ROW))
                .color(if text_hot { c.txt } else { c.muted })
                .nowrap()
                .truncate()
                .shrink(),
        )
        .on_key(move |s: &mut S, k: &KeyEvent, tx: &mut Tx| {
            if let Some((kb, n)) = place.filter(|_| k.mods.alt && matches!(k.key, Key::Up | Key::Down)) {
                let to = if k.key == Key::Up { kb.checked_sub(1) } else { Some(kb + 1).filter(|t| *t < n) };
                if let Some(to) = to {
                    s.queue_op(Op::Move { from: kb, to }, tx);
                }
                return true;
            }
            false
        })
        .on_press(move |s: &mut S, tx: &mut Tx| s.queue_op(Op::Edit(edit_id.clone()), tx));
    let words = track_hover::<S>(words, leak(format!("{key}-text")));
    let images = (item.images > 0).then(|| {
        row()
            .key("images")
            .help(format!("{} image attachment(s)", item.images))
            .gap(tokens::rem(0.125))
            .px(tokens::rem(0.25) + 1.0)
            .py(tokens::rem(0.125) + 1.0)
            .center_y()
            .radius(tokens::rem(0.25))
            .fill(c.panel)
            .border(1.0, c.edge.alpha(0.6))
            .child(icon(&IMAGE, 9.0).color(c.faint))
            .child(text(item.images.to_string()).font(body(TAG_COUNT)).color(c.faint))
    });
    let send_key = format!("{key}-send");
    let send_hot = hovered(s, &send_key);
    let send_id = item.id.clone();
    let send = row()
        .key("send")
        .role("button")
        .label(format!("Send: {}", item.text))
        .help("Send. A running turn stops first.")
        .min_w(24.0)
        .min_h(tokens::rem(1.5))
        .center()
        .radius(tokens::rem(0.25))
        .fill(if send_hot { c.panel2 } else { rune::Color::TRANSPARENT })
        .motion(fast())
        .cursor(rune::Cursor::Pointer)
        .focusable(true)
        .focus_ring(1.0, 1.0, c.accent)
        .child(icon(&ARROW_UP, 12.0).color(if send_hot { c.txt } else { c.faint }))
        .on_press(move |s: &mut S, tx: &mut Tx| s.queue_op(Op::SendNow(send_id.clone()), tx));
    let send = track_hover::<S>(send, leak(send_key));
    let x_key = format!("{key}-remove");
    let x_hot = hovered(s, &x_key);
    let remove_id = item.id.clone();
    let remove = row()
        .key("remove")
        .role("button")
        .label(format!("Remove message: {}", item.text))
        .help("Remove")
        .min_w(24.0)
        .min_h(tokens::rem(1.5))
        .center()
        .radius(tokens::rem(0.25))
        .border(1.0, if x_hot { c.risk.alpha(0.2) } else { rune::Color::TRANSPARENT })
        .fill(if x_hot { c.risk.alpha(0.1) } else { rune::Color::TRANSPARENT })
        .motion(fast())
        .cursor(rune::Cursor::Pointer)
        .focusable(true)
        .focus_ring(1.0, 1.0, c.accent)
        .child(icon(&X, 11.0).color(if x_hot { c.risk } else { c.faint }))
        .on_press(move |s: &mut S, tx: &mut Tx| s.queue_op(Op::Remove(remove_id.clone()), tx));
    let remove = track_hover::<S>(remove, leak(x_key));
    let r = row()
        // The focus stays with the message when it moves.
        .key(format!("queue-row-{}", item.id))
        .w_full()
        .gap(tokens::rem(0.5))
        .px(tokens::rem(0.625) + 1.0)
        .py(tokens::rem(0.25) + 1.0)
        .center_y()
        .radius(tokens::rem(0.5))
        .fill(fill)
        .border(1.0, edge)
        .motion(fast())
        .opacity(if dragging { 0.4 } else { 1.0 })
        .children(grip)
        .children(next)
        .child(words)
        .children(images)
        .child(send)
        .child(remove);
    let Some((at, _)) = place else { return track_hover::<S>(r, leak(key)) };
    let r = r
        .on_payload_hover(move |s: &mut S, h: &rune::PayloadHover, _: &mut Tx| {
            let here = Value::from(at as u64);
            let now = s.shell().local(DRAG_OVER).cloned();
            if matches!(h.phase(), rune::PayloadHoverPhase::Leave) {
                if now.as_ref() == Some(&here) {
                    s.act(Action::Local(DRAG_OVER.into(), Value::Null));
                }
            } else if now.as_ref() != Some(&here) {
                s.act(Action::Local(DRAG_OVER.into(), here));
            }
        })
        .on_payload_drop_as::<S, RowDrag>(move |s: &mut S, d: &RowDrag, _, tx: &mut Tx| {
            s.act(Action::Local(DRAG_OVER.into(), Value::Null));
            s.act(Action::Local(DRAG_FROM.into(), Value::Null));
            let from = items(s).iter().filter(|i| i.wait == Wait::Turn).position(|i| i.id == d.0);
            if let Some(from) = from.filter(|from| *from != at) {
                s.queue_op(Op::Move { from, to: at }, tx);
            }
        });
    track_hover::<S>(r, leak(key))
}

/// The hover keys of the rows. A queue holds few rows, and the same keys come back each frame,
/// so the set of leaked strings stays small.
pub(crate) fn leak(key: String) -> &'static str {
    use std::collections::HashSet;
    use std::sync::{Mutex, OnceLock};
    static KEYS: OnceLock<Mutex<HashSet<&'static str>>> = OnceLock::new();
    let mut keys = KEYS.get_or_init(Default::default).lock().unwrap_or_else(|e| e.into_inner());
    if let Some(k) = keys.get(key.as_str()) {
        return k;
    }
    let k: &'static str = Box::leak(key.into_boxed_str());
    keys.insert(k);
    k
}

/// The queue error line (`role="alert" mb-2 px-1 text-ui-10 text-risk`), under the context list.
pub fn notice<S: ComposerHost>(s: &S, max_w: f32) -> Option<El> {
    let message = s.queue_error()?;
    Some(
        row()
            .key("queue-notice")
            .role("alert")
            .w_full()
            .max_w(max_w)
            .mb(tokens::rem(0.5))
            .px(tokens::rem(0.25))
            .child(text(message).font(body(NOTICE)).color(colors().risk)),
    )
}

/// The new order of the items when the item at `from` goes to `to` (`reorderByDrag`).
pub fn moved<T: Clone>(list: &[T], from: usize, to: usize) -> Vec<T> {
    let mut next = list.to_vec();
    if from < next.len() && to < next.len() {
        let item = next.remove(from);
        next.insert(to, item);
    }
    next
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_move_takes_the_item_out_and_puts_it_at_the_target() {
        assert_eq!(moved(&[1, 2, 3, 4], 0, 2), vec![2, 3, 1, 4]);
        assert_eq!(moved(&[1, 2, 3, 4], 3, 0), vec![4, 1, 2, 3]);
        assert_eq!(moved(&[1, 2], 5, 0), vec![1, 2]);
    }

    #[test]
    fn items_take_their_receipt_by_id() {
        let read = serde_json::json!({
            "ok": true, "state": "ready", "available": true,
            "items": [
                {"id": "q1", "text": "plain", "images": ["/Users/dev/work/up/a.png"], "documents": ["/Users/dev/work/up/b.pdf"]},
                {"id": "q2", "text": "model text"}
            ],
            "receipts": [{"id": "q2", "original_text": "\u{FDD0}> a line\nmy reply\n\n\u{FDD1}typed", "attachments": [
                {"ref": "input:s1:img", "kind": "image", "name": "shot.png"},
                {"ref": "input:s1:doc", "kind": "document", "name": "notes.md"}
            ]}, {"attachments": []}]
        });
        let items = parse_items(&read);
        assert_eq!(items.len(), 2);
        assert!(items[0].receipt.is_none());
        assert_eq!(items[0].images, 1);
        assert_eq!(items[1].literal(), "\u{FDD0}> a line\nmy reply\n\n\u{FDD1}typed");
        assert_eq!(items[0].literal(), "plain");
        let o = items[1].original("s1").unwrap();
        assert_eq!(o.input.items.len(), 1);
        assert_eq!(o.input.items[0].quote, "a line");
        assert_eq!(o.input.items[0].reply, "my reply");
        assert_eq!(o.input.text, "typed");
        assert_eq!(o.images, vec![Attachment { path: "input:s1:img".into(), name: "shot.png".into() }]);
        assert_eq!(o.documents[0].name, "notes.md");
        // No receipt: the item text as it is, its paths, and names from the paths.
        let o = items[0].original("s1").unwrap();
        assert!(o.input.items.is_empty());
        assert_eq!(o.input.text, "plain");
        assert_eq!(o.images[0].name, "a.png");
        assert_eq!(o.documents[0].path, "/Users/dev/work/up/b.pdf");
        // A read that is not ok gives no items and no receipts.
        assert!(parse_items(&serde_json::json!({"ok": false, "items": [{"id": "q1"}]})).is_empty());
        // The messages that a Stop kept come last. A steer shows in the chat, not here.
        let read = serde_json::json!({"ok": true, "items": [{"id": "b"}], "held_items": [{"id": "c"}], "steers": [{"id": "a"}]});
        let order: Vec<_> = parse_items(&read).into_iter().map(|i| (i.id, i.wait)).collect();
        assert_eq!(order, [("b".to_owned(), Wait::Turn), ("c".to_owned(), Wait::Held)]);
    }

    #[test]
    fn an_edit_refuses_other_sessions_and_a_ninth_image() {
        let read = serde_json::json!({"ok": true, "items": [{"id": "q1", "text": "t", "images": ["x", "y"]}],
            "receipts": [{"id": "q1", "original_text": "t", "attachments": [{"ref": "input:s1:a", "kind": "image", "name": "a"}, {"ref": "input:s1:b", "kind": "image", "name": "b"}]}]});
        let item = &parse_items(&read)[0];
        assert_eq!(edit_original(item, "s2", 0).unwrap_err(), OTHER_SESSION);
        assert_eq!(edit_original(item, "s1", 7).unwrap_err(), IMAGE_LIMIT);
        assert_eq!(edit_original(item, "s1", 6).unwrap().images.len(), 2);
        assert!(image_capacity(8, 0).is_ok());
        assert!(image_capacity(0, 9).is_err());
    }

    #[test]
    fn recovery_reads_entries_and_copies_after_a_blank_line() {
        let v = serde_json::json!({"ok": false, "recovery": [{"kind": "legacy", "path": "/Users/dev/work/q.json", "content": "a"}, {"kind": "unreadable", "path": "/Users/dev/work/r.json", "content": null}]});
        let r = recovery(Some(&v));
        assert_eq!(r.len(), 2);
        assert!(r[0].legacy && r[0].content.as_deref() == Some("a"));
        assert!(!r[1].legacy && r[1].content.is_none());
        assert!(recovery(Some(&serde_json::json!({"state": "loading", "recovery": [{"kind": "legacy", "path": "x"}]}))).is_empty());
        assert_eq!(with_copy("", "t"), "t");
        assert_eq!(with_copy("d", "t"), "d\n\nt");
    }
}
