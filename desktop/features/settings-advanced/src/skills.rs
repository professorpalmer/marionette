//! Skills and rules, open under their row (React `components/SkillsPane.tsx`, `embedded`).

use crate::kit::{self, ARCHIVE, CHECK, Field, PLUS, SPARKLES, X, clear, field, field_text, local, post, set, set_field, settle, slot};
use marionette_ui::settings::{caps, font};
use marionette_ui::tokens::{body_size, colors, hex, rem};
use marionette_ui::ShellHost;
use rune::{Color, El, Icon, Tx, col, el, icon, row, text};
use serde_json::{Value, json};

const SKILLS: &str = "/api/skills";
const RULES: &str = "/api/rules";

/// The `GET` paths of the open pane.
pub const WANTS: &[&str] = &[SKILLS, RULES];

const MSG: &str = "advanced.skills_msg";
const FORM_ERROR: &str = "advanced.skills_form_error";
const EXPANDED: &str = "advanced.skills_expanded";
/// The base of the pending key of each post path (`kit::slot`).
const POST: &str = "advanced.skills_post";
/// React `busy`: the slug of the newest action (`"distill"`, `"add-rule"`, `"add-skill"`, or an
/// item slug). The end of any action clears it (React `finally { setBusy("") }`).
const BUSY: &str = "advanced.skills_busy";
/// The post paths of the pane.
const PATHS: [&str; 7] = ["/api/skills/distill", "/api/skills/approve", "/api/skills/reject", "/api/rules/approve", "/api/rules/reject", "/api/rules/add", "/api/skills/add"];
const RULE_TEXT: &str = "advanced.rule_text";
const RULE_SCOPE: &str = "advanced.rule_scope";
const SKILL_NAME: &str = "advanced.skill_name";
const SKILL_DESC: &str = "advanced.skill_desc";
const SKILL_BODY: &str = "advanced.skill_body";

pub fn reset<S: ShellHost>(s: &mut S) {
    for k in [MSG, FORM_ERROR, EXPANDED, BUSY] {
        clear(s, k);
    }
    for path in PATHS {
        kit::clear_posts(s, &slot(POST, path));
    }
    for k in [RULE_TEXT, SKILL_NAME, SKILL_DESC, SKILL_BODY] {
        set_field(s, k, "");
    }
    set_field(s, RULE_SCOPE, "global");
}

fn list<S: ShellHost>(s: &S, path: &str) -> Vec<Value> {
    s.shell().get(path).and_then(Value::as_array).cloned().unwrap_or_default()
}

fn busy<S: ShellHost>(s: &S, slug: &str) -> bool {
    local(s, BUSY).is_some_and(|b| b == slug)
}

/// Starts the post of one action. A second post to a path waits for the first (`kit::post`).
fn start<S: ShellHost>(s: &mut S, path: &str, body: Value, slug: &str, extra: Value) {
    set(s, BUSY, json!(slug));
    post(s, &slot(POST, path), path, body, extra);
}

/// The end of an action: React `finally { setBusy("") }`.
fn done<S: ShellHost>(s: &mut S) {
    set(s, BUSY, Value::Null);
}

