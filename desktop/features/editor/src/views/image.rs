//! The image view: `h-full overflow-auto flex items-center justify-center p-6 bg-bg` around
//! `<img src={rawUrl} class="max-w-full max-h-full object-contain">`. The bytes come from
//! `GET /api/file/raw` (`Action::RefreshBytes`).

use std::sync::{Arc, OnceLock};

use marionette_ui::tokens::{colors, rem};
use rune::{El, Image, ImageCache, SurfaceFit, col, el};

/// One image file: the raw path it reads, and the decoded image once the bytes came.
#[derive(Clone, Debug)]
pub struct Img {
    pub req: String,
    image: Option<Image>,
    failed: bool,
}

/// The decoder. The view decodes each image once, when its bytes land.
fn cache() -> &'static ImageCache {
    static C: OnceLock<ImageCache> = OnceLock::new();
    C.get_or_init(|| ImageCache::new(Arc::new(|| {})))
}

impl Img {
    pub fn new(req: &str) -> Self {
        Self { req: req.to_owned(), image: None, failed: false }
    }
    /// The bytes did not come yet.
    pub fn waiting(&self) -> bool {
        self.image.is_none() && !self.failed
    }
    /// Decodes the bytes. A file that does not decode shows nothing, as a broken `<img>` with
    /// no room for its icon.
    pub fn decode(&mut self, data: &[u8]) {
        let image = cache().load(Arc::<[u8]>::from(data));
        match image.wait() {
            Ok(_) => self.image = Some(image),
            Err(_) => self.failed = true,
        }
    }
    pub fn fail(&mut self) {
        self.failed = true;
    }
}

/// The view of `img` (none while the read of the file is in flight).
pub fn view(img: Option<&Img>) -> El {
    let c = colors();
    let mut out = col().key("editor-image").w_full().h_full().center().padding(rem(1.5)).fill(c.bg).clip_x().clip_y();
    if let Some(image) = img.and_then(|i| i.image.as_ref())
        && let Some([w, h]) = image.intrinsic_size()
    {
        // `max-w-full max-h-full`: the box is the image's own size, or less where the pane is
        // smaller. `object-contain` then fits the image in the box at its own aspect.
        out = out.child(el().key("img").w_full().h_full().max_w(w).max_h(h).pixels_fit(image.pixels(), SurfaceFit::Fit));
    }
    out
}
