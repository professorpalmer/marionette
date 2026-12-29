//! A panic in one panel stays in that panel (`ErrorBoundary.tsx`, the inline form): the rest of the
//! window goes on, and the panel shows the error with "Try again".

use std::cell::RefCell;
use std::collections::HashMap;
use std::panic::{AssertUnwindSafe, catch_unwind};

use marionette_ui::tokens::{colors, mono, rem, ui};
use rune::{El, col, row, text};

thread_local! {
    /// The panels that failed, with the error. A failed panel draws again only after "Try again".
    static BROKEN: RefCell<HashMap<String, String>> = RefCell::new(HashMap::new());
}

/// Draws panel `name` with `draw`, or its error.
pub fn panel<S: 'static>(name: &str, draw: impl FnOnce() -> El) -> El {
    run(name, draw).unwrap_or_else(|error| card::<S>(name, &error))
}

/// The result of `work` of part `name`, or the error that it failed with, now or before. A part
/// that failed does no work again before "Try again" or the next start.
pub fn run<T>(name: &str, work: impl FnOnce() -> T) -> Result<T, String> {
    if let Some(error) = BROKEN.with(|b| b.borrow().get(name).cloned()) {
        return Err(error);
    }
    catch_unwind(AssertUnwindSafe(work)).map_err(|why| {
        let error = why.downcast_ref::<String>().cloned().or_else(|| why.downcast_ref::<&str>().map(|s| (*s).to_owned())).unwrap_or_else(|| "unknown error".into());
        crate::log_panic(&format!("panel {name}: {error}"));
        BROKEN.with(|b| b.borrow_mut().insert(name.to_owned(), error.clone()));
        error
    })
}

/// Each part that failed draws again ("Reload window").
pub fn try_all_again() {
    BROKEN.with(|b| b.borrow_mut().clear());
}

fn card<S: 'static>(name: &str, error: &str) -> El {
    let c = colors();
    let id = name.to_owned();
    let label = name.split(['-', '_']).map(|w| w.chars().take(1).flat_map(char::to_uppercase).chain(w.chars().skip(1)).collect::<String>()).collect::<Vec<_>>().join(" ");
    col()
        .key(format!("panel-error-{name}"))
        .role("alert")
        .grow(1.0)
        .w_full()
        .h_full()
        .min_h(120.0)
        .center()
        .gap(rem(0.5))
        .px(rem(1.0))
        .py(rem(1.0))
        .fill(c.panel)
        .child(text(format!("{label} hit an error")).key("panel-error-title").font(ui(12.0, 500.0)).color(c.txt))
        .child(text(error.to_owned()).key("panel-error-text").font(mono(10.5, 400.0)).color(c.faint).wrap_anywhere())
        .child(
            row()
                .key("panel-error-again")
                .role("button")
                .label("Try again")
                .focusable(true)
                .cursor(rune::Cursor::Pointer)
                .h(24.0)
                .px(rem(0.625))
                .center()
                .radius(6.0)
                .fill(c.accent)
                .on_press(move |_: &mut S| {
                    BROKEN.with(|b| b.borrow_mut().remove(&id));
                })
                .child(text("Try again").font(ui(10.5, 600.0)).color(rune::Color::BLACK.alpha(0.9)).single_line()),
        )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicBool, Ordering};

    static FAILS: AtomicBool = AtomicBool::new(true);

    /// An overlay that fails goes away: its later work does not run, and the window goes on.
    #[test]
    fn a_broken_overlay_stays_away() {
        let slot = crate::Slot { name: "test-slot", wants: &[], sync: |_, _| true, view: |_| panic!("bad row 7") };
        let host = crate::host::Host::new();
        assert!(slot.draw(&host).is_none());
        assert_eq!(run("test-slot", || 1), Err("bad row 7".into()));
        assert_eq!(run("test-slot-2", || 1), Ok(1));
    }

    /// The panel that fails shows its error and the rest stays. "Try again" draws it once more.
    #[test]
    fn one_broken_panel_leaves_the_window() {
        let view = |_: &(), _: &mut rune::Cx<()>| {
            col().w_full().h_full().child(el_ok()).child(panel::<()>("jobs", || {
                assert!(!FAILS.load(Ordering::SeqCst), "bad row 7");
                text("jobs are here").key("jobs-ok").into()
            }))
        };
        let mut rt = rune::Runtime::new((), view, (400.0, 400.0), rune::Env::new(true, 1.0));
        rt.frame(0.1);
        let keys = |rt: &mut rune::Runtime<()>| rt.elements().into_iter().filter_map(|e| e.key).collect::<Vec<_>>();
        let shown = keys(&mut rt);
        assert!(shown.iter().any(|k| k == "rest") && shown.iter().any(|k| k == "panel-error-jobs"), "{shown:?}");
        FAILS.store(false, Ordering::SeqCst);
        rt.click("panel-error-again");
        rt.frame(0.2);
        rt.frame(0.4);
        let shown = keys(&mut rt);
        assert!(shown.iter().any(|k| k == "jobs-ok") && !shown.iter().any(|k| k == "panel-error-jobs"), "{shown:?}");
    }

    fn el_ok() -> El {
        rune::el().key("rest").size(10.0, 10.0)
    }
}