pub fn settles<S: ShellHost>(s: &S) -> Vec<El> {
    let mut out = Vec::new();
    out.extend(settle(s, &slot(POST, "/api/skills/distill"), "/api/skills/distill", |s: &mut S, _p, r| {
        done(s);
        match r {
        Ok(r) => {
            let sk = if r["skill"]["status"] == "proposed" {
                format!("skill: {}", r["skill"]["name"].as_str().unwrap_or(""))
            } else {
                format!("skill: {}", r["skill"]["status"].as_str().unwrap_or("none"))
            };
            let ru = if r["rules"]["status"] == "proposed" {
                format!("rules: {}", r["rules"]["proposed"].as_array().map_or(0, Vec::len))
            } else {
                format!("rules: {}", r["rules"]["status"].as_str().unwrap_or("none"))
            };
            set(s, MSG, json!(format!("Distilled -- {sk}, {ru}")));
        }
        Err(_) => set(s, MSG, json!("Distill did not finish. Try again.")),
        }
    }));
    for path in ["/api/skills/approve", "/api/skills/reject", "/api/rules/approve", "/api/rules/reject"] {
        out.extend(settle(s, &slot(POST, path), path, |s: &mut S, p, r| {
            done(s);
            let verb = p["verb"].as_str().unwrap_or("").to_owned();
            match r {
                Ok(v) if v["pending_admit"] == true => {
                    set(s, MSG, json!(format!("Approval {} of {} saved. Approve again from a different chat.", v["support"], v["needed"])));
                }
                Ok(v) if v["ok"].as_bool() == Some(true) => {}
                Ok(_) => set(s, MSG, json!(format!("{verb} failed -- item not found (try Distill again)"))),
                Err(_) => set(s, MSG, json!(format!("{verb} failed"))),
            }
        }));
    }
    out.extend(settle(s, &slot(POST, "/api/rules/add"), "/api/rules/add", |s: &mut S, _p, r| {
        done(s);
        match r {
        Ok(_) => {
            set_field(s, RULE_TEXT, "");
            set(s, MSG, json!("Rule added"));
        }
        Err(_) => set(s, FORM_ERROR, json!("Failed to add rule")),
        }
    }));
    out.extend(settle(s, &slot(POST, "/api/skills/add"), "/api/skills/add", |s: &mut S, _p, r| {
        done(s);
        match r {
        Ok(_) => {
            for k in [SKILL_NAME, SKILL_DESC, SKILL_BODY] {
                set_field(s, k, "");
            }
            set(s, MSG, json!("Skill added"));
        }
        Err(_) => set(s, FORM_ERROR, json!("Failed to add skill")),
        }
    }));
    out
}

fn act<S: ShellHost>(s: &mut S, path: &str, slug: &str, verb: &str) {
    clear(s, MSG);
    start(s, path, json!({"slug": slug}), slug, json!({"slug": slug, "verb": verb}));
}

fn add_rule<S: ShellHost>(s: &mut S) {
    let t = field_text(s, RULE_TEXT).trim().to_owned();
    if t.is_empty() {
        return set(s, FORM_ERROR, json!("Rule text is required"));
    }
    clear(s, FORM_ERROR);
    let scope = s.field(RULE_SCOPE).map(|f| f.text.trim().to_owned()).unwrap_or_else(|| "global".into());
    let scope = if scope.is_empty() { "global".to_owned() } else { scope };
    start(s, "/api/rules/add", json!({"text": t, "scope": scope}), "add-rule", json!({"slug": "add-rule"}));
}

fn add_skill<S: ShellHost>(s: &mut S) {
    let name = field_text(s, SKILL_NAME).trim().to_owned();
    if name.is_empty() {
        return set(s, FORM_ERROR, json!("Skill name is required"));
    }
    clear(s, FORM_ERROR);
    let d = field_text(s, SKILL_DESC).trim().to_owned();
    let b = field_text(s, SKILL_BODY).trim().to_owned();
    start(s, "/api/skills/add", json!({"name": name, "description": d, "body": b}), "add-skill", json!({"slug": "add-skill"}));
}

/// A small filled button: `h-6 rounded text-ui-10 font-medium` with an icon.
fn pill<S: ShellHost>(key: String, label: &str, ic: Option<&'static Icon>, fg: Color, fill: Color, grow: bool, disabled: bool, h: Option<f32>, on: impl Fn(&mut S) + 'static) -> El {
    let mut b = row()
        .key(key.clone())
        .role("button")
        .label(label.to_owned())
        .items_center()
        .justify_center()
        .gap(rem(0.25))
        .radius(rem(0.25))
        .fill(fill);
    if let Some(i) = ic {
        b = b.child(icon(i, 11.0).key(format!("{key}-icon")).color(fg));
    }
    // The `h-6` pills (Add, Approve, Reject) are `font-medium`. Distill session is not.
    let weight = if h.is_some() { 500.0 } else { 400.0 };
    b = b.child(text(label.to_owned()).key(format!("{key}-text")).font(font(10.0, weight)).color(fg).single_line());
    b = match h {
        Some(h) => b.h(h),
        None => b.px(rem(0.5)).py(rem(0.25)),
    };
    if grow {
        b = b.grow(1.0).w(0.0);
    }
    if disabled {
        b.opacity(0.4)
    } else {
        b.cursor(rune::Cursor::Pointer).on_press(move |s: &mut S, _tx: &mut Tx| on(s))
    }
}

