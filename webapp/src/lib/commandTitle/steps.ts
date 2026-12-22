/** One step of a command, and the words that name it. */

/** The sort of work, for an icon. */
export type CommandKind =
  | "read"
  | "search"
  | "edit"
  | "delete"
  | "git"
  | "test"
  | "build"
  | "package"
  | "web"
  | "process"
  | "machine"
  | "script"
  | "wait";

/** One thing that the command does. */
export type Step = {
  kind: CommandKind;
  /** "Searched". */
  past: string;
  /** "Searching". */
  now: string;
  /** "src for “foo”". It can be empty. */
  object: string;
  /** It changes files, processes, packages or a remote. */
  writes: boolean;
  /** It is the command as it is: the table cannot read it with certainty. */
  raw?: true;
};

export function read(kind: CommandKind, past: string, now: string, object: string): Step {
  return { kind, past, now, object, writes: false };
}

export function write(kind: CommandKind, past: string, now: string, object: string): Step {
  return { kind, past, now, object, writes: true };
}

export function wrote(file: string): Step {
  return write("edit", "Wrote", "Writing", name(file));
}

/**
 * The step as it is, for a command that the table cannot read with certainty. It counts as a step
 * that changes something, so it always shows.
 */
export function raw(prog: string, args: readonly string[]): Step {
  return { ...write("script", "Ran", "Running", clip([prog, ...args].join(" "), 60)), raw: true };
}

// ---- text ------------------------------------------------------------------

/** The longest object that shows in full. */
export const LONG = 34;

// `\s` and `trim()` do not agree with the native client on U+0085 and U+FEFF.
const SPACE = /^\p{White_Space}$/u;
const NOT_SPACE = /\P{White_Space}+/gu;
const ALPHANUMERIC = /^[\p{Alphabetic}\p{N}]+$/u;

export function isSpace(c: string | undefined): boolean {
  return c !== undefined && SPACE.test(c);
}

export function trim(s: string): string {
  let from = 0;
  let to = s.length;
  while (from < to && SPACE.test(s[from])) from += 1;
  while (to > from && SPACE.test(s[to - 1])) to -= 1;
  return s.slice(from, to);
}

export function trimEndOf(s: string, ends: string): string {
  let to = s.length;
  while (to > 0 && ends.includes(s[to - 1])) to -= 1;
  return s.slice(0, to);
}

export function trimStartOf(s: string, starts: string): string {
  let from = 0;
  while (from < s.length && starts.includes(s[from])) from += 1;
  return s.slice(from);
}

export function clip(text: string, max: number): string {
  const s = (text.match(NOT_SPACE) ?? []).join(" ");
  const chars = Array.from(s);
  if (chars.length <= max) return s;
  // An accent stays with its letter.
  let end = max - 1;
  while (end > 0 && /^[\u0300-\u036f\u1ab0-\u1aff\u1dc0-\u1dff\u20d0-\u20ff\ufe20-\ufe2f]$/.test(chars[end])) end -= 1;
  if (end === 0) end = max - 1;
  return `${trim(chars.slice(0, end).join(""))}…`;
}

/** A quoted text. Null when it has no words. */
export function quote(text: string): string | null {
  const s = clip(text, 30);
  return s ? `“${s}”` : null;
}

/** A Windows path with `/`: `C:\\Users\\me\\notes.txt`. */
export function slashes(path: string): string {
  return /^([^\\/]:\\|\\\\)/.test(path) ? path.split("\\").join("/") : path;
}

export function digits(s: string): boolean {
  return /^[0-9]+$/.test(s);
}

/** The words of a text, for a check of what is in it. */
export function tokens(s: string): string[] {
  return (s.match(/[\p{Alphabetic}\p{N}_]+/gu) ?? []).map((w) => w.toLowerCase());
}

/** Is one of `names` an argument? */
export function any(args: readonly string[], names: readonly string[]): boolean {
  return args.some((a) => names.includes(a));
}

// ---- names -----------------------------------------------------------------

/** The last part of a path. A saved tool result (`toolu_...txt`) has no useful name. */
export function name(path: string): string {
  const p = trimEndOf(slashes(path), "/");
  switch (p) {
    case "": return "/";
    case ".": case "./.": case "$PWD": return "this folder";
    case "..": return "the folder above";
    case "~": case "$HOME": return "home";
    case "{}": return "files that match";
    case "*": case "**": case "./*": case "./**": return "everything here";
  }
  const cut = p.lastIndexOf("/");
  const last = p.slice(cut + 1);
  const folder = p.slice(0, Math.max(0, cut));
  if (last === ".") return name(folder);
  if (last === "..") return "a folder";
  // A variable or a substitution has no name before the shell runs.
  if (last.includes("$") || p.includes("$(")) return "a file";
  if (last.startsWith("*.") && ALPHANUMERIC.test(last.slice(2))) return `${last.slice(1)} files`;
  if (/^(toolu|call)_[A-Za-z]*[0-9][A-Za-z0-9]*(\.(txt|json|log))?$/.test(last)) return "a saved result";
  if (last === "*" || last === "**") {
    const parent = folder.replace(/(^|\/)\*\*?(\/\*\*?)*$/, "");
    return parent || p.startsWith("/") ? `everything in ${name(parent)}` : "everything here";
  }
  return clip(last, LONG) || "a file";
}

/** "a", "a and b", "a +2 more". `none` when there is nothing. */
export function list(given: readonly string[], none: string): string {
  const all = [...new Set(given)].filter((w) => w);
  if (all.length === 0) return none;
  if (all.length === 1) return all[0];
  if (all.length === 2) return `${all[0]} and ${all[1]}`;
  return `${all[0]} +${all.length - 1} more`;
}

/** Names that can look the same after the cut: "aaaa… +1 more". */
export function cutList(words: readonly string[]): string {
  const all = [...new Set(words)].map((w) => clip(w, LONG)).filter((w) => w);
  return new Set(all).size < all.length ? `${all[0]} +${all.length - 1} more` : list(all, "");
}

export function names(paths: readonly string[], none: string): string {
  const all = [...new Set(paths)].map(name);
  const saved = all.filter((n) => n === "a saved result").length;
  if (saved > 1 && saved === all.length) return `${saved} saved results`;
  return list(all, none);
}
