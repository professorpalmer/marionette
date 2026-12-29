//! Attachments on the composer (`ComposerAttachmentTray.tsx`, `handlePaste` and
//! `handleComposerDrop` in `Conversation.tsx`). A paste or a drop uploads each image or file
//! (`POST /api/upload`). When the upload is done, a 40 pt tile shows above the field. The send
//! carries the saved image paths as `images` and the other files as `documents`.
//!
//! A file or folder in the open workspace is an `@` mention in the draft, not an upload. A file
//! over the upload cap goes into the draft as its disk path. A folder outside the workspace
//! uploads its first 40 files, and opens as the workspace when it has none.

use std::io::Read as _;
use std::path::{Path, PathBuf};
use std::sync::{Arc, OnceLock};

use marionette_ui::Action;
use marionette_ui::tokens::{self, colors};
use rune::{ClipboardContent, El, Image, ImageCache, SurfaceFit, Tx, el, icon, row, text};

use crate::ComposerHost;

/// `Maximum 8 images allowed per message`.
pub const MAX_IMAGES: usize = 8;
/// The line for a file that comes before the session of a new chat.
pub const NO_CHAT: &str = "This chat is not ready yet. Add the file again in a moment.";
/// The upload cap of the backend (`/api/upload`).
pub const MAX_BYTES: usize = 10 << 20;

/// `text-ui-10` (the count and Clear) and `text-ui-11` (the error line).
const TRAY_TYPE: rune::tok::TextStyle = tokens::ui(10.0, 400.0).lh(15.0);
const ERROR_TYPE: rune::tok::TextStyle = tokens::ui(11.0, 400.0).lh(16.5);

/// `DROP_FOLDER_FILE_CAP`: the files of a dropped folder that upload.
pub const FOLDER_CAP: usize = 40;
/// `DROP_FOLDER_SKIP_DIRS`.
const SKIP_DIRS: &[&str] = &[
    ".git", "node_modules", ".venv", ".codegraph", "dist", "build", ".pytest_cache", "__pycache__", ".mypy_cache",
    ".ruff_cache", ".idea", ".vscode", "venv", ".next", "coverage", ".hermes", "release", "backend-dist",
];

/// `api.openWorkspace(path)`.
const OPEN_WORKSPACE: &str = "/api/workspace/open";

/// One uploaded file: the path the backend saved it at, its name, its type, its bytes, and the
/// thumbnail of an image.
#[derive(Clone)]
pub struct Pasted {
    pub path: String,
    pub name: String,
    pub mime: String,
    pub bytes: Arc<[u8]>,
    image: Option<Image>,
}

fn cache() -> &'static ImageCache {
    static C: OnceLock<ImageCache> = OnceLock::new();
    C.get_or_init(|| ImageCache::new(Arc::new(|| {})))
}

impl Pasted {
    /// Decodes an image once for the thumbnail. An image that does not decode shows an empty tile.
    pub fn new(path: String, name: String, mime: String, bytes: Arc<[u8]>) -> Self {
        let image = mime.starts_with("image/").then(|| cache().load(bytes.clone())).filter(|i| i.wait().is_ok());
        Self { path, name, mime, bytes, image }
    }
    pub fn is_image(&self) -> bool {
        self.mime.starts_with("image/")
    }
}

/// Clipboard and file forms of an image, best first: (names, MIME type, extension).
const FORMATS: &[(&[&str], &str, &str)] = &[
    (&["image/png", "public.png", "png"], "image/png", "png"),
    (&["image/webp", "org.webmproject.webp", "webp"], "image/webp", "webp"),
    (&["image/jpeg", "image/jpg", "public.jpeg", "jpg", "jpeg", "jfif"], "image/jpeg", "jpg"),
    (&["image/gif", "com.compuserve.gif", "gif"], "image/gif", "gif"),
];

/// The MIME type of an image file, from its extension (the image types `/api/upload` takes).
pub fn file_mime(path: &Path) -> Option<&'static str> {
    let ext = path.extension()?.to_str()?;
    FORMATS.iter().find(|(names, _, _)| names.iter().any(|n| n.eq_ignore_ascii_case(ext))).map(|(_, mime, _)| *mime)
}

/// The best image form that the clipboard offers: (offered name, MIME type, extension).
fn offered(types: &[String]) -> Option<(String, &'static str, &'static str)> {
    FORMATS.iter().find_map(|&(names, mime, ext)| {
        types
            .iter()
            .find(|t| {
                let t = t.split(';').next().unwrap_or_default().trim();
                names.iter().any(|n| t.eq_ignore_ascii_case(n))
            })
            .map(|t| (t.clone(), mime, ext))
    })
}