fn input<S: ShellHost>(s: &S, key: &'static str, placeholder: &str, mono: bool) -> El {
    let c = colors();
    let mut f = Field::new(key, "", placeholder);
    f.label = match key {
        RULE_TEXT => "Rule text",
        RULE_SCOPE => "Rule scope",
        SKILL_NAME => "Skill name",
        SKILL_DESC => "Skill description",
        _ => "Skill steps",
    };
    f.mono = mono;
    f.placeholder_color = c.faint;
    f.py = rem(0.25);
    f.line = Some(kit::pane_line(11.0));
    f.fill = c.panel2;
    field(s, f, None).w_full()
}

fn section_title(key: &str, label: &str, color: Color) -> El {
    text(label.to_uppercase()).key(key.to_owned()).font(caps(10.0, 400.0, 0.05)).color(color).single_line().px(rem(0.25)).mb(rem(0.25))
}

fn add_box<S: ShellHost>(key: &str, title: &str, fields: Vec<El>, button: El) -> El {
    let c = colors();
    let head = row()
        .key(format!("{key}-title"))
        .items_center()
        .gap(rem(0.25))
        .child(icon(&PLUS, 10.0).key(format!("{key}-title-icon")).color(c.faint))
        .child(text(title.to_uppercase()).key(format!("{key}-title-text")).font(caps(10.0, 600.0, 0.05)).color(c.faint).single_line());
    col()
        .key(key.to_owned())
        .w_full()
        .gap(rem(0.5))
        .padding(rem(0.5))
        .radius(8.0)
        .fill(c.panel2.alpha(0.3))
        .border(1.0, c.edge.alpha(0.5))
        .border_layout()
        .child(head)
        .children(fields)
        .child(button)
}

