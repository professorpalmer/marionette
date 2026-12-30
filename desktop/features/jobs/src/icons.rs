//! The lucide icons that the React Jobs panel draws (`lucide-react` 0.x, paths copied as is).

use rune::Icon;

macro_rules! lucide {
    ($id:ident, $name:literal, $body:literal) => {
        pub static $id: Icon = Icon {
            name: $name,
            view: 24.0,
            body: concat!(r#"<g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">"#, $body, "</g>"),
        };
    };
}

lucide!(CHEVRON_RIGHT, "lucide-chevron-right", r#"<path d="m9 18 6-6-6-6"/>"#);
lucide!(CHEVRON_DOWN, "lucide-chevron-down", r#"<path d="m6 9 6 6 6-6"/>"#);
lucide!(LOADER, "lucide-loader-circle", r#"<path d="M21 12a9 9 0 1 1-6.219-8.56"/>"#);
lucide!(CHECK_CIRCLE, "lucide-circle-check", r#"<circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/>"#);
lucide!(X_CIRCLE, "lucide-circle-x", r#"<circle cx="12" cy="12" r="10"/><path d="m15 9-6 6"/><path d="m9 9 6 6"/>"#);
lucide!(CIRCLE, "lucide-circle", r#"<circle cx="12" cy="12" r="10"/>"#);
lucide!(
    ALERT,
    "lucide-triangle-alert",
    r#"<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/>"#
);
lucide!(
    EXTERNAL,
    "lucide-external-link",
    r#"<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>"#
);
lucide!(
    NETWORK,
    "lucide-network",
    r#"<rect x="16" y="16" width="6" height="6" rx="1"/><rect x="2" y="16" width="6" height="6" rx="1"/><rect x="9" y="2" width="6" height="6" rx="1"/><path d="M5 16v-3a1 1 0 0 1 1-1h12a1 1 0 0 1 1 1v3"/><path d="M12 12V8"/>"#
);
lucide!(INFO, "lucide-info", r#"<circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/>"#);
lucide!(
    CPU,
    "lucide-cpu",
    r#"<path d="M12 20v2"/><path d="M12 2v2"/><path d="M17 20v2"/><path d="M17 2v2"/><path d="M2 12h2"/><path d="M2 17h2"/><path d="M2 7h2"/><path d="M20 12h2"/><path d="M20 17h2"/><path d="M20 7h2"/><path d="M7 20v2"/><path d="M7 2v2"/><rect x="4" y="4" width="16" height="16" rx="2"/><rect x="8" y="8" width="8" height="8" rx="1"/>"#
);

/// `MetadataActivityIndicator`: a `h-3 w-3` (0.75rem) ring (`border-2 border-current border-t-transparent`).
/// The ring is drawn on a 12 unit box so the stroke is 2 px at size 12.
pub static RING: Icon = Icon {
    name: "jobs-activity-ring",
    view: 12.0,
    body: r#"<path d="M9.54 2.46 A5 5 0 1 1 2.46 2.46" fill="none" stroke="currentColor" stroke-width="2"/>"#,
};

/// The arrow of the native `<select>` (Chromium draws it, not lucide). Measured on the React
/// crop: about 8.75 px wide, 4.75 px high, a stroke of about 1 px. Drawn at 14.5 px.
pub static SELECT_ARROW: Icon = Icon {
    name: "jobs-select-arrow",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="square" stroke-linejoin="miter"><path d="m6 9 6 6 6-6"/></g>"#,
};

/// The disclosure triangle of a `<details>` summary (Chromium `list-style: disclosure-closed`).
pub static DISCLOSURE: Icon = Icon {
    name: "jobs-disclosure",
    view: 10.0,
    body: r#"<path d="M1.5 0.8 L8.6 5 L1.5 9.2 Z" fill="currentColor"/>"#,
};
pub static DISCLOSURE_OPEN: Icon = Icon {
    name: "jobs-disclosure-open",
    view: 10.0,
    body: r#"<path d="M0.8 1.5 L9.2 1.5 L5 8.6 Z" fill="currentColor"/>"#,
};

/// The marker of the Coverage `<details>`: the closed triangle with no space at its left, so its
/// ink starts where the React marker does.
pub static DISCLOSURE_FLUSH: Icon = Icon {
    name: "jobs-disclosure-flush",
    view: 10.0,
    body: r#"<path d="M0 0.8 L7.1 5 L0 9.2 Z" fill="currentColor"/>"#,
};
lucide!(
    COPY,
    "lucide-copy",
    r#"<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>"#
);
lucide!(CHECK, "lucide-check", r#"<path d="M20 6 9 17l-5-5"/>"#);
lucide!(
    ACTIVITY,
    "lucide-activity",
    r#"<path d="M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2"/>"#
);