/// Whether `bytes` start as an image of type `mime` and are not too large.
pub fn valid(mime: &str, bytes: &[u8]) -> bool {
    if bytes.is_empty() || bytes.len() > MAX_BYTES {
        return false;
    }
    match mime {
        "image/png" => bytes.starts_with(b"\x89PNG\r\n\x1a\n"),
        "image/jpeg" => bytes.starts_with(&[0xFF, 0xD8, 0xFF]),
        "image/gif" => bytes.starts_with(b"GIF87a") || bytes.starts_with(b"GIF89a"),
        "image/webp" => bytes.len() >= 12 && &bytes[..4] == b"RIFF" && &bytes[8..12] == b"WEBP",
        _ => false,
    }
}

/// The MIME type of a file that is not an image, from its extension, for the chip in the bubble.
pub fn document_mime(name: &str) -> &'static str {
    match Path::new(name).extension().and_then(|e| e.to_str()).map(str::to_ascii_lowercase).as_deref() {
        Some("pdf") => "application/pdf",
        Some("json") => "application/json",
        Some("md") => "text/markdown",
        Some("txt" | "log" | "csv" | "tsv" | "rst" | "tex") => "text/plain",
        Some("zip") => "application/zip",
        Some("html") => "text/html",
        _ => "application/octet-stream",
    }
}

/// `formatMentionToken`: `@path`, `@folder:path`, quoted when the backend would cut the bare path.
pub fn mention(rel: &str, folder: bool) -> String {
    let body = crate::mention::quote_path(rel);
    if folder { format!("@folder:{body}") } else { format!("@{body}") }
}

/// The path of `path` in the open workspace `repo`, when it is in it (`pathIsInsideRepo`).
pub fn in_workspace(path: &Path, repo: &str) -> Option<String> {
    let repo = repo.replace('\\', "/");
    let repo = repo.trim_end_matches('/');
    if repo.is_empty() {
        return None;
    }
    let p = path.to_string_lossy().replace('\\', "/");
    let rest = p.strip_prefix(repo)?.strip_prefix('/')?;
    (!rest.is_empty()).then(|| rest.to_owned())
}

/// `pathReferenceForLargeDrop`: the disk path of a file too large to upload, quoted when it has
/// a space.
pub fn path_reference(path: &Path) -> String {
    let p = path.to_string_lossy().into_owned();
    if p.chars().any(char::is_whitespace) { format!("\"{p}\"") } else { p }
}

/// What a drop or a paste of one path does.
#[derive(Debug, PartialEq)]
pub enum Plan {
    /// A token for the draft: a mention or a disk path.
    Text(String),
    /// Upload the file: an image or a document.
    Upload { path: PathBuf, image: bool },
    /// Upload the files of a folder outside the workspace.
    Folder(PathBuf),
}

/// `handleComposerDrop` for one path: images upload as images; a workspace path is a mention;
/// a file over the cap is its disk path; a folder outside the workspace uploads its files; any
/// other file uploads as a document.
pub fn plan(path: &Path, repo: &str) -> Plan {
    let rel = in_workspace(path, repo);
    if path.is_dir() {
        return match rel {
            Some(rel) => Plan::Text(mention(&rel, true)),
            None => Plan::Folder(path.to_owned()),
        };
    }
    let size = std::fs::metadata(path).map_or(0, |m| m.len() as usize);
    let image = file_mime(path).is_some();
    if size > MAX_BYTES {
        return Plan::Text(path_reference(path));
    }
    if image {
        return Plan::Upload { path: path.to_owned(), image: true };
    }
    match rel {
        Some(rel) => Plan::Text(mention(&rel, false)),
        None => Plan::Upload { path: path.to_owned(), image: false },
    }
}

/// `collectFilesFromDirectoryEntry`: the files under `dir`, depth first, past the skipped
/// folders, at most [`FOLDER_CAP`].
fn folder_files(dir: &Path) -> (Vec<PathBuf>, bool) {
    fn walk(dir: &Path, out: &mut Vec<PathBuf>, truncated: &mut bool) {
        let Ok(rd) = std::fs::read_dir(dir) else { return };
        let mut entries: Vec<_> = rd.flatten().map(|e| e.path()).collect();
        entries.sort();
        for p in entries {
            if out.len() >= FOLDER_CAP {
                *truncated = true;
                return;
            }
            if p.is_dir() {
                let name = p.file_name().and_then(|n| n.to_str()).unwrap_or("");
                if !SKIP_DIRS.contains(&name) {
                    walk(&p, out, truncated);
                }
            } else if p.is_file() {
                out.push(p);
            }
        }
    }
    let (mut out, mut truncated) = (Vec::new(), false);
    walk(dir, &mut out, &mut truncated);
    (out, truncated)
}