/// The pane.
pub fn view<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let skills = list(s, SKILLS);
    let rules = list(s, RULES);
    let failed = s.shell().get_error(SKILLS).is_some() || s.shell().get_error(RULES).is_some();
    let by = |l: &[Value], st: &str| l.iter().filter(|x| x["state"] == st).cloned().collect::<Vec<_>>();
    let (pending, active) = (by(&skills, "pending"), by(&skills, "active"));
    let (pending_rules, active_rules) = (by(&rules, "pending"), by(&rules, "active"));
    let mut parts: Vec<El> = Vec::new();

    let distilling = busy(s, "distill");
    let distill = pill::<S>("skills-distill".into(), "Distill session", Some(&SPARKLES), c.accent, c.accent2, false, distilling, None, |s| {
        clear(s, MSG);
        start(s, "/api/skills/distill", json!({}), "distill", json!({"slug": "distill"}));
    });
    parts.push(
        row()
            .key("skills-distill-bar")
            .w_full()
            .items_center()
            .justify_between()
            .padding(rem(0.5))
            .radius(rem(0.25))
            .fill(c.panel2.alpha(0.4))
            .border(1.0, c.edge.alpha(0.3))
            .border_layout()
            .child(text("Analyze current session to propose new skills and rules.").key("skills-distill-text").font(font(10.0, 400.0)).color(c.faint).wrap().shrink().min_w(0.0))
            // `mb-1` loses to the `space-y-2` of the pane.
            .child(distill),
    );
    if let Some(m) = local(s, MSG).and_then(Value::as_str) {
        parts.push(text(m.to_owned()).key("skills-msg").font(font(10.0, 400.0)).color(c.muted).wrap().px(rem(0.25)));
    }
    if let Some(m) = local(s, FORM_ERROR).and_then(Value::as_str) {
        parts.push(text(m.to_owned()).key("skills-form-error").font(font(10.0, 400.0)).color(c.risk).wrap().px(rem(0.25)));
    }
    let wide = |key: &str, label: &str, disabled: bool, go: fn(&mut S)| pill::<S>(key.to_owned(), label, None, c.accent, c.accent2, false, disabled, Some(rem(1.5)), go).w_full();
    parts.push(add_box::<S>(
        "skills-add-rule",
        "Add rule",
        vec![input(s, RULE_TEXT, "Always run tests before claiming done", false), input(s, RULE_SCOPE, "Scope (default: global)", true)],
        wide("skills-add-rule-button", "Add rule", busy(s, "add-rule"), add_rule::<S>),
    ));
    let body = body_input(s);
    parts.push(add_box::<S>(
        "skills-add-skill",
        "Add skill",
        vec![input(s, SKILL_NAME, "Skill name", false), input(s, SKILL_DESC, "When to use this skill", false), body],
        wide("skills-add-skill-button", "Add skill", busy(s, "add-skill"), add_skill::<S>),
    ));

    if !pending.is_empty() {
        let sec = col().key("skills-pending").w_full().child(section_title("skills-pending-title", &format!("Pending review ({})", pending.len()), c.warn));
        let expanded = local(s, EXPANDED).and_then(Value::as_str).unwrap_or("").to_owned();
        let mut cards = Vec::new();
        for sk in &pending {
            let slug = sk["slug"].as_str().unwrap_or("").to_owned();
            let open = expanded == slug;
            let k = format!("skill-pending-{slug}");
            let tslug = slug.clone();
            let toggle = el()
                .key(format!("{k}-view"))
                .role("button")
                .cursor(rune::Cursor::Pointer)
                .mt(rem(0.25))
                .child(text(if open { "hide" } else { "view steps" }).key(format!("{k}-view-text")).font(font(10.0, 400.0)).color(c.accent).single_line())
                .on_press(move |s: &mut S, _tx: &mut Tx| {
                    let now = local(s, EXPANDED).and_then(Value::as_str) == Some(tslug.as_str());
                    set(s, EXPANDED, if now { Value::Null } else { json!(tslug) });
                });
            let mut card = card(&k, c.warn.alpha(0.3), c.warn.alpha(0.05))
                .child(text(sk["name"].as_str().unwrap_or("").to_owned()).key(format!("{k}-name")).font(font(12.0, 500.0)).color(c.txt).wrap())
                .child(text(sk["description"].as_str().unwrap_or("").to_owned()).key(format!("{k}-desc")).font(font(10.0, 400.0)).color(c.faint).wrap().mt(rem(0.125)))
                .child(toggle);
            if open {
                card = card.child(text(sk["body"].as_str().unwrap_or("").to_owned()).key(format!("{k}-body")).font(kit::mono(10.0, 400.0).lh(15.0)).color(c.muted).wrap().mt(rem(0.25)));
            }
            card = card.child(approve_reject::<S>(&k, &slug, "/api/skills/approve", "/api/skills/reject", busy(s, &slug)).mt(rem(0.5)));
            cards.push(card);
        }
        parts.push(stack(sec, cards));
    }

    let mut sec = col().key("skills-active").w_full().child(section_title("skills-active-title", &format!("Active ({})", active.len()), c.faint));
    if active.is_empty() {
        let t = if failed { "Could not read skills. The next try is in a few seconds." } else { "No active skills yet. Distill a finished session to propose one." };
        sec = sec.child(text(t).key("skills-active-empty").font(font(10.0, 400.0)).color(c.faint).wrap().px(rem(0.25)));
    }
    let mut cards = Vec::new();
    for sk in &active {
        let slug = sk["slug"].as_str().unwrap_or("").to_owned();
        let k = format!("skill-active-{slug}");
        let line = row()
            .key(format!("{k}-line"))
            .w_full()
            .items_center()
            .gap(rem(0.5))
            .child(text(sk["name"].as_str().unwrap_or("").to_owned()).key(format!("{k}-name")).font(font(12.0, 500.0)).color(c.txt).nowrap().truncate().grow(1.0).min_w(0.0))
            .child(text(format!("used {}x", sk["used_count"].as_i64().unwrap_or(0))).key(format!("{k}-used")).font(font(10.0, 400.0)).color(c.faint).single_line())
            .child(archive_button::<S>(&k, &slug, "/api/skills/reject"));
        cards.push(
            card(&k, c.edge, c.panel2.alpha(0.4))
                .child(line)
                .child(text(sk["description"].as_str().unwrap_or("").to_owned()).key(format!("{k}-desc")).font(font(10.0, 400.0)).color(c.faint).wrap().mt(rem(0.125))),
        );
    }
    parts.push(stack(sec, cards));

    if !pending_rules.is_empty() {
        let sec = col().key("rules-pending").w_full().child(section_title("rules-pending-title", &format!("Pending rules ({})", pending_rules.len()), c.warn));
        let mut cards = Vec::new();
        for r in &pending_rules {
            let slug = r["slug"].as_str().unwrap_or("").to_owned();
            let k = format!("rule-pending-{slug}");
            cards.push(
                card(&k, c.warn.alpha(0.3), c.warn.alpha(0.05))
                    .child(text(r["text"].as_str().unwrap_or("").to_owned()).key(format!("{k}-text")).font(font(11.0, 400.0)).color(c.txt).wrap())
                    .child(approve_reject::<S>(&k, &slug, "/api/rules/approve", "/api/rules/reject", busy(s, &slug)).mt(rem(0.375))),
            );
        }
        parts.push(stack(sec, cards));
    }

    let mut sec = col().key("rules-active").w_full().child(section_title("rules-active-title", &format!("Active rules ({})", active_rules.len()), c.faint));
    if active_rules.is_empty() {
        let t = if failed { "Could not read rules. The next try is in a few seconds." } else { "No active rules yet." };
        sec = sec.child(text(t).key("rules-active-empty").font(font(10.0, 400.0)).color(c.faint).wrap().px(rem(0.25)));
    }
    let mut cards = Vec::new();
    for r in &active_rules {
        let slug = r["slug"].as_str().unwrap_or("").to_owned();
        let k = format!("rule-active-{slug}");
        let line = row()
            .key(format!("{k}-line"))
            .w_full()
            .items_center()
            .gap(rem(0.5))
            .child(text(r["text"].as_str().unwrap_or("").to_owned()).key(format!("{k}-text")).font(font(11.0, 400.0)).color(c.txt).wrap().grow(1.0).min_w(0.0))
            .child(archive_button::<S>(&k, &slug, "/api/rules/reject"));
        cards.push(card(&k, c.edge, c.panel2.alpha(0.4)).child(line));
    }
    parts.push(stack(sec, cards));

    col().key("skills-pane").w_full().gap(rem(0.5)).children(parts)
}

