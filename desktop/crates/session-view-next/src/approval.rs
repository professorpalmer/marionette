//! The Marionette "Command needs approval" card (React `TranscriptList` `command_approval`).
//!
//! Full-auto did not run a command that the safety policy blocked. The card shows the command as
//! it will run ([`visible_command`]), the reason, and the decision buttons. The host keeps the
//! local state of a card and posts the decision ([`crate::TimelineHost::approval_card`],
//! [`crate::TimelineHost::decide_approval`]). The card sits in the timeline as a notice, so it
//! keeps its place in the stream.

use rune::{Cursor, El, Icon, TextStyle, Tx, col, el, icon, row, text};

use crate::TimelineHost;
use crate::style::{MN_SANS, MN_TRACKING, mn_color, mn_rem};

/// The state of one approval (`CommandApprovalItem.status`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ApprovalStatus {
    Pending,
    Approving,
    Approved,
    /// Approved for each later run in this project.
    Always,
    Rejected,
    Error,
}

impl ApprovalStatus {
    /// The stored `status` (`transcriptItems.ts`): an unknown value is pending.
    pub fn parse(s: &str) -> Self {
        match s {
            "approving" => Self::Approving,
            "approved" => Self::Approved,
            "always" => Self::Always,
            "rejected" => Self::Rejected,
            "error" => Self::Error,
            _ => Self::Pending,
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Pending => "pending",
            Self::Approving => "approving",
            Self::Approved => "approved",
            Self::Always => "always",
            Self::Rejected => "rejected",
            Self::Error => "error",
        }
    }

    /// `commandApprovalStatusCopy` (`autoReceipts.ts`).
    pub fn copy(self) -> &'static str {
        match self {
            Self::Approving => "Applying decision\u{2026}",
            Self::Approved => "Approved once \u{2014} not run yet; retry queued.",
            Self::Always => "Always allowed in this project. You can remove it in Settings, Safety.",
            Self::Rejected => "Rejected \u{2014} command was not run.",
            Self::Error => "Decision failed \u{2014} command remains blocked.",
            Self::Pending => "",
        }
    }
}

/// A decision of the operator (`onCommandApproval(it, true | "amendment" | false)`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Decision {
    /// One run.
    Approve,
    /// Each run in this project, until the operator removes it in Settings.
    Always,
    Amendment,
    Reject,
}

/// What the card shows.
#[derive(Clone, Debug, PartialEq)]
pub struct ApprovalCard {
    /// The id of this request. A later request for the same command has another one.
    pub approval_id: String,
    pub command: String,
    pub category: String,
    pub reason: String,
    pub matched: String,
    pub amendment: String,
    pub status: ApprovalStatus,
    pub error: String,
    /// The card has no current approval id, or the backend said it changed
    /// (`refreshRequired`): it takes no decision.
    pub refresh_required: bool,
}

impl ApprovalCard {
    /// The card of a stored row or a `command_approval_pending` frame. A card with no approval
    /// id cannot be decided (`commandApprovalRefreshRequired`).
    pub fn from_row(row: &serde_json::Value) -> Self {
        let field = |k: &str| row[k].as_str().unwrap_or("").to_owned();
        Self {
            approval_id: field("approval_id"),
            command: field("command"),
            category: field("category"),
            reason: field("reason"),
            matched: field("matched"),
            amendment: field("suggested_amendment"),
            status: match ApprovalStatus::parse(row["status"].as_str().unwrap_or("")) {
                ApprovalStatus::Approved if row["always"] == true => ApprovalStatus::Always,
                status => status,
            },
            error: field("error"),
            refresh_required: row["approval_id"].as_str().is_none_or(str::is_empty),
        }
    }

    /// The buttons show (`decisionPending`).
    pub fn takes_decision(&self) -> bool {
        !self.refresh_required && matches!(self.status, ApprovalStatus::Pending | ApprovalStatus::Error)
    }
}

/// A space or tab run of this length or more shows as a count (`SPACE_RUN`).
const SPACE_RUN: usize = 8;
/// More blank lines than this show as a count (`BLANK_LINE_RUN`).
const BLANK_LINE_RUN: usize = 3;

/// Unicode `Default_Ignorable_Code_Point` (DerivedCoreProperties.txt): code points that render as
/// nothing (React `\p{Default_Ignorable_Code_Point}`).
const DEFAULT_IGNORABLE: [(u32, u32); 17] = [
    (0x00AD, 0x00AD),
    (0x034F, 0x034F),
    (0x061C, 0x061C),
    (0x115F, 0x1160),
    (0x17B4, 0x17B5),
    (0x180B, 0x180F),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x206F),
    (0x3164, 0x3164),
    (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0),
    (0xFFF0, 0xFFF8),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
];