/// The files and folders of one drop or paste that upload, and the chat they are for.
pub struct ReadJob {
    session: Option<String>,
    plans: Vec<Plan>,
}

/// What a [`ReadJob`] read, for [`finish_read`].
pub struct ReadDone {
    session: Option<String>,
    items: Vec<ReadItem>,
}

enum ReadItem {
    /// A file to upload.
    File { name: String, mime: &'static str, bytes: Arc<[u8]>, document: bool },
    /// A line for the upload error.
    Note(String),
    /// A folder with no file to upload.
    EmptyFolder(PathBuf),
}

impl ReadJob {
    /// Walks the folders and reads the files. It blocks on the disk.
    pub fn run(self) -> ReadDone {
        let mut items = Vec::new();
        for plan in self.plans {
            match plan {
                Plan::Text(_) => {}
                Plan::Upload { path, image } => items.push(read_file(&path, image)),
                Plan::Folder(dir) => {
                    let (files, truncated) = folder_files(&dir);
                    if files.is_empty() {
                        items.push(ReadItem::EmptyFolder(dir));
                        continue;
                    }
                    items.extend(files.iter().map(|f| read_file(f, false)));
                    if truncated {
                        items.push(ReadItem::Note(format!("Attached the first {FOLDER_CAP} files from that folder.")));
                    }
                }
            }
        }
        ReadDone { session: self.session, items }
    }
}

/// Reads one file. A file over the upload cap is not read: the line is the one of the backend.
fn read_file(path: &Path, image: bool) -> ReadItem {
    let name = path.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_else(|| "file".into());
    let mime = if image { file_mime(path).unwrap_or("image/png") } else { document_mime(&name) };
    let too_large = |size: u64| ReadItem::Note(format!("upload too large: {size} bytes exceeds cap of {MAX_BYTES}"));
    let unreadable = || ReadItem::Note(format!("{name} could not be read"));
    let size = match std::fs::metadata(path) {
        Ok(m) if m.is_file() => m.len(),
        _ => return unreadable(),
    };
    let cap = MAX_BYTES as u64;
    if size > cap {
        return too_large(size);
    }
    // The file can grow after the size check, so the read stops one byte past the cap.
    let mut bytes = Vec::with_capacity(size as usize);
    match std::fs::File::open(path).and_then(|f| f.take(cap + 1).read_to_end(&mut bytes)) {
        Err(_) => unreadable(),
        Ok(n) if n > MAX_BYTES => too_large(n as u64),
        Ok(_) if image && !valid(mime, &bytes) => ReadItem::Note(format!("{name} is not a valid image")),
        Ok(_) => ReadItem::File { name, mime, bytes: Arc::from(bytes), document: !image },
    }
}

/// Uploads what a [`ReadJob`] read, and opens a folder that had no file as the workspace
/// (`openAgentWorkspace`; the app shows the error of a folder that does not open). A user who went
/// to another chat since the drop gets nothing, and a drop before the chat had its session gets a
/// line.
pub fn finish_read<S: ComposerHost>(s: &mut S, done: ReadDone, tx: &mut Tx) {
    if s.shell().active != done.session {
        if done.session.is_none() {
            s.upload_failed(NO_CHAT.into(), tx);
        }
        return;
    }
    for item in done.items {
        match item {
            ReadItem::File { name, mime, bytes, document } => s.attach(name, mime, bytes, document, tx),
            ReadItem::Note(line) => s.upload_failed(line, tx),
            ReadItem::EmptyFolder(dir) => {
                s.act(Action::Post { path: OPEN_WORKSPACE.into(), body: serde_json::json!({"path": dir.to_string_lossy()}) });
            }
        }
    }
}

/// Attaches the files and folders in `paths` (a drop, or a paste of copied files). Mentions and
/// disk paths go after the draft (`appendMentionsToInput`).
pub fn attach_files<S: ComposerHost>(s: &mut S, paths: &[PathBuf], tx: &mut Tx) -> bool {
    let repo = s.shell().get("/api/workspace").and_then(|v| v["repo"].as_str()).unwrap_or_default().to_owned();
    let (mut tokens, mut reads) = (Vec::new(), Vec::new());
    for path in paths {
        match plan(path, &repo) {
            Plan::Text(t) => tokens.push(t),
            read => reads.push(read),
        }
    }
    if !tokens.is_empty() {
        let e = s.edit_mut();
        let sep = if e.text.is_empty() || e.text.ends_with(' ') { "" } else { " " };
        let end = e.text.len();
        e.set_selection(end, end);
        e.paste(&format!("{sep}{} ", tokens.join(" ")));
        e.mark_edited();
        e.focused = true;
        tx.instant();
    }
    if !reads.is_empty() {
        let job = ReadJob { session: s.shell().active.clone(), plans: reads };
        s.read_files(job, tx);
    }
    !paths.is_empty()
}

/// The paste hook of the field (`handlePaste`): an image on the clipboard, or an image file,
/// becomes an attachment. Other content pastes as text.
pub fn paste<S: ComposerHost + 'static>(s: &mut S, content: &ClipboardContent, tx: &mut Tx) -> bool {
    // Word, Excel and other Office apps put a picture of the text beside it: paste the text.
    if !content.text().trim().is_empty() && (content.html().is_some() || content.rtf().is_some()) {
        return false;
    }
    if !content.files().is_empty() && attach_files(s, content.files(), tx) {
        return true;
    }
    if let Some(img) = content.image() {
        s.attach("pasted-image.png".into(), "image/png", Arc::from(img.png()), false, tx);
        return true;
    }
    let Some((form, mime, ext)) = offered(content.offered_types()) else { return false };
    let fallback = content.text().to_owned();
    tx.read_clipboard_format(form, move |s: &mut S, data, tx| pasted_form(s, data, mime, ext, &fallback, tx));
    true
}

