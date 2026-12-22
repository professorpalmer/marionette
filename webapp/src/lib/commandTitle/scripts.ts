/** Can the text of a `sed` or `awk` program write a file or start a program? */
import { isSpace } from "./steps";

const DIGIT = /^[0-9]$/;
const WORD = /^[A-Za-z0-9_]$/;

/**
 * Can this `sed` text write a file or run a program? It reads the commands one by one, and each
 * thing that it does not know is a yes. So a yes can be wrong, a no cannot.
 */
export function sedWrites(code: string): boolean {
  const c = withoutVariables(code);
  const lineEnd = (from: number) => {
    const end = c.indexOf("\n", from);
    return end < 0 ? c.length : end;
  };
  const skip = (from: number, test: (x: string) => boolean) => {
    let i = from;
    while (i < c.length && test(c[i])) i += 1;
    return i;
  };
  // A command ends here.
  const ends = (i: number) => i >= c.length || ";}\n#".includes(c[i]);
  let i = 0;
  for (;;) {
    i = address(c, skip(i, (x) => isSpace(x) || ";{}".includes(x)));
    if (i >= c.length) return false;
    const command = c[i];
    i += 1;
    if (";{}".includes(command)) continue;
    if ("=dDgGhHnNpPxzFlqQ".includes(command)) {
      i = skip(i, (x) => DIGIT.test(x) || x === " " || x === "\t");
      if (!ends(i)) return true;
    } else if (command === "s" || command === "y") {
      if (i >= c.length) return true;
      i = afterPart(c, afterPart(c, i + 1, c[i]), c[i]);
      i = skip(i, (x) => DIGIT.test(x) || "gpiImM \t".includes(x));
      if (!ends(i)) return true;
    } else if ("aic".includes(command)) {
      i = lineEnd(i);
      // A line that ends with a backslash goes on.
      while (i < c.length && c[i - 1] === "\\") i = lineEnd(i + 1);
    } else if ("rR#".includes(command)) {
      i = lineEnd(i);
    } else if (":btT".includes(command)) {
      i = skip(i, (x) => !";}\n".includes(x));
    } else {
      return true;
    }
  }
}

/** The index after an address: `3`, `$`, `/a/I`, `\\,a,`, `1,/b/`, `0~3`, `2,+4`, then `!`. */
function address(c: readonly string[], from: number): number {
  let i = from;
  while (i < c.length) {
    const x = c[i];
    if (DIGIT.test(x) || isSpace(x) || "$,+~!".includes(x)) i += 1;
    else if (x === "/") i = afterPart(c, i + 1, "/");
    else if (x === "\\" && i + 1 < c.length) i = afterPart(c, i + 2, c[i + 1]);
    else if ((x === "I" || x === "M") && c[i - 1] === "/") i += 1;
    else break;
  }
  return i;
}

/** The index after the next `end` from `from` on. A backslash hides one character. */
function afterPart(c: readonly string[], from: number, end: string): number {
  let i = from;
  while (i < c.length && c[i] !== end) i += c[i] === "\\" ? 2 : 1;
  return Math.min(i + 1, c.length);
}

/**
 * The text with `1` for `${name}` and `$name`. A name that starts with a letter of a command that
 * writes stays: `$w out` is such a command.
 */
function withoutVariables(code: string): string[] {
  const c = Array.from(code);
  const out: string[] = [];
  let i = 0;
  while (i < c.length) {
    const next = c[i + 1] ?? "";
    if (c[i] === "$" && next === "{" && c.includes("}", i)) {
      i = afterPart(c, i, "}");
      out.push("1");
    } else if (c[i] === "$" && WORD.test(next) && !"wWse".includes(next) && WORD.test(c[i + 2] ?? "")) {
      i += 1;
      while (i < c.length && WORD.test(c[i])) i += 1;
      out.push("1");
    } else {
      out.push(c[i]);
      i += 1;
    }
  }
  return out;
}

/** Can this `awk` text write a file or start a program? A yes can be wrong, a no cannot. */
export function awkWrites(code: string): boolean {
  // The code with no spaces and with `"` for each text in quotes. A `"` in a regular expression
  // starts no text, so then the texts stay.
  const c = Array.from(code).filter((x) => !isSpace(x));
  const tight = c.join("");
  const texts = !['/"', '^"', '["', '\\"/', '|"/', '("', '"/'].some((p) => tight.includes(p));
  let bare = "";
  for (let i = 0; i < c.length; i++) {
    bare += c[i];
    if (!texts || c[i] !== '"') continue;
    i += 1;
    while (i < c.length && c[i] !== '"') i += c[i] === "\\" ? 2 : 1;
  }
  const at = bare.indexOf("print");
  const prints = at < 0 ? "" : bare.slice(at).split("||").join("");
  return ["system(", '|"', "|&", "|getline"].some((w) => bare.includes(w)) || /[>|]/.test(prints);
}