/// `isHidden` (`visibleCommand.ts`): a code point that shows as nothing, or as a space that the
/// shell does not split on. A Rust string holds no lone surrogate, so that case of React has no
/// counterpart here.
fn is_hidden(cp: u32) -> bool {
    if DEFAULT_IGNORABLE.iter().any(|&(a, b)| (a..=b).contains(&cp)) {
        return true;
    }
    match cp {
        // C0 except LF and TAB (CR and ESC show), DEL, C1.
        0x00..=0x1F => cp != 0x0A && cp != 0x09,
        0x7F..=0x9F => true,
        0x180E => true,
        0x2028..=0x202E => true,
        0xFFF9..=0xFFFB => true,
        0xE0100..=0xE01EF => true,
        // Blank-looking letters: the braille blank (the Hangul fillers are in the table).
        0x2800 => true,
        // Spaces that the shell does not split on: "rm\u{A0}-rf" is one word.
        0x00A0 | 0x1680 | 0x2000..=0x200A | 0x202F | 0x205F | 0x3000 => true,
        _ => false,
    }
}

/// `visibleCommand`: the display copy of a command that a person must approve. A hidden code
/// point becomes a visible `\u{...}` escape, a long space run and a long blank line run show as
/// a count, so the copy cannot look shorter or other than what runs. The run and the approval
/// identity never use this copy.
pub fn visible_command(command: &str) -> String {
    let mut out = String::with_capacity(command.len());
    for ch in command.chars() {
        let cp = ch as u32;
        if is_hidden(cp) {
            out.push_str(&format!("\\u{{{cp:04X}}}"));
        } else {
            out.push(ch);
        }
    }
    collapse_blank_lines(&collapse_spaces(&out))
}

/// `[ \t]{8,}` becomes ` [N spaces] `.
fn collapse_spaces(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut run = String::new();
    let flush = |out: &mut String, run: &mut String| {
        if run.chars().count() >= SPACE_RUN {
            out.push_str(&format!(" [{} spaces] ", run.chars().count()));
        } else {
            out.push_str(run);
        }
        run.clear();
    };
    for ch in s.chars() {
        if ch == ' ' || ch == '\t' {
            run.push(ch);
        } else {
            flush(&mut out, &mut run);
            out.push(ch);
        }
    }
    flush(&mut out, &mut run);
    out
}

/// `\n{4,}` becomes `\n[N blank lines]\n` (N is the run length less one).
fn collapse_blank_lines(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut run = 0usize;
    let flush = |out: &mut String, run: &mut usize| {
        if *run > BLANK_LINE_RUN {
            out.push_str(&format!("\n[{} blank lines]\n", *run - 1));
        } else {
            out.extend(std::iter::repeat_n('\n', *run));
        }
        *run = 0;
    };
    for ch in s.chars() {
        if ch == '\n' {
            run += 1;
        } else {
            flush(&mut out, &mut run);
            out.push(ch);
        }
    }
    flush(&mut out, &mut run);
    out
}

const TXT: &str = "#ececef";
const MUTED: &str = "#9aa1ab";
const FAINT: &str = "#8b919a";
const EDGE: &str = "#2c3036";
const PANEL: &str = "#181a1d";
/// `bg-panel2/40`.
const PANEL2_40: &str = "#22262b66";
/// `bg-panel2/60`.
const PANEL2_60: &str = "#22262b99";
/// `bg-panel/60`.
const PANEL_60: &str = "#181a1d99";
/// `text-accent/85`.
const ACCENT_85: &str = "#e0a45ad9";
/// `hover:border-accent/40`.
const ACCENT_40: &str = "#e0a45a66";
/// `text-risk/80`, `text-risk/90`.
const RISK_80: &str = "#e0796bcc";
const RISK_90: &str = "#e0796be6";

/// `text-ui-11`.
const UI_11: TextStyle = TextStyle::new(11.0, 400.0).lh(16.5).tracking(MN_TRACKING).family(MN_SANS);
/// `font-medium`.
const UI_11_MEDIUM: TextStyle = TextStyle::new(11.0, 500.0).lh(16.5).tracking(MN_TRACKING).family(MN_SANS);
/// `text-ui-10 font-mono`.
const MONO_10: TextStyle = TextStyle::new(10.0, 400.0).lh(15.0).tracking(crate::style::MN_TRACKING - 0.0155 * 10.0).family(rune::tok::Family::SystemMono);
/// `text-ui-10.5 font-mono`.
const MONO_10_5: TextStyle = TextStyle::new(10.5, 400.0).lh(15.75).tracking(crate::style::MN_TRACKING - 0.0155 * 10.5).family(rune::tok::Family::SystemMono);
/// `text-ui-10`.
const UI_10: TextStyle = TextStyle::new(10.0, 400.0).lh(15.0).tracking(MN_TRACKING).family(MN_SANS);