/// The clipboard gave the image form: a good image uploads. Else the text of the clipboard goes
/// into the field, and with no text the tray shows the upload error.
fn pasted_form<S: ComposerHost>(s: &mut S, data: Option<Vec<u8>>, mime: &'static str, ext: &str, fallback: &str, tx: &mut Tx) {
    match data.filter(|b| valid(mime, b)) {
        Some(bytes) => s.attach(format!("pasted-image.{ext}"), mime, Arc::from(bytes), false, tx),
        None if !fallback.is_empty() => {
            let e = s.edit_mut();
            e.paste(fallback);
            e.mark_edited();
            tx.instant();
        }
        None => s.upload_failed("Image upload failed".into(), tx),
    }
}

/// `attachmentSummary`: "2 images, 1 file".
fn summary(items: &[Pasted]) -> String {
    let images = items.iter().filter(|p| p.is_image()).count();
    let files = items.len() - images;
    let mut parts = Vec::new();
    if images > 0 {
        parts.push(format!("{images} {}", if images == 1 { "image" } else { "images" }));
    }
    if files > 0 {
        parts.push(format!("{files} {}", if files == 1 { "file" } else { "files" }));
    }
    parts.join(", ")
}

macro_rules! file_icon {
    ($id:ident, $name:literal, $extra:literal) => {
        static $id: rune::Icon = rune::Icon {
            name: $name,
            view: 24.0,
            body: concat!(
                r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">"#,
                $extra,
                "</g>"
            ),
        };
    };
}
// Lucide icons of `lucide-react` in the shipping webapp (`node_modules/lucide-react`).
file_icon!(FILE, "lucide-file", r#"<path d="M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z"/><path d="M14 2v5a1 1 0 0 0 1 1h5"/>"#);
file_icon!(FILE_TEXT, "mn-tray-file-text", r#"<path d="M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z"/><path d="M14 2v5a1 1 0 0 0 1 1h5"/><path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/>"#);
file_icon!(FILE_CODE, "mn-tray-file-code", r#"<path d="M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z"/><path d="M14 2v5a1 1 0 0 0 1 1h5"/><path d="M10 12.5 8 15l2 2.5"/><path d="m14 12.5 2 2.5-2 2.5"/>"#);
file_icon!(FILE_SHEET, "mn-tray-file-spreadsheet", r#"<path d="M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z"/><path d="M14 2v5a1 1 0 0 0 1 1h5"/><path d="M8 13h2"/><path d="M14 13h2"/><path d="M8 17h2"/><path d="M14 17h2"/>"#);
file_icon!(FILE_ARCHIVE, "mn-tray-file-archive", r#"<path d="M13.659 22H18a2 2 0 0 0 2-2V8a2.4 2.4 0 0 0-.706-1.706l-3.588-3.588A2.4 2.4 0 0 0 14 2H6a2 2 0 0 0-2 2v11.5"/><path d="M14 2v5a1 1 0 0 0 1 1h5"/><path d="M8 12v-1"/><path d="M8 18v-2"/><path d="M8 7V6"/><circle cx="8" cy="20" r="2"/>"#);

/// `documentName`: the last part of the name.
pub fn document_name(name: &str) -> &str {
    let raw = if name.is_empty() { "file" } else { name };
    raw.rsplit(['/', '\\']).next().filter(|n| !n.is_empty()).unwrap_or(raw)
}

/// `documentExt`: the text after the last dot, lower case. A name that starts with its only dot
/// has no extension.
pub fn document_ext(name: &str) -> String {
    match name.rfind('.') {
        Some(dot) if dot > 0 => name[dot + 1..].to_lowercase(),
        _ => String::new(),
    }
}

/// `middleCut(name, ext, 8)`: the stem splits into a head that truncates and a tail of 8 chars
/// that stays, so "Game (Disc 1)" and "Game (Disc 2)" keep the part that differs. A stem of 16
/// chars or fewer has no tail. React counts UTF-16 units; this counts chars.
pub fn middle_cut(name: &str, ext: &str) -> (String, String) {
    const TAIL: usize = 8;
    let stem: Vec<char> = if ext.is_empty() {
        name.chars().collect()
    } else {
        let n = name.chars().count().saturating_sub(ext.chars().count() + 1);
        name.chars().take(n).collect()
    };
    if stem.len() <= TAIL * 2 {
        return (stem.into_iter().collect(), String::new());
    }
    let at = stem.len() - TAIL;
    (stem[..at].iter().collect(), stem[at..].iter().collect())
}

/// `documentIcon(ext)`.
fn document_icon(ext: &str) -> &'static rune::Icon {
    match ext {
        "zip" | "tar" | "gz" | "tgz" | "bz2" | "xz" | "7z" => &FILE_ARCHIVE,
        "csv" | "tsv" | "xls" | "xlsx" => &FILE_SHEET,
        "md" | "txt" | "pdf" | "rtf" | "rst" | "tex" | "log" => &FILE_TEXT,
        "" => &FILE,
        _ => &FILE_CODE,
    }
}
/// `text-ui-11` name and `text-ui-9` extension of a file chip.
const NAME_TYPE: rune::tok::TextStyle = tokens::ui(11.0, 400.0).lh(14.0);
const EXT_TYPE: rune::tok::TextStyle = tokens::ui(9.0, 400.0).lh(12.0).tracking(0.5);
/// `pr-6` of the list and the 24 px fade at its right end.
const LIST_END: f32 = 24.0;

/// The tray above the field (`ComposerAttachmentTray`): one 40 pt tile for each image, then a
/// chip for each other file, in one row that scrolls to the side; the count and Clear for two or
/// more; and the upload error line. A press on an image tile opens its preview.
pub fn tray<S: ComposerHost + 'static>(s: &S) -> Option<El> {
    let images = s.images();
    let error = s.upload_error();
    if images.is_empty() && error.is_none() {
        return None;
    }
    let c = colors();
    let mut out = rune::col().key("composer-attachments").w_full();
    if !images.is_empty() {
        let mut list = row()
            .key("attachment-list")
            .label("Attachments")
            .gap(tokens::rem(0.375))
            .grow(1.0)
            .shrink()
            .min_w(0.0)
            .pr(LIST_END)
            .scroll_x()
            .scroll_edge_fade(LIST_END);
        // React draws the images first, then the documents. `i` stays the index of the host list.
        let order = images.iter().enumerate().filter(|(_, p)| p.is_image()).chain(images.iter().enumerate().filter(|(_, p)| !p.is_image()));
        for (i, img) in order {
            let mut tile = el()
                .key(format!("attachment-{i}"))
                .h(40.0)
                .shrink_by(0.0)
                .radius(tokens::rem(0.5))
                .border(1.0, c.edge)
                .fill(c.panel.alpha(0.5))
                .clip_x()
                .clip_y();
            let remove = el()
                .key("remove")
                .role("button")
                .size(16.0, 16.0)
                .center()
                .fill(rune::Color::BLACK.alpha(0.6))
                .cursor(rune::Cursor::Pointer)
                .child(icon(&crate::queue::X, 11.0).color(c.txt))
                .on_press(move |s: &mut S, tx: &mut Tx| {
                    s.remove_image(i);
                    tx.instant();
                });
            if img.is_image() {
                let path = img.path.clone();
                let mut button = el()
                    .key("preview")
                    .role("button")
                    .label(format!("Preview {}", img.name))
                    .size(40.0, 40.0)
                    .cursor(rune::Cursor::Pointer)
                    .focusable(true)
                    .focus_ring(1.0, 0.0, c.accent)
                    .on_press(move |s: &mut S, tx: &mut Tx| s.preview_image(&path, tx));
                if let Some(image) = &img.image {
                    button = button.pixels_fit(image.pixels(), SurfaceFit::Fill);
                }
                tile = tile.w(40.0).child(button).child(remove.label(format!("Remove {}", img.name)).help("Remove image").absolute(24.0, 0.0));
            } else {
                // A file chip: the type icon, the name with a middle cut, and the extension
                // (`max-w-[200px] pl-1 pr-5`).
                let name = document_name(&img.name).to_owned();
                let ext = document_ext(&name);
                let (head, tail) = middle_cut(&name, &ext);
                let mut words = row().key("name").min_w(0.0).child(text(head).font(NAME_TYPE).color(c.txt).nowrap().truncate().shrink().min_w(0.0));
                if !tail.is_empty() {
                    words = words.child(text(tail).font(NAME_TYPE).color(c.txt).nowrap().shrink_by(0.0));
                }
                let ext_label = if ext.is_empty() { "FILE".to_owned() } else { ext.to_uppercase() };
                tile = tile.help(name.clone()).child(
                    row()
                        .key("chip")
                        .h(40.0)
                        .max_w(200.0)
                        .pl(4.0)
                        .pr(20.0)
                        .gap(8.0)
                        .center_y()
                        .child(el().key("icon").size(32.0, 32.0).shrink_by(0.0).radius(6.0).fill(c.panel2).center().child(icon(document_icon(&ext), 15.0).color(c.muted)))
                        .child(rune::col().key("words").shrink().min_w(0.0).child(words).child(text(ext_label).font(EXT_TYPE).color(c.muted))),
                ).child(remove.label(format!("Remove document {name}")).help("Remove file").pin(None, Some(0.0), Some(0.0), None));
            }
            list = list.child(tile);
        }
        let mut r = row().key("attachment-row").w_full().px(tokens::rem(0.75)).pt(tokens::rem(0.625)).gap(tokens::rem(0.5)).center_y().child(list);
        if images.len() > 1 {
            r = r.child(
                row()
                    .key("attachment-summary")
                    .shrink_by(0.0)
                    .gap(tokens::rem(0.5))
                    .center_y()
                    .child(text(summary(images)).font(TRAY_TYPE).color(c.muted))
                    .child(
                        el().key("clear").role("button").label("Clear").px(tokens::rem(0.25)).cursor(rune::Cursor::Pointer)
                            .child(text("Clear").font(TRAY_TYPE).color(c.muted))
                            .on_press(|s: &mut S, tx: &mut Tx| {
                                s.clear_images();
                                tx.instant();
                            }),
                    ),
            );
        }
        out = out.child(r);
    }
    if let Some(e) = error {
        out = out.child(row().key("upload-error").px(tokens::rem(0.75)).pt(tokens::rem(0.25)).child(text(e).font(ERROR_TYPE).color(c.risk)));
    }
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn image_files_by_extension() {
        assert_eq!(file_mime(Path::new("/a/Shot.PNG")), Some("image/png"));
        assert_eq!(file_mime(Path::new("b.jpeg")), Some("image/jpeg"));
        assert_eq!(file_mime(Path::new("c.txt")), None);
    }

    #[test]
    fn best_clipboard_form_first() {
        let types = vec!["public.jpeg".to_owned(), "public.png".to_owned()];
        assert_eq!(offered(&types).map(|o| o.1), Some("image/png"));
        assert_eq!(offered(&["public.utf8-plain-text".to_owned()]), None);
    }

    #[test]
    fn mentions_quote_a_path_with_a_space() {
        assert_eq!(mention("src/a.rs", false), "@src/a.rs");
        assert_eq!(mention("my dir", true), "@folder:\"my dir\"");
        assert_eq!(mention("app/(tabs)/index.tsx", false), "@\"app/(tabs)/index.tsx\"");
        assert_eq!(in_workspace(Path::new("/w/repo/src/a.rs"), "/w/repo/"), Some("src/a.rs".into()));
        assert_eq!(in_workspace(Path::new("/w/repo2/a.rs"), "/w/repo"), None);
        assert_eq!(in_workspace(Path::new("/w/repo"), "/w/repo"), None);
    }

    #[test]
    fn a_drop_plans_each_path() {
        let dir = std::env::temp_dir().join(format!("mn-attach-{}", std::process::id()));
        let repo = dir.join("repo");
        std::fs::create_dir_all(repo.join("src")).unwrap();
        std::fs::create_dir_all(dir.join("out/node_modules")).unwrap();
        std::fs::write(repo.join("src/a.rs"), "x").unwrap();
        std::fs::write(dir.join("note.pdf"), "x").unwrap();
        std::fs::write(dir.join("shot.png"), "x").unwrap();
        std::fs::write(dir.join("out/one.txt"), "x").unwrap();
        std::fs::write(dir.join("out/node_modules/skip.js"), "x").unwrap();
        std::fs::write(dir.join("big.bin"), vec![0u8; MAX_BYTES + 1]).unwrap();
        let r = repo.to_string_lossy().into_owned();
        assert_eq!(plan(&repo.join("src/a.rs"), &r), Plan::Text("@src/a.rs".into()));
        assert_eq!(plan(&repo.join("src"), &r), Plan::Text("@folder:src".into()));
        assert_eq!(plan(&dir.join("note.pdf"), &r), Plan::Upload { path: dir.join("note.pdf"), image: false });
        assert_eq!(plan(&dir.join("shot.png"), &r), Plan::Upload { path: dir.join("shot.png"), image: true });
        assert_eq!(plan(&dir.join("big.bin"), &r), Plan::Text(dir.join("big.bin").to_string_lossy().into_owned()));
        assert_eq!(plan(&dir.join("out"), &r), Plan::Folder(dir.join("out")));
        assert_eq!(folder_files(&dir.join("out")), (vec![dir.join("out/one.txt")], false));
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// A host that records the uploads, the upload errors and the posts. With `hold`, it keeps the
    /// read job as a host with a worker thread does.
    #[derive(Default)]
    struct Rec {
        shell: marionette_ui::Shell,
        edit: rune::TextEdit,
        spare: rune::TextEdit,
        attached: Vec<(String, usize, bool)>,
        errors: Vec<String>,
        posts: Vec<(String, serde_json::Value)>,
        hold: bool,
        held: Vec<ReadJob>,
    }

    impl marionette_ui::ShellHost for Rec {
        fn shell(&self) -> &marionette_ui::Shell {
            &self.shell
        }
        fn act(&mut self, action: Action) {
            if let Action::Post { path, body } = action {
                self.posts.push((path, body));
            }
        }
        fn field(&self, _: &str) -> Option<&rune::TextEdit> {
            None
        }
        fn field_mut(&mut self, _: &str) -> &mut rune::TextEdit {
            &mut self.spare
        }
    }

    impl ComposerHost for Rec {
        fn edit(&self) -> &rune::TextEdit {
            &self.edit
        }
        fn edit_mut(&mut self) -> &mut rune::TextEdit {
            &mut self.edit
        }
        fn busy(&self) -> bool {
            false
        }
        fn send(&mut self, _: &mut Tx) {}
        fn stop(&mut self, _: &mut Tx) {}
        fn attach(&mut self, name: String, _: &'static str, bytes: Arc<[u8]>, document: bool, _: &mut Tx) {
            self.attached.push((name, bytes.len(), document));
        }
        fn upload_failed(&mut self, error: String, _: &mut Tx) {
            self.errors.push(error);
        }
        fn read_files(&mut self, job: ReadJob, tx: &mut Tx) {
            if self.hold {
                self.held.push(job);
            } else {
                let done = job.run();
                finish_read(self, done, tx);
            }
        }
    }

    fn folder(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("mn-attach-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn a_paste_with_no_good_image_and_no_text_shows_the_error() {
        let mut s = Rec::default();
        let mut tx = Tx::default();
        pasted_form(&mut s, None, "image/png", "png", "", &mut tx);
        pasted_form(&mut s, Some(b"no image".to_vec()), "image/png", "png", "", &mut tx);
        assert_eq!(s.errors, ["Image upload failed", "Image upload failed"]);
        pasted_form(&mut s, None, "image/png", "png", "words", &mut tx);
        assert_eq!((s.edit.text.as_str(), s.errors.len()), ("words", 2));
        pasted_form(&mut s, Some(b"\x89PNG\r\n\x1a\nrest".to_vec()), "image/png", "png", "", &mut tx);
        assert_eq!(s.attached, [("pasted-image.png".to_owned(), 12, false)]);
    }

    #[test]
    fn a_folder_with_no_file_opens_as_the_workspace() {
        let dir = folder("empty");
        std::fs::create_dir_all(dir.join("node_modules")).unwrap();
        std::fs::write(dir.join("node_modules/a.js"), "x").unwrap();
        let mut s = Rec::default();
        assert!(attach_files(&mut s, &[dir.clone()], &mut Tx::default()));
        assert_eq!(s.posts, [(OPEN_WORKSPACE.to_owned(), serde_json::json!({"path": dir.to_string_lossy()}))]);
        assert!(s.attached.is_empty() && s.errors.is_empty());
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn a_large_file_of_a_folder_is_not_uploaded() {
        let dir = folder("large");
        std::fs::File::create(dir.join("big.bin")).unwrap().set_len(MAX_BYTES as u64 + 1).unwrap();
        std::fs::write(dir.join("note.txt"), "abc").unwrap();
        let mut s = Rec::default();
        attach_files(&mut s, &[dir.clone()], &mut Tx::default());
        assert_eq!(s.attached, [("note.txt".to_owned(), 3, true)]);
        assert_eq!(s.errors, [format!("upload too large: {} bytes exceeds cap of {MAX_BYTES}", MAX_BYTES + 1)]);
        std::fs::remove_dir_all(&dir).ok();
    }

    /// The host gets the reads as a job that can go to another thread, and the files of a chat that
    /// the user left do not upload to the next one.
    #[test]
    fn the_reads_are_a_job_for_a_worker_thread() {
        let dir = folder("job");
        let file = dir.join("note.txt");
        std::fs::write(&file, "abc").unwrap();
        let mut s = Rec { hold: true, ..Rec::default() };
        s.shell.active = Some("a".into());
        attach_files(&mut s, &[file.clone()], &mut Tx::default());
        attach_files(&mut s, &[file], &mut Tx::default());
        assert!(s.attached.is_empty());
        let mut done: Vec<ReadDone> = s.held.drain(..).map(|job| std::thread::spawn(move || job.run()).join().unwrap()).collect();
        finish_read(&mut s, done.remove(0), &mut Tx::default());
        assert_eq!(s.attached.len(), 1);
        s.shell.active = Some("b".into());
        finish_read(&mut s, done.remove(0), &mut Tx::default());
        assert_eq!(s.attached.len(), 1);
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn file_names_cut_in_the_middle() {
        assert_eq!(document_ext("Notes.MD"), "md");
        assert_eq!(document_ext(".bashrc"), "");
        assert_eq!(document_ext("plain"), "");
        assert_eq!(document_name("/Users/dev/work/a.txt"), "a.txt");
        assert_eq!(document_name(""), "file");
        assert_eq!(middle_cut("short.txt", "txt"), ("short".into(), String::new()));
        let (head, tail) = middle_cut("A long game title (Disc 2).iso", "iso");
        assert_eq!(tail.chars().count(), 8);
        assert_eq!(format!("{head}{tail}"), "A long game title (Disc 2)");
        // Exactly 16 chars in the stem: no tail.
        assert_eq!(middle_cut("abcdefghijklmnop", ""), ("abcdefghijklmnop".into(), String::new()));
        assert_eq!(middle_cut("\u{e9}\u{e9}\u{e9}\u{e9}\u{e9}\u{e9}\u{e9}\u{e9}\u{e9}\u{e9}\u{e9}\u{e9}\u{e9}\u{e9}\u{e9}\u{e9}\u{e9}.md", "md").1.chars().count(), 8);
        assert!(std::ptr::eq(document_icon("zip"), &FILE_ARCHIVE));
        assert!(std::ptr::eq(document_icon("xlsx"), &FILE_SHEET));
        assert!(std::ptr::eq(document_icon("pdf"), &FILE_TEXT));
        assert!(std::ptr::eq(document_icon("rs"), &FILE_CODE));
        assert!(std::ptr::eq(document_icon(""), &FILE));
    }

    #[test]
    fn bytes_must_match_the_type() {
        assert!(valid("image/png", b"\x89PNG\r\n\x1a\nrest"));
        assert!(!valid("image/png", b"GIF89a"));
        assert!(!valid("image/jpeg", &[]));
    }
}