/// The steps field: a three-line `textarea` (`rows={3}`, mono, `resize-y`).
fn body_input<S: ShellHost>(s: &S) -> El {
    let c = colors();
    let edit = s.field(SKILL_BODY).cloned().unwrap_or_default();
    let line = 11.0 * 1.5;
    let field = rune::text_input(&edit, kit::mono(11.0, 400.0).lh(line))
        .key("advanced.skill_body-input")
        .label("Skill steps")
        .color(c.txt)
        .placeholder("Numbered steps (markdown)", c.faint)
        .caret(c.txt, c.accent.alpha(0.3))
        .on_edit(|s: &mut S| s.field_mut(SKILL_BODY))
        .on_input_key(|s: &mut S, ev, _tx| marionette_ui::enter_line(s.field_mut(SKILL_BODY), ev))
        .w_full()
        .h(3.0 * line + 2.0 * rem(0.25) + 2.0)
        .px(rem(0.5))
        .py(rem(0.25))
        .radius(rem(0.25))
        .fill(c.panel2)
        .border(1.0, c.edge)
        .focus_border(c.accent)
        .border_layout()
        .no_focus_ring();
    // Chromium's `resize-y` grip, 1 px inside the bottom right corner of the border. A row of no
    // height after the field holds it, so it draws over the field.
    let grip = row()
        .key("advanced.skill_body-grip")
        .w_full()
        .h(0.0)
        .justify_end()
        .pr(1.0)
        .child(icon(&RESIZE_GRIP, 8.0).key("advanced.skill_body-grip-icon").color(hex("#a7a8aa")).mt(-9.0));
    // A `textarea` is inline-block: the line box under it keeps the descent of the body strut
    // (24 px at 2x under the field at 1280 px, against 15 px without it).
    col().key("advanced.skill_body").w_full().child(field).child(grip).pb(0.37 * body_size())
}