/// `max-w-2xl`.
const CARD_MAX_W: f32 = 672.0;
/// `max-h-28`.
const COMMAND_MAX_H: f32 = 112.0;

/// Lucide `x-circle` (`XCircle`).
static X_CIRCLE: Icon = Icon {
    name: "lucide-circle-x",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="m15 9-6 6"/><path d="m9 9 6 6"/></g>"#,
};

/// A decision button: `rounded-md border border-edge px-2.5 py-1`.
fn button<S: TimelineHost>(key: &'static str, label: &'static str, fill: &str, ink: &str, weight: f32, at: (&str, &serde_json::Value), decision: Decision) -> El {
    let (session, stored) = (at.0.to_owned(), at.1.clone());
    row()
        .key(key)
        .role("button")
        .label(label)
        .px(mn_rem(0.625))
        .py(mn_rem(0.25))
        .radius(mn_rem(0.375))
        .border(1.0, mn_color(EDGE))
        .fill(mn_color(fill))
        .hover_border(mn_color(ACCENT_40))
        .cursor(Cursor::Pointer)
        .focusable(true)
        .child(text(label).font(if weight > 400.0 { UI_11_MEDIUM } else { UI_11 }).color(mn_color(ink)).single_line())
        .on_press(move |s: &mut S, tx: &mut Tx| S::decide_approval(s, &session, &stored, decision, tx))
}

/// The row of the approval part with `payload` in `session` (`marionette_wire::APPROVAL_TOOL`).
pub fn view<S: TimelineHost>(s: &S, session: &str, payload: &opencode_kit::model::ToolPayload) -> El {
    let input = payload.input();
    let hash = input["command_hash"].as_str().unwrap_or("");
    card::<S>(session, &input, &s.approval_card(session, hash, ApprovalCard::from_row(&input)))
}

