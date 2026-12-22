/**
 * Splits a shell line into pipelines of simple commands. It reads only what a title needs: quotes,
 * escapes, substitutions, comments, redirections and here-documents. It runs nothing.
 */
import { isSpace, trimEndOf, trimStartOf } from "./steps";

/** One simple command. */
export type Cmd = {
  words: string[];
  /** The text of its here-document or here-string. */
  heredoc: string | null;
  /** The file that `<` reads. */
  stdin: string | null;
  /** The files that `>` and `>>` write, except devices. */
  writesTo: string[];
  /** The commands in `$(...)`, backticks, `<(...)` and `>(...)`. */
  subs: string[];
};

/** What the next word is, after a redirection. `number` is the 1 in `2>&1`. */
type Target = "write" | "read" | "text" | "number";

/** A here-document that starts after the end of the line. */
type Doc = {
  end: string;
  /** `<<-`: tabs before the end word are fine. */
  tabs: boolean;
  /** The end word has quotes: the text has no substitutions. */
  plain: boolean;
  /** The command that reads it. */
  cmd: Cmd;
};

const SPACE_ESCAPES = "ntr";

function empty(): Cmd {
  return { words: [], heredoc: null, stdin: null, writesTo: [], subs: [] };
}

function isEmpty(c: Cmd): boolean {
  return !c.words.length && c.heredoc === null && c.stdin === null && !c.writesTo.length && !c.subs.length;
}

/** The pipelines of `text`, in order. */
export function pipelines(text: string): Cmd[][] {
  return new Shell(text).run();
}

class Shell {
  private readonly s: string[];
  private readonly lastBreak: number;
  private i = 0;
  private readonly lines: Cmd[][] = [];
  private line: Cmd[] = [];
  private cmd = empty();
  private word: string | null = null;
  private target: Target | null = null;
  /** Open `(`. */
  private depth = 0;
  /** A `case` came: a `)` with no `(` ends a pattern. */
  private inCase = false;
  private docs: Doc[] = [];

  constructor(text: string) {
    this.s = Array.from(text);
    this.lastBreak = this.s.lastIndexOf("\n");
  }

  run(): Cmd[][] {
    while (this.i < this.s.length) {
      this.step(this.s[this.i], this.s[this.i + 1]);
      this.i += 1;
    }
    this.endLine();
    return this.lines;
  }

  private push(text: string) {
    this.word = (this.word ?? "") + text;
  }

