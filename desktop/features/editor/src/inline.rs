//! Hooks of the `inline` feature: the inline edit (Cmd+K, `POST /api/inline-edit`) and the
//! in-file review of pending hunks (`useInFileReview.ts`, `inFileReviewExtension.ts`,
//! `GET /api/reviews` and the apply routes).
//!
//! While the feature is off, each hook does nothing.
//!
//! Two differences from React, on purpose:
//! - React's `CommandPalette` takes Cmd+K on `window` in the capture phase and stops it, so in
//!   the React app the CodeMirror `Mod-k` binding never runs and the inline edit cannot open.
//!   This client has no palette, so Cmd+K opens the inline edit, as `FileEditorPane.tsx` means.
//! - The rune-kit `CodeEditor` cannot keep space between two lines for a block widget (a hunk
//!   marker). While the code view of a file has pending hunks, [`overlay`] draws a code view of
//!   its own over the core one: the text in one editor for each run of lines between two
//!   markers ([`review`]).

use rune::{El, KeyEvent, Tx};
use rune_kit::CodeEditor;

use crate::EditorHost;

#[cfg(feature = "inline")]
mod prompt;
#[cfg(feature = "inline")]
mod review;

/// The state of the inline edit and the review, kept in [`crate::Editor::inline`].
#[derive(Clone, Debug, Default)]
pub struct State {
    #[cfg(feature = "inline")]
    prompt: Option<prompt::Prompt>,
    /// The count of the inline edit requests.
    #[cfg(feature = "inline")]
    asked: u64,
    #[cfg(feature = "inline")]
    review: review::Review,
}

/// A key on the focused code editor of `path`, before the core keys (Cmd+S). React: `Mod-k`
/// opens the inline edit popover on the selection, or on the caret line when the selection is
/// empty, unless the file is read-only. True when the key is taken.
pub fn on_key<S: EditorHost>(s: &mut S, path: &str, ev: &KeyEvent, tx: &mut Tx) -> bool {
    #[cfg(feature = "inline")]
    {
        if prompt::is_mod_k(ev) {
            let (from, to) = s.field(&crate::text_key(path)).map(|f| f.range()).unwrap_or((0, 0));
            prompt::open(s, path, from, to);
            tx.instant();
            return true;
        }
    }
    #[cfg(not(feature = "inline"))]
    let _ = (s, path, ev, tx);
    false
}

/// Changes the code editor of `path` before it builds. The pending hunks draw in the segmented
/// view of [`overlay`], so the core editor stays as it is.
pub fn decorate<S: EditorHost>(_s: &S, _path: &str, editor: CodeEditor) -> CodeEditor {
    editor
}

/// Banners under the notice and the conflict banner, above the body: the review apply error
/// (`infile-review-apply-error`, with Dismiss) and the pending hunk count
/// (`infile-review-banner`, only in the code view).
pub fn banners<S: EditorHost>(s: &S, path: &str) -> Vec<El> {
    #[cfg(feature = "inline")]
    return review::banners(s, path);
    #[cfg(not(feature = "inline"))]
    {
        let _ = (s, path);
        Vec::new()
    }
}

/// An overlay in the editor area: the segmented code view of a file with pending hunks, and
/// the inline edit popover (`w-96 bg-panel2 border border-edge rounded-md shadow-lg p-3`, 8 px
/// below the top and 16 px in from the right, with Esc, the instruction field, Thinking... and
/// the error).
pub fn overlay<S: EditorHost>(s: &S, path: &str) -> Option<El> {
    #[cfg(feature = "inline")]
    {
        let pop = prompt::view(s, path);
        return match review::view(s, path) {
            Some(v) => Some(match pop {
                Some(p) => v.child(p),
                None => v,
            }),
            None => pop,
        };
    }
    #[cfg(not(feature = "inline"))]
    {
        let _ = (s, path);
        None
    }
}

/// A jump to line `line` (1-based) of `path`: the segmented view covers the core one, so it
/// scrolls too.
pub fn scroll_to_line<S: EditorHost>(s: &S, tx: &mut Tx, path: &str, line: usize) {
    #[cfg(feature = "inline")]
    review::scroll_to_line(s, tx, path, line);
    #[cfg(not(feature = "inline"))]
    let _ = (s, tx, path, line);
}

/// The active tab changed. The inline edit popover closes, and a reply in flight is dropped.
/// React keeps the popover open over the next file, because the pane is not keyed by path (a
/// React bug, not copied).
pub fn switched<S: EditorHost>(s: &mut S) {
    #[cfg(feature = "inline")]
    prompt::dismiss(s);
    #[cfg(not(feature = "inline"))]
    let _ = s;
}

/// The tab of `path` closed: drop its popover, its segment focus and its apply state.
pub fn forget<S: EditorHost>(s: &mut S, path: &str) {
    #[cfg(feature = "inline")]
    {
        if s.editor().inline.prompt.as_ref().is_some_and(|p| p.path == path) {
            prompt::dismiss(s);
        }
        review::forget(s, path);
    }
    #[cfg(not(feature = "inline"))]
    let _ = (s, path);
}

/// Runs in each poll after the core sync (the reviews of the open file, the inline edit reply).
pub fn sync<S: EditorHost>(s: &mut S, now: f64, tx: &mut Tx) {
    #[cfg(feature = "inline")]
    {
        prompt::sync(s);
        review::sync(s, now, tx);
    }
    #[cfg(not(feature = "inline"))]
    let _ = (s, now, tx);
}

/// A host of the editor without a window, for the tests of the parts.
#[cfg(all(test, feature = "inline", not(feature = "web")))]
mod testing {
    use std::collections::HashMap;

    use marionette_ui::{Action, Shell, ShellHost};
    use rune::TextEdit;
    use serde_json::Value;

    use crate::{Doc, Editor, EditorHost, text_key};

    #[derive(Default)]
    pub struct Host {
        pub shell: Shell,
        pub editor: Editor,
        pub sent: Vec<(String, Value)>,
        fields: HashMap<String, TextEdit>,
    }

    impl Host {
        /// One open and active file with this text.
        pub fn with_file(path: &str, text: &str) -> Self {
            let mut h = Self::default();
            h.editor.docs.insert(path.into(), Doc { loaded: true, ..Doc::new(path) });
            h.editor.active = Some(path.into());
            *h.field_mut(&text_key(path)) = TextEdit::new(text);
            h
        }
    }

    impl ShellHost for Host {
        fn shell(&self) -> &Shell {
            &self.shell
        }
        fn act(&mut self, action: Action) {
            match action {
                Action::Post { path, body } => self.sent.push((path, body)),
                Action::Refresh(path) => self.sent.push((path, Value::Null)),
                Action::ForgetPost(p) => {
                    self.shell.posts.remove(&p);
                }
                _ => {}
            }
        }
        fn field(&self, key: &str) -> Option<&TextEdit> {
            self.fields.get(key)
        }
        fn field_mut(&mut self, key: &str) -> &mut TextEdit {
            self.fields.entry(key.to_owned()).or_default()
        }
    }

    impl EditorHost for Host {
        fn editor(&self) -> &Editor {
            &self.editor
        }
        fn editor_mut(&mut self) -> &mut Editor {
            &mut self.editor
        }
        fn shell_mut(&mut self) -> &mut Shell {
            &mut self.shell
        }
        fn can_dialog(&self) -> bool {
            false
        }
    }
}