/// The card (`role="alert"`, `rounded-md border border-edge bg-panel2/40 px-3.5 py-3`).
pub fn card<S: TimelineHost>(session: &str, stored: &serde_json::Value, c: &ApprovalCard) -> El {
    let id = stored["command_hash"].as_str().unwrap_or("");
    let at = (session, stored);
    let category = (!c.category.is_empty()).then(|| format!("category: {}", c.category));
    let matched = (!c.matched.is_empty()).then(|| format!("matched: {}", c.matched));
    let facts = match (category, matched) {
        (Some(a), Some(b)) => Some(format!("{a} \u{b7} {b}")),
        (a, b) => a.or(b),
    };
    let why = [&c.reason, &c.category].into_iter().find(|t| !t.is_empty()).map_or("Safety policy requires an explicit decision.", String::as_str);
    let command = col()
        .key("approval-command")
        .w_full()
        .mt(mn_rem(0.5))
        .max_h(COMMAND_MAX_H)
        .scroll(rune::ScrollSpec::default())
        .padding(mn_rem(0.5))
        .radius(4.0)
        .border(1.0, mn_color(EDGE))
        .fill(mn_color(PANEL_60))
        .child(text(visible_command(&c.command)).font(MONO_10_5).color(mn_color(ACCENT_85)).wrap_anywhere().selectable(true));
    let amendment = (!c.amendment.is_empty()).then(|| {
        row()
            .key("approval-amendment")
            .w_full()
            .mt(mn_rem(0.375))
            .child(text("Suggested safer rewrite: ").font(UI_10).color(mn_color(MUTED)).single_line())
            .child(text(visible_command(&c.amendment)).font(MONO_10).color(mn_color(ACCENT_85)).wrap_anywhere().shrink().min_w(0.0))
    });
    let error = (!c.error.is_empty()).then(|| text(c.error.clone()).key("approval-error").font(UI_11).color(mn_color(RISK_90)).wrap().mt(mn_rem(0.375)));
    let actions = if c.takes_decision() {
        row()
            .key("approval-actions")
            .mt(mn_rem(0.5))
            .gap(mn_rem(0.5))
            .center_y()
            .flex_wrap()
            .child(button::<S>("approval-approve", "Approve once and retry", PANEL, TXT, 500.0, at, Decision::Approve))
            .child(button::<S>("approval-always", "Always allow in this project", PANEL, TXT, 500.0, at, Decision::Always))
            .children((!c.amendment.is_empty()).then(|| button::<S>("approval-amend", "Approve suggested amendment", PANEL, TXT, 500.0, at, Decision::Amendment)))
            .child(button::<S>("approval-reject", "Reject", PANEL2_60, MUTED, 400.0, at, Decision::Reject))
    } else {
        let copy = if c.refresh_required { "Refresh this conversation to decide this approval." } else { c.status.copy() };
        row().key("approval-actions").mt(mn_rem(0.5)).child(text(copy).key("approval-status").font(UI_11).color(mn_color(FAINT)).wrap())
    };
    let body = col()
        .key("approval-body")
        .grow(1.0)
        .shrink()
        .min_w(0.0)
        .child(text("Command needs approval").key("approval-title").font(UI_11_MEDIUM).color(mn_color(TXT)))
        .child(text(format!("Full-auto did not run this command. {why}")).font(UI_11).color(mn_color(MUTED)).wrap().mt(2.0))
        .children(facts.map(|f| text(f).key("approval-facts").font(MONO_10).color(mn_color(FAINT)).wrap_anywhere().mt(mn_rem(0.25))))
        .child(command)
        .children(amendment)
        .children(error)
        .child(actions);
    let inner = row()
        .key("approval-row")
        .w_full()
        .gap(mn_rem(0.5))
        .child(el().mt(2.0).child(icon(&X_CIRCLE, 15.0).color(mn_color(RISK_80))))
        .child(body);
    col().key(format!("approval-{id}")).w_full().py(mn_rem(0.375)).child(
        col()
            .key("approval-card")
            .role("alert")
            .label("Command needs approval")
            .w_full()
            .max_w(CARD_MAX_W)
            .px(mn_rem(0.875))
            .py(mn_rem(0.75))
            .radius(mn_rem(0.375))
            .border(1.0, mn_color(EDGE))
            .fill(mn_color(PANEL2_40))
            .child(inner),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    /// `visibleCommand.test.ts`: hidden code points escape, and long runs collapse.
    #[test]
    fn hidden_code_points_show_as_escapes() {
        assert_eq!(visible_command("echo hi"), "echo hi");
        assert_eq!(visible_command("rm\u{200B} -rf /"), "rm\\u{200B} -rf /");
        assert_eq!(visible_command("a\u{202E}b"), "a\\u{202E}b");
        assert_eq!(visible_command("x\u{E0041}"), "x\\u{E0041}");
        assert_eq!(visible_command("a\rb\u{1B}"), "a\\u{000D}b\\u{001B}");
        assert_eq!(visible_command("a\tb\nc"), "a\tb\nc");
    }

    /// v0.9.718 (`08aa0d4b`, `70e3e05d`): blank-looking letters, odd spaces and the other
    /// default ignorable code points show too.
    #[test]
    fn blank_letters_odd_spaces_and_ignorables_show() {
        assert_eq!(visible_command("rm\u{A0}-rf"), "rm\\u{00A0}-rf");
        assert_eq!(visible_command("a\u{3164}b"), "a\\u{3164}b");
        assert_eq!(visible_command("a\u{2800}b"), "a\\u{2800}b");
        assert_eq!(visible_command("a\u{3000}b\u{2003}c"), "a\\u{3000}b\\u{2003}c");
        assert_eq!(visible_command("a\u{180B}b\u{17B4}c"), "a\\u{180B}b\\u{17B4}c");
        assert_eq!(visible_command("a\u{1D173}b"), "a\\u{1D173}b");
    }

    #[test]
    fn long_runs_collapse() {
        assert_eq!(visible_command(&format!("a{}b", " ".repeat(8))), "a [8 spaces] b");
        assert_eq!(visible_command(&format!("a{}b", " ".repeat(7))), format!("a{}b", " ".repeat(7)));
        assert_eq!(visible_command("a\n\n\n\nb"), "a\n[3 blank lines]\nb");
        assert_eq!(visible_command("a\n\n\nb"), "a\n\n\nb");
    }

    #[test]
    fn statuses_follow_react() {
        assert_eq!(ApprovalStatus::parse("weird"), ApprovalStatus::Pending);
        assert_eq!(ApprovalStatus::parse("approved").copy(), "Approved once \u{2014} not run yet; retry queued.");
        let stored = serde_json::json!({"approval_id": "ap1", "status": "approved", "always": true});
        assert_eq!(ApprovalCard::from_row(&stored).status, ApprovalStatus::Always, "a reload keeps the kind of approval");
        let mut c = ApprovalCard {
            approval_id: "ap1".into(),
            command: "x".into(),
            category: String::new(),
            reason: String::new(),
            matched: String::new(),
            amendment: String::new(),
            status: ApprovalStatus::Error,
            error: "no".into(),
            refresh_required: false,
        };
        assert!(c.takes_decision(), "an error can be decided again");
        c.refresh_required = true;
        assert!(!c.takes_decision());
        c.refresh_required = false;
        c.status = ApprovalStatus::Approving;
        assert!(!c.takes_decision());
    }
}
