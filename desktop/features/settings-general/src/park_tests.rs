//! The focus park of a switch that saves, in the Settings modal (see [`crate::parking`]).

use marionette_ui::{Action, Shell, ShellHost};
use rune::{Cx, El, Env, Key, KeyEvent, Mods, Runtime, TextEdit, col, el};

#[derive(Default)]
struct App {
    shell: Shell,
    saving: bool,
    on: bool,
    closed: bool,
    focused: Option<String>,
}

impl ShellHost for App {
    fn shell(&self) -> &Shell {
        &self.shell
    }
    fn act(&mut self, _: Action) {}
    fn field(&self, _: &str) -> Option<&TextEdit> {
        None
    }
    fn field_mut(&mut self, _: &str) -> &mut TextEdit {
        unreachable!("no fields")
    }
}

fn view(s: &App, _cx: &mut Cx<App>) -> El {
    let close = el().key("close").role("button").label("Close").size(30.0, 30.0).focusable(true).on_press(|s: &mut App| s.closed = true);
    let switch = crate::switch::<App>("sw", s.on, "Switch", s.saving, true, |s: &mut App, next| {
        s.on = next;
        s.saving = true;
    });
    let body = col().w_full().child(switch).child(el().w_full().h(2000.0));
    let content = marionette_ui::scroll::focusable_scroller::<App>("content", body);
    col().key("modal").size(300.0, 200.0).modal_trap().child(close).child(col().w_full().h(170.0).child(content))
}

fn space(rt: &mut Runtime<App>, t: &mut f64) {
    rt.key(KeyEvent { key: Key::Text(" ".into()), mods: Mods::default() });
    for _ in 0..30 {
        *t += 1.0 / 60.0;
        rt.frame(*t);
    }
    rt.update(|s, tx| s.focused = tx.focused().map(str::to_owned));
}

fn offset(rt: &Runtime<App>) -> f64 {
    rt.scroll_offset_f64("content").map_or(0.0, |o| o.1)
}

#[test]
fn space_toggles_then_pages_from_the_park() {
    let mut rt = Runtime::new(App::default(), view, (300.0, 200.0), Env::new(true, 1.0));
    let mut t = 0.0;
    rt.frame(t);
    rt.update(|_, tx| tx.focus("sw", true));
    rt.frame(t);
    space(&mut rt, &mut t);
    assert!(rt.state.on, "the first Space toggles the switch");
    assert_eq!(rt.state.focused.as_deref(), Some("sw-park"), "the focus parks, with no ring");
    assert_eq!(offset(&rt), 0.0, "the Space on the switch does not page");
    space(&mut rt, &mut t);
    assert!(!rt.state.closed);
    assert!(rt.state.on, "the second Space does not toggle the disabled switch");
    let down = offset(&rt);
    assert!(down > 50.0, "the second Space pages down, as Chromium does (offset {down})");
    rt.key(KeyEvent { key: Key::Text(" ".into()), mods: Mods { shift: true, ..Mods::default() } });
    for _ in 0..30 {
        t += 1.0 / 60.0;
        rt.frame(t);
    }
    assert!(offset(&rt) < down, "Shift+Space pages back");
}

#[test]
fn a_drag_of_the_thumb_scrolls_the_box() {
    let mut rt = Runtime::new(App::default(), view, (300.0, 200.0), Env::new(true, 1.0));
    rt.frame(0.0);
    rt.frame(0.1);
    // The box starts at y 30 and is 170 high, so its track is 152.
    rt.pointer_down(297.0, 35.0);
    rt.pointer_move(297.0, 111.0);
    rt.frame(0.2);
    let half = offset(&rt);
    assert!((900.0..960.0).contains(&half), "half of the track is half of the page (offset {half})");
    rt.pointer_move(297.0, 400.0);
    rt.pointer_up(297.0, 400.0);
    rt.frame(0.3);
    assert!(offset(&rt) > 1800.0, "a drag past the track ends at the end (offset {})", offset(&rt));
}
