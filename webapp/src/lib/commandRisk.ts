/**
 * Risk of a one-click Run of a transcript command. A "write" command needs a
 * confirm.
 *
 * Only a short list runs at once: programs that read, and test runs. Any other
 * program, and any shell text that this check does not read (`$`, a backslash,
 * a comment, a redirect to a file), needs a confirm. So a mistake here costs a
 * click and not a file.
 *
 * The native client has the same list and examples in `mn/risk.rs`.
 */
export type CommandRisk = "read" | "write";

/** Programs with no option that writes a file or starts a program. */
const READERS = new Set([
  "ls", "cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "cd", "pwd", "echo", "which", "whoami",
  "uname", "df", "du", "ps", "stat", "cut", "tr", "jq",
]);
const GIT_READS = new Set(["status", "diff", "log", "show", "blame", "rev-parse", "ls-files", "describe", "shortlog"]);
/** Options of a test run that only choose the tests or the output. */
const TEST_OPTIONS = new Set(["-q", "-v", "-vv", "-x", "-s", "-k", "-m"]);

/** Marks that this check does not read. `!` runs an old command in a terminal. */
const UNREAD = "$`\\#(){}!<";

/** The words of each simple command, without quotes. Null for text that this check does not read. */
function simpleCommands(command: string): string[][] | null {
  // A control character is a key press in a terminal. PowerShell reads a curly quote as a quote.
  // eslint-disable-next-line no-control-regex
  if (/[\x00-\x09\x0b-\x1f\x7f‘-„]/.test(command)) return null;
  let text = "";
  for (let i = 0; i < command.length; i++) {
    const c = command[i];
    if (c === "'" || c === '"') {
      const end = command.indexOf(c, i + 1);
      const inside = command.slice(i + 1, end);
      if (end < 0 || (c === '"' && [...inside].some((x) => UNREAD.includes(x)))) return null;
      // A quoted space or `;` is a plain part of its word.
      text += inside.replace(/[\s;&|]/g, "_");
      i = end;
    } else if (c === ">") {
      const quiet = /^(?:&\d|\s*\/dev\/null)(?![^\s;&|])/.exec(command.slice(i + 1));
      if (!quiet) return null;
      // The number of `2>` is a word of its own. `ls1>` is the program `ls1`.
      const fd = /(^|[\s;&|])\d$|&$/.test(command.slice(0, i));
      text = `${fd ? text.slice(0, -1) : text} `;
      i += quiet[0].length;
    } else if (UNREAD.includes(c)) {
      return null;
    } else {
      text += c;
    }
  }
  return text.split(/[;&|\n]/).map((part) => part.split(" ").filter(Boolean)).filter((words) => words.length > 0);
}

function onlyReads(words: readonly string[]): boolean {
  const [program, ...args] = words;
  if (READERS.has(program)) return true;
  switch (program) {
    // `-v name[...]`: bash runs the code in the brackets.
    case "printf": return !args[0]?.startsWith("-v");
    // `-o file`, and a program that packs the parts.
    case "sort": return !args.some((w) => /^-([a-zA-Z]*[oT]|-[oc])/.test(w));
    case "rg": return !args.some((w) => /^--(pre|hostname)/.test(w));
    case "find": return !args.some((w) => /^-(delete|exec|ok|fprint|fls)/.test(w));
    // An option before the subcommand can name another program.
    case "git": return GIT_READS.has(args[0]) && !args.some((w) => /^(-O|--(ou|op|ext|textconv))/.test(w));
    case "npm": case "pnpm": case "yarn": return args[0] === "test" && testArgs(args.slice(1));
    case "pytest": return testArgs(args);
    case "python": case "python3": return args[0] === "-m" && args[1] === "pytest" && testArgs(args.slice(2));
    case "cargo": case "go": return args[0] === "test" && testArgs(args.slice(1));
    default: return false;
  }
}

function testArgs(args: readonly string[]): boolean {
  return args.every((w) => !w.startsWith("-") || TEST_OPTIONS.has(w));
}

export function commandRisk(command: string): CommandRisk {
  return simpleCommands(String(command || ""))?.every(onlyReads) ? "read" : "write";
}
