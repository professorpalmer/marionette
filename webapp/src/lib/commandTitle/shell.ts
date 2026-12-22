/**
 * Splits a shell line into pipelines of simple commands. It runs nothing.
 *
 * It knows the shell that people and models write each day: quotes, escapes, `$(...)`, `$name`,
 * pipes, lists, subshells, redirections, comments and here-documents. Anything else (`case`, `[[`,
 * `((`, arrays, `$'...'`, backticks, `<(...)`) makes it unsure, and the title is the raw text. In
 * 5,445 real commands, less than 2 of 100 have such a part. Do not add them here.
 */
import { DOLLAR } from "./steps";

/** One simple command. */
export type Cmd = {
  words: string[];
  /** The text of its here-document or here-string. */
  heredoc: string | null;
  /** The file that `<` reads. */
  stdin: string | null;
  /** The files that `>` and `>>` write, except devices. */
  writesTo: string[];
  /** The commands in `$(...)`. */
  subs: string[];
};

/** Words before a command. */
export const KEYWORDS = ["do", "then", "else", "elif", "if", "while", "until", "!", "{", "}"];

/** What the next word is, after a redirection. `number` is the 1 in `2>&1`. */
type Target = "write" | "read" | "text" | "number";

/** The start of a here-document: `<<'END'`. */
type Doc = {
  end: string;
  /** `<<-`: tabs before the end word are fine. */
  tabs: boolean;
  /** The end word has quotes: the text has no substitutions. */
  plain: boolean;
};

function literal(text: string): string {
  return text.split("$").join(DOLLAR);
}

/** The text has a part that this file does not read. */
class Unsure extends Error {}

function empty(): Cmd {
  return { words: [], heredoc: null, stdin: null, writesTo: [], subs: [] };
}

function isEmpty(c: Cmd): boolean {
  return !c.words.length && c.heredoc === null && c.stdin === null && !c.writesTo.length && !c.subs.length;
}

/** The pipelines of `text`, in order. Null when the text has a part that this file does not read. */
export function pipelines(text: string): Cmd[][] | null {
  try {
    return new Shell(text).run();
  } catch (e) {
    if (e instanceof Unsure) return null;
    throw e;
  }
}

class Shell {
  private readonly s: string[];
  private readonly lastBreakAt: number;
  private i = 0;
  private readonly lines: Cmd[][] = [];
  private line: Cmd[] = [];
  private cmd = empty();
  private word: string | null = null;
  /** A part of the word is in quotes. */
  private quoted = false;
  private target: Target | null = null;
  /** Open `(`. */
  private depth = 0;
  /** Nothing came after the last `|`, so a line break goes on with the pipeline. */
  private afterPipe = false;
  /** The here-documents that start after the end of the line, and the commands that read them. */
  private docs: Array<{ doc: Doc; cmd: Cmd }> = [];

  constructor(text: string) {
    this.s = Array.from(text);
    this.lastBreakAt = lastBreak(this.s);
  }

  run(): Cmd[][] {
    const s = this.s;
    while (this.i < s.length) {
      const c = s[this.i];
      if (c === "\n") {
        this.lineBreak();
      } else if (isBlank(c)) {
        this.endWord();
      } else if (c === "#" && this.word === null) {
        this.i = indexOf(s, this.i, "\n");
        continue;
      } else if (c === "\\" && s[this.i + 1] === "\n") {
        this.i += 1;
      } else {
        this.afterPipe = false;
        this.step(c, s[this.i + 1]);
      }
      this.i += 1;
    }
    this.endLine();
    return this.lines;
  }

  private push(text: string) {
    this.word = (this.word ?? "") + text;
  }

  /** Text in quotes, after a backslash, or of a substitution. */
  private pushQuoted(text: string) {
    this.push(text);
    this.quoted = true;
  }

  private endWord() {
    const { word, quoted, target } = this;
    this.quoted = false;
    if (word === null) return;
    this.word = null;
    this.target = null;
    if (target === null) {
      if (word === "[[" && !quoted) throw new Unsure();
      this.cmd.words.push(word);
    } else if (target === "write") {
      if (!word.startsWith("/dev/")) this.cmd.writesTo.push(word);
    } else if (target === "read") {
      this.cmd.stdin = word;
    } else if (target === "text") {
      this.cmd.heredoc = word;
    }
  }

  private endCmd() {
    this.endWord();
    this.target = null;
    if (!isEmpty(this.cmd)) this.line.push(this.cmd);
    this.cmd = empty();
  }