  private endWord() {
    const w = this.word;
    if (w === null) return;
    const target = this.target;
    this.word = null;
    this.target = null;
    if (target === null) {
      if (w === "case" && !this.cmd.words.length) this.inCase = true;
      this.cmd.words.push(w);
    } else if (target === "write") {
      if (!w.startsWith("/dev/")) this.cmd.writesTo.push(w);
    } else if (target === "read") {
      this.cmd.stdin = w;
    } else if (target === "text") {
      this.cmd.heredoc = w;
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

  /** Drops the words that are no command (`name()`, a pattern of `case`). Their substitutions stay. */
  private dropWords() {
    const subs = [...this.cmd.subs, ...this.line.flatMap((c) => c.subs)];
    this.word = null;
    this.target = null;
    this.line = [];
    this.cmd = { ...empty(), subs };
  }

  /** Reads one character, or more. `i` is then at the last one. */
  private step(c: string, next: string | undefined) {
    const s = this.s;
    switch (c) {
      case "\\":
        if (next !== undefined && next !== "\n") this.push(next);
        this.i += 1;
        return;
      case "'": {
        const end = indexOf(s, this.i + 1, "'");
        this.push(s.slice(this.i + 1, end).join(""));
        this.i = end;
        return;
      }
      case "$":
        if (next === "'") this.ansiQuote();
        else if (next === "(") this.substitution();
        else if (next !== '"') this.push(c);
        return;
      case '"': return this.quote();
      case "`": return this.substitution();
      case "#":
        if (this.word !== null) return this.push(c);
        // The line break ends the command, so it stays.
        this.i = indexOf(s, this.i, "\n") - 1;
        return;
      case "\n": return this.lineBreak();
      case ";": return this.endLine();
      case "&": return this.and(next);
      case "|":
        if (next === "|") {
          this.endLine();
          this.i += 1;
        } else {
          this.endCmd();
          if (next === "&") this.i += 1;
        }
        return;
      case "(": return this.open(next);
      case ")":
        if (this.depth === 0 && this.inCase) return this.dropWords();
        this.endLine();
        this.depth = Math.max(0, this.depth - 1);
        return;
      case "<": case ">":
        if (next === "(") this.substitution();
        else if (c === "<" && next === "<") this.hereDocument();
        else this.redirect(c, next);
        return;
      default:
        if (isSpace(c)) this.space();
        else this.push(c);
    }
  }

  /** `$'a\nb'` */
  private ansiQuote() {
    const s = this.s;
    this.push("");
    this.i += 2;
    while (this.i < s.length && s[this.i] !== "'") {
      if (s[this.i] === "\\" && this.i + 1 < s.length) {
        this.i += 1;
        this.push(SPACE_ESCAPES.includes(s[this.i]) ? " " : s[this.i]);
      } else {
        this.push(s[this.i]);
      }
      this.i += 1;
    }
  }

  private quote() {
    const s = this.s;
    this.push("");
    this.i += 1;
    while (this.i < s.length && s[this.i] !== '"') {
      const c = s[this.i];
      const next = s[this.i + 1];
      if (c === "\\" && next !== undefined && '"\\$`'.includes(next)) {
        this.push(next);
        this.i += 1;
      } else if (c === "`" || (c === "$" && next === "(")) {
        this.substitution();
      } else {
        this.push(c);
      }
      this.i += 1;
    }
  }

  /** `$(`, `<(`, `>(` or a backtick. Its text goes into the word and its command into the list. */
  private substitution() {
    const from = this.i;
    const { inner, end } = substitutionAt(this.s, from);
    if (inner !== null) this.cmd.subs.push(inner);
    // The program sees a device for `<(...)`.
    const device = this.s[from] === "<" || this.s[from] === ">";
    this.push(device ? "/dev/fd" : this.s.slice(from, end + 1).join(""));
    this.i = end;
  }

  private lineBreak() {
    this.endLine();
    const docs = this.docs;
    this.docs = [];
    for (const d of docs) {
      const { from, to, end } = skipDoc(this.s, this.i, d.end, d.tabs);
      const body = this.s.slice(from, to);
      if (!d.plain) d.cmd.subs.push(...substitutionsIn(body));
      d.cmd.heredoc = body.join("");
      this.i = end;
    }
  }

  private and(next: string | undefined) {
    if (next === ">") {
      this.endWord();
      this.i += this.s[this.i + 2] === ">" ? 2 : 1;
      this.target = "write";
      return;
    }
    this.endLine();
    if (next === "&") this.i += 1;
  }

  private open(next: string | undefined) {
    const s = this.s;
    if (next === "(" && this.word === null) {
      // `((a > b))` has numbers, no commands.
      const end = close(s, this.i);
      if (end < s.length && s[end - 1] === ")") {
        this.i = end;
        return;
      }
    }
    if (this.word?.endsWith("=")) {
      // `list=(a b)`
      const end = close(s, this.i);
      this.cmd.subs.push(...substitutionsIn(s.slice(this.i + 1, end)));
      this.push(s.slice(this.i, end).join(""));
      this.i = end;
      return;
    }
    let after = this.i + 1;
    while (isSpace(s[after])) after += 1;
    if (s[after] === ")") {
      // `name() {`
      this.i = after;
      return this.dropWords();
    }
    this.endLine();
    this.depth += 1;
  }

  /** `2>`: the number is not a word. */
  private dropNumber() {
    if (this.word !== null && /^[0-9]+$/.test(this.word)) this.word = null;
  }

  private hereDocument() {
    const s = this.s;
    this.dropNumber();
    this.endWord();
    if (s[this.i + 2] === "<") {
      this.i += 2;
      this.target = "text";
      return;
    }
    const { end, tabs, plain, after } = endWordAt(s, this.i + 2);
    this.cmd.heredoc = "";
    this.i = after - 1;
    if (!end) return;
    if (this.lastBreak >= after) {
      this.docs.push({ end, tabs, plain, cmd: this.cmd });
      return;
    }
    // A command that lost its line breaks: the text goes to the end word.
    const to = lostEnd(s, after, end);
    const body = s.slice(after, to);
    this.cmd.heredoc = body.join("");
    if (!plain) this.cmd.subs.push(...substitutionsIn(body));
    this.i = (to === after ? to : Math.min(to + Array.from(end).length, s.length)) - 1;
  }

  private redirect(c: string, next: string | undefined) {
    this.dropNumber();
    this.endWord();
    let target: Target = c === ">" ? "write" : "read";
    if (next === ">") {
      target = "write";
      this.i += 1;
    } else if (next === "|" && c === ">") {
      this.i += 1;
    } else if (next === "&") {
      this.i += 1;
      if (c === "<" || /^[0-9-]$/.test(this.s[this.i + 1] ?? "")) target = "number";
    }
    this.target = target;
  }

  private space() {
    this.endWord();
    if (this.cmd.words[this.cmd.words.length - 1] !== "[[") return;
    // `[[ a > b && c ]]` is one test.
    const s = this.s;
    for (let j = this.i; j < s.length - 2 && s[j] !== "\n"; j++) {
      if (isSpace(s[j]) && s[j + 1] === "]" && s[j + 2] === "]") {
        this.cmd.subs.push(...substitutionsIn(s.slice(this.i, j)));
        this.i = j + 2;
        return;
      }
    }
  }
}

/** The index of `c` from `at` on, or the end. */
function indexOf(s: readonly string[], at: number, c: string): number {
  const found = s.indexOf(c, at);
  return found < 0 ? s.length : found;
}

/**
 * The command of the substitution at `i`, and the index of its last character. No command for
 * arithmetic.
 */
function substitutionAt(s: readonly string[], i: number): { inner: string | null; end: number } {
  if (s[i] === "`") {
    let end = i + 1;
    while (end < s.length && s[end] !== "`") end += s[end] === "\\" ? 2 : 1;
    end = Math.min(end, s.length);
    return { inner: s.slice(i + 1, end).join(""), end };
  }
  const end = close(s, i + 1);
  const numbers = s[i] === "$" && s[i + 2] === "(" && s[end - 1] === ")";
  return { inner: numbers ? null : s.slice(i + 2, end).join(""), end };
}

/** The commands of the substitutions in a text with no quotes, such as a here-document. */
function substitutionsIn(s: readonly string[]): string[] {
  const out: string[] = [];
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (c === "\\") {
      i += 1;
    } else if (c === "`" || ((c === "$" || c === "<" || c === ">") && s[i + 1] === "(")) {
      const { inner, end } = substitutionAt(s, i);
      if (inner !== null) out.push(inner);
      i = end;
    }
  }
  return out;
}

/**
 * The index of the `)` that closes the `(` at `at`, or the end. It knows quotes and
 * here-documents, and it does not recurse: `$(` can be very deep.
 */
function close(s: readonly string[], at: number): number {
  const end = closeWith(s, at, true);
  // The end: perhaps a word `case` starts no `case` command.
  return end === s.length ? closeWith(s, at, false) : end;
}

/** `cases`: a `)` in a `case` command ends a pattern. */
function closeWith(s: readonly string[], at: number, cases: boolean): number {
  const open: Array<"paren" | "case" | "numbers" | "quote"> = [];
  const lastBreak = s.lastIndexOf("\n");
  let docs: Array<{ end: string; tabs: boolean }> = [];
  for (let i = at; i < s.length; i++) {
    const c = s[i];
    const top = open[open.length - 1];
    const plain = top === "paren" || top === "case";
    if (c === "\\") {
      i += 1;
    } else if (c === '"') {
      if (top === "quote") open.pop();
      else if (plain) open.push("quote");
    } else if (c === "(") {
      if (top === "quote" && s[i - 1] !== "$") continue;
      const starts = s[i + 1] === "(" && (i === at || s[i - 1] === "$");
      open.push(top === "numbers" || starts ? "numbers" : "paren");
    } else if (c === "c" && cases && plain && startsCommand(s, i, "case")) {
      open.push("case");
    } else if (c === "e" && top === "case" && startsCommand(s, i, "esac")) {
      open.pop();
    } else if (c === ")") {
      if (top === "quote" || top === "case") continue;
      open.pop();
      if (!open.length) return i;
    } else if (c === "'" && plain) {
      i = indexOf(s, i + 1, "'");
    } else if (c === "<" && s[i + 1] === "<" && plain) {
      if (s[i + 2] === "<") {
        i += 2;
        continue;
      }
      const { end, tabs, after } = endWordAt(s, i + 2);
      i = after - 1;
      if (!end) continue;
      if (lastBreak >= after) docs.push({ end, tabs });
      else i = lostEnd(s, after, end) - 1;
    } else if (c === "\n" && top !== "quote") {
      for (const d of docs) i = skipDoc(s, i, d.end, d.tabs).end;
      docs = [];
    }
  }
  return s.length;
}

/** Is the keyword `word` at `i`, where a command can start? */
function startsCommand(s: readonly string[], i: number, word: string): boolean {
  const next = s[i + word.length];
  if (s.slice(i, i + word.length).join("") !== word) return false;
  if (next !== undefined && !isSpace(next) && !";)&|".includes(next)) return false;
  let b = i - 1;
  while (s[b] === " " || s[b] === "\t") b -= 1;
  if (b < 0 || "();|&\n{`".includes(s[b])) return true;
  let from = b;
  while (from > 0 && !isSpace(s[from - 1]) && !";(".includes(s[from - 1])) from -= 1;
  return b + 1 < i && ["do", "then", "else"].includes(s.slice(from, b + 1).join(""));
}

/** The end word of a here-document from `i` on. `after` is the index after it. */
function endWordAt(s: readonly string[], i: number): { end: string; tabs: boolean; plain: boolean; after: number } {
  const tabs = s[i] === "-";
  if (tabs) i += 1;
  while (s[i] === " " || s[i] === "\t") i += 1;
  let end = "";
  let plain = false;
  while (i < s.length) {
    const c = s[i];
    if (c === "'" || c === '"') {
      plain = true;
      const to = indexOf(s, i + 1, c);
      end += s.slice(i + 1, to).join("");
      i = to;
    } else if (c === "\\") {
      plain = true;
    } else if (isSpace(c) || ";|&()><".includes(c)) {
      break;
    } else {
      end += c;
    }
    i += 1;
  }
  return { end, tabs, plain, after: Math.min(i, s.length) };
}

/**
 * Where the end word of a here-document starts in a text that lost its line breaks. With no end
 * word, the text is cut ("..."), or the rest of the line has commands and there is no text.
 */
function lostEnd(s: readonly string[], at: number, end: string): number {
  const word = Array.from(end);
  for (let i = at + 1; i < s.length; i++) {
    if (!isSpace(s[i - 1]) || s[i] !== word[0]) continue;
    const next = s[i + word.length];
    if (word.every((c, n) => s[i + n] === c) && (next === undefined || isSpace(next) || ";&|)".includes(next))) return i;
  }
  return s.slice(-3).join("") === "..." ? s.length : at;
}

/**
 * The lines of a here-document. `at` is the line break before its first line. `end` is the line
 * break after its end line.
 */
function skipDoc(s: readonly string[], at: number, end: string, tabs: boolean): { from: number; to: number; end: number } {
  const from = Math.min(at + 1, s.length);
  let i = from;
  while (i < s.length) {
    const stop = indexOf(s, i, "\n");
    const line = trimEndOf(s.slice(i, stop).join(""), "\r");
    if ((tabs ? trimStartOf(line, "\t") : line) === end) return { from, to: i, end: stop };
    i = stop + 1;
  }
  return { from, to: s.length, end: s.length };
}