/// Chromium's resize grip (2x pixels of the React reference `advanced-skills-open`).
static RESIZE_GRIP: Icon = Icon {
    name: "advanced-resize-grip",
    view: 8.0,
    body: r#"<path d="M1 7 7 1M5 7 7 5" fill="none" stroke="currentColor" stroke-width="1"/>"#,
};

/// The cards of a section: `mb-1.5` on each card. The margin of the last card collapses into the
/// `space-y-2` margin of the next section (8 px), so only the cards before another card keep it.
fn stack(sec: El, cards: Vec<El>) -> El {
    let n = cards.len();
    cards.into_iter().enumerate().fold(sec, |sec, (i, card)| sec.child(if i + 1 < n { card.mb(rem(0.375)) } else { card }))
}

fn card(key: &str, border: Color, fill: Color) -> El {
    col().key(key.to_owned()).w_full().padding(rem(0.5)).radius(8.0).fill(fill).border(1.0, border).border_layout()
}

fn approve_reject<S: ShellHost>(key: &str, slug: &str, approve: &'static str, reject: &'static str, busy: bool) -> El {
    let c = colors();
    let (a, r) = (slug.to_owned(), slug.to_owned());
    row()
        .key(format!("{key}-actions"))
        .w_full()
        .gap(rem(0.375))
        .child(pill::<S>(format!("{key}-approve"), "Approve", Some(&CHECK), c.good, c.good.alpha(0.2), true, busy, Some(rem(1.5)), move |s| act(s, approve, &a, "Approve")))
        .child(pill::<S>(format!("{key}-reject"), "Reject", Some(&X), c.risk, c.risk.alpha(0.15), true, busy, Some(rem(1.5)), move |s| act(s, reject, &r, "Reject")))
}

fn archive_button<S: ShellHost>(key: &str, slug: &str, path: &'static str) -> El {
    let c = colors();
    let sl = slug.to_owned();
    el().key(format!("{key}-archive"))
        .role("button")
        .label("Archive")
        .cursor(rune::Cursor::Pointer)
        .hover_group_pointer()
        .child(icon(&ARCHIVE, 11.0).key(format!("{key}-archive-icon")).color(c.muted).group_color(c.risk))
        .on_press(move |s: &mut S, _tx: &mut Tx| act(s, path, &sl, "Reject"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use marionette_ui::{Action, Shell};

    #[derive(Default)]
    struct H {
        shell: Shell,
        posts: Vec<String>,
    }
    impl ShellHost for H {
        fn shell(&self) -> &Shell {
            &self.shell
        }
        fn act(&mut self, a: Action) {
            match a {
                Action::Local(k, v) => {
                    self.shell.local.insert(k, v);
                }
                Action::Post { path, .. } => self.posts.push(path),
                _ => {}
            }
        }
        fn field(&self, _: &str) -> Option<&rune::TextEdit> {
            None
        }
        fn field_mut(&mut self, _: &str) -> &mut rune::TextEdit {
            unreachable!()
        }
    }

    /// Distill and Approve wait in their own slots, so the Distill result is not lost. A second
    /// post to a path in flight goes out after the first one ends.
    #[test]
    fn each_path_keeps_its_own_pending_post() {
        let mut h = H::default();
        start(&mut h, "/api/skills/distill", json!({}), "distill", json!({"slug": "distill"}));
        act(&mut h, "/api/skills/approve", "a", "Approve");
        assert!(kit::pending(&h, &slot(POST, "/api/skills/distill")));
        assert!(kit::pending(&h, &slot(POST, "/api/skills/approve")));
        // React `busy` names the newest action.
        assert!(busy(&h, "a") && !busy(&h, "distill"));
        act(&mut h, "/api/skills/approve", "b", "Approve");
        assert_eq!(h.posts, ["/api/skills/distill", "/api/skills/approve"]);
        assert_eq!(local(&h, &slot(POST, "/api/skills/approve")).map(|p| p["slug"].clone()), Some(json!("a")));
        assert!(busy(&h, "b"));
        kit::finish(&mut h, &slot(POST, "/api/skills/approve"), "/api/skills/approve", done);
        assert!(!busy(&h, "b"));
        assert_eq!(h.posts.len(), 3);
        assert_eq!(local(&h, &slot(POST, "/api/skills/approve")).map(|p| p["slug"].clone()), Some(json!("b")));
    }
}