  private endLine() {
    this.endCmd();
    if (this.line.length) this.lines.push(this.line);
    this.line = [];
  }

  private lineBreak() {
    this.endWord();
    if (!this.afterPipe) this.endLine();
    const docs = this.docs;
    this.docs = [];
    for (const { doc, cmd } of docs) {
      const { body, end } = linesTo(this.s, this.i, doc);
      if (!doc.plain) cmd.subs.push(...substitutionsIn(body));
      cmd.heredoc = docText(body.join(""), doc.plain);
      this.i = end;
    }
  }

  /** Reads one character that is no space, or more. `i` is then at the last one. */
  private step(c: string, next: string | undefined) {
    switch (c) {
      case "\\":
        if (next !== undefined && next !== "\n") this.pushQuoted(literal(next));
        this.i += 1;
        return;
      case "'": {
        const end = indexOf(this.s, this.i + 1, "'");
        this.pushQuoted(literal(this.s.slice(this.i + 1, end).join("")));
        this.i = end;
        return;
      }
      case '"': return this.quote();
      case "$":
        if (next === "(" || next === "{") return this.dollar();
        if (next === "'" || next === '"') throw new Unsure();
        return this.sign(next);
      case "`": throw new Unsure();
      case ";": return this.endLine();
      case "&":
        if (next === ">") {
          this.endWord();
          this.i += this.s[this.i + 2] === ">" ? 2 : 1;
          this.target = "write";
          return;
        }
        this.endLine();
        if (next === "&") this.i += 1;
        return;
      case "|":
        if (next === "|") {
          this.endLine();
          this.i += 1;
          return;
        }
        this.endCmd();
        this.afterPipe = true;
        if (next === "&") this.i += 1;
        return;
      case "(": return this.open(next);
      case ")":
        if (this.depth === 0) throw new Unsure();
        this.endCmd();
        this.depth -= 1;
        return;
      case "<": case ">": return this.redirect(c, next);
      default: this.push(c);
    }
  }

  private quote() {
    const s = this.s;
    this.pushQuoted("");
    this.i += 1;
    while (this.i < s.length && s[this.i] !== '"') {
      const c = s[this.i];
      const next = s[this.i + 1];
      if (c === "\\" && next === "\n") {
        this.i += 1;
      } else if (c === "\\" && next !== undefined && '"\\$`'.includes(next)) {
        this.push(literal(next));
        this.i += 1;
      } else if (c === "`") {
        throw new Unsure();
      } else if (c === "$" && (next === "(" || next === "{")) {
        this.dollar();
      } else if (c === "$") {
        this.sign(next);
      } else {
        this.push(c);
      }
      this.i += 1;
    }
  }

  /** A `$` that starts no group. `$$` is a number, so `$$(` starts nothing. */
  private sign(next: string | undefined) {
    this.push(next === "$" ? "$$" : "$");
    if (next === "$") this.i += 1;
  }

  /** `$(cmd)`, `$((1 + 2))` or `${name}`. Its text goes into the word, and a command into the list. */
  private dollar() {
    const from = this.i;
    const end = close(this.s, from);
    if (isCommand(this.s, from)) this.cmd.subs.push(this.s.slice(from + 2, end).join(""));
    this.pushQuoted(this.s.slice(from, end + 1).join(""));
    this.i = end;
  }

  private open(next: string | undefined) {
    const { words, ...rest } = this.cmd;
    const starts = isEmpty({ ...rest, words: [] }) && words.every((w) => KEYWORDS.includes(w));
    if (!starts || (words.length && this.word !== null)) throw new Unsure();
    if (this.word === null && next !== "(") {
      // `then (a)`: the keyword says nothing.
      this.cmd = empty();
      this.depth += 1;
    } else if (this.word !== null && /^[\p{Alphabetic}\p{N}_.:-]+$/u.test(this.word) && !this.quoted && next === ")") {
      // `name() {`
      this.word = null;
      this.i += 1;
    } else {
      throw new Unsure();
    }
  }

  private redirect(c: string, next: string | undefined) {
    if (next === "(" || (c === "<" && next === ">")) throw new Unsure();
    // `2>`: the number is not a word.
    if (!this.quoted && this.word !== null && /^[0-9]+$/.test(this.word)) this.word = null;
    this.endWord();
    if (c === "<" && next === "<") return this.hereDocument();
    let target: Target = c === ">" ? "write" : "read";
    if (c === ">" && (next === ">" || next === "|")) {
      this.i += 1;
    } else if (next === "&") {
      this.i += 1;
      let to = this.i + 1;
      while (this.s[to] === " " || this.s[to] === "\t") to += 1;
      let word = "";
      while (to < this.s.length && !isBlank(this.s[to]) && !";|&()<>".includes(this.s[to])) word += this.s[to++];
      // `>&2`, `>&-` and `>&2-`. But `>&2.log` is a file.
      if (c === "<" || /^([0-9]+-?|-)$/.test(word)) target = "number";
    }
    this.target = target;
  }

  private hereDocument() {
    const s = this.s;
    if (s[this.i + 2] === "<") {
      this.target = "text";
      this.i += 2;
      return;
    }
    const { doc, after } = docStart(s, this.i + 2);
    this.cmd.heredoc = "";
    this.i = after - 1;
    if (this.lastBreakAt >= after) {
      this.docs.push({ doc, cmd: this.cmd });
      return;
    }
    // A command that lost its line breaks: the text goes to the end word.
    const to = lostEnd(s, after, doc.end);
    const body = s.slice(after, to);
    this.cmd.heredoc = docText(body.join(""), doc.plain);
    if (!doc.plain) this.cmd.subs.push(...substitutionsIn(body));
    this.i = (to === after ? to : Math.min(to + Array.from(doc.end).length, s.length)) - 1;
  }
}

/** The shell splits words only at these. A no-break space is a part of a word. */
function isBlank(c: string | undefined): boolean {
  return c === " " || c === "\t" || c === "\n" || c === "\r";
}

/** The last line break that has some text after it, or -1. */
function lastBreak(s: readonly string[]): number {
  let end = s.length - 1;
  while (end >= 0 && isBlank(s[end])) end -= 1;
  return end <= 0 ? -1 : s.lastIndexOf("\n", end - 1);
}

/** The index of `c` from `at` on, or the end. */
function indexOf(s: readonly string[], at: number, c: string): number {
  const found = s.indexOf(c, at);
  return found < 0 ? s.length : found;
}

/** Is `$(cmd)` at `i`, and not `$((1 + 2))` or `${name}`? */
function isCommand(s: readonly string[], i: number): boolean {
  return s[i] === "$" && s[i + 1] === "(" && s[i + 2] !== "(";
}

/**
 * The index of the last character of `$(...)`, `$((...))` or `${...}` at `at`. A text that is cut
 * ends at its end. It does not recurse: `$(` can be very deep.
 */
function close(s: readonly string[], at: number): number {
  if (!isCommand(s, at)) return simpleDollar(s, at);
  // Each open `(`, and `"` for open quotes.
  const open = ["("];
  const lastBreakAt = lastBreak(s);
  let docs: Doc[] = [];
  let i = at + 2;
  for (; i < s.length; i++) {
    const c = s[i];
    const next = s[i + 1];
    const quoted = open[open.length - 1] === '"';
    if (c === "\\" || (c === "$" && next === "$")) {
      i += 1;
    } else if (c === "`") {
      throw new Unsure();
    } else if (isCommand(s, i)) {
      open.push("(");
      i += 1;
    } else if (c === "$" && (next === "(" || next === "{")) {
      i = simpleDollar(s, i);
    } else if (c === '"') {
      if (quoted) open.pop();
      else open.push('"');
    } else if (quoted) {
      continue;
    } else if (c === "$" && (next === "'" || next === '"')) {
      throw new Unsure();
    } else if (c === "'") {
      i = indexOf(s, i + 1, "'");
    } else if (c === "(") {
      if (next === "(") throw new Unsure();
      open.push("(");
    } else if (c === ")") {
      open.pop();
      if (!open.length) return i;
    } else if (startsOther(s, i)) {
      throw new Unsure();
    } else if (c === "<" && next === "<" && s[i + 2] === "<") {
      i += 2;
    } else if (c === "<" && next === "<") {
      const { doc, after } = docStart(s, i + 2);
      if (lastBreakAt >= after) docs.push(doc);
      i = (lastBreakAt >= after ? after : lostEnd(s, after, doc.end)) - 1;
    } else if (c === "\n") {
      for (const d of docs) i = linesTo(s, i, d).end;
      docs = [];
    }
  }
  return s.length;
}

/** A comment or a `case` at `i`: each one can have a `)` that closes nothing. */
function startsOther(s: readonly string[], i: number): boolean {
  const before = s[i - 1];
  if (s[i] === "#") return isBlank(before) || "(;&|".includes(before);
  return s[i] === "c" && s.slice(i, i + 4).join("") === "case" && isBlank(s[i + 4]) && (isBlank(before) || "(;&|".includes(before));
}

const PLAIN = /^[\p{Alphabetic}\p{N}_ :+\-=%#/.,*@^!?~]$/u;

/**
 * The index of the last character of `${name}` or `$((1 + 2))` at `at`. It must have only names,
 * numbers and signs.
 */
function simpleDollar(s: readonly string[], at: number): number {
  if (s[at + 1] === "{") {
    const end = indexOf(s, at, "}");
    if (end < s.length && !s.slice(at + 2, end).every((c) => PLAIN.test(c) || c === "[" || c === "]")) throw new Unsure();
    return end;
  }
  let depth = 0;
  for (let i = at + 1; i < s.length; i++) {
    const c = s[i];
    if (c === "(") {
      depth += 1;
    } else if (c === ")") {
      depth -= 1;
      if (depth > 0) continue;
      if (s[i - 1] !== ")") throw new Unsure();
      return i;
    } else if (c === "$" ? s[i + 1] === "(" : !(depth > 1 && (PLAIN.test(c) || "<>&|".includes(c)))) {
      throw new Unsure();
    }
  }
  return s.length;
}

/** The text that the program gets. With no quotes at the end word, a backslash works as in `"..."`. */
function docText(text: string, plain: boolean): string {
  if (plain) return literal(text);
  return text.replace(/\\([\n\\$`])/g, (_, c: string) => (c === "\n" ? "" : literal(c)));
}

/** The commands of the substitutions in the text of a here-document. */
function substitutionsIn(s: readonly string[]): string[] {
  const out: string[] = [];
  for (let i = 0; i < s.length; i++) {
    if (s[i] === "\\" || (s[i] === "$" && s[i + 1] === "$")) {
      i += 1;
    } else if (s[i] === "`") {
      throw new Unsure();
    } else if (s[i] === "$" && (s[i + 1] === "(" || s[i + 1] === "{")) {
      const end = close(s, i);
      if (isCommand(s, i)) out.push(s.slice(i + 2, end).join(""));
      i = end;
    }
  }
  return out;
}

/**
 * The start of a here-document from `at` on, and the index after its end word. The end word is a
 * name, with or without quotes.
 */
function docStart(s: readonly string[], at: number): { doc: Doc; after: number } {
  let i = at;
  const tabs = s[i] === "-";
  if (tabs) i += 1;
  while (s[i] === " " || s[i] === "\t") i += 1;
  const quote = s[i] === "'" || s[i] === '"' || s[i] === "\\" ? s[i] : null;
  if (quote) i += 1;
  const from = i;
  while (i < s.length && /^[\p{Alphabetic}\p{N}_.-]$/u.test(s[i])) i += 1;
  const end = s.slice(from, i).join("");
  if (quote && quote !== "\\") {
    if (s[i] !== quote) throw new Unsure();
    i += 1;
  }
  const next = s[i];
  if (!end || !(next === undefined || isBlank(next) || ";|&)><".includes(next))) throw new Unsure();
  return { doc: { end, tabs, plain: quote !== null }, after: i };
}

/**
 * Where the end word of a here-document starts in a text that lost its line breaks. With no end
 * word, the text is cut ("..."), or the rest of the line has commands and there is no text.
 */
function lostEnd(s: readonly string[], at: number, end: string): number {
  const word = Array.from(end);
  for (let i = at + 1; i < s.length; i++) {
    if (!isBlank(s[i - 1]) || s[i] !== word[0]) continue;
    const next = s[i + word.length];
    if (word.every((c, n) => s[i + n] === c) && (next === undefined || isBlank(next) || ";&|()<>".includes(next))) return i;
  }
  return s.slice(-3).join("") === "..." ? s.length : at;
}

/**
 * The lines of a here-document. `at` is the line break before its first line. `end` is the line
 * break after its end line.
 */
function linesTo(s: readonly string[], at: number, doc: Doc): { body: string[]; end: number } {
  const from = Math.min(at + 1, s.length);
  let i = from;
  while (i < s.length) {
    const stop = indexOf(s, i, "\n");
    const line = s.slice(i, stop).join("").replace(/\r+$/, "");
    if ((doc.tabs ? line.replace(/^\t+/, "") : line) === doc.end) return { body: s.slice(from, i), end: stop };
    i = stop + 1;
  }
  return { body: s.slice(from), end: s.length };
}
