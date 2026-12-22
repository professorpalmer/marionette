/** What a database program does: `sqlite3`, `psql` and `mysql`. */
import type { Args } from "./options";
import type { Cmd } from "./shell";
import { name, raw, read, tokens, type Step } from "./steps";

/** The options of `sqlite3` that take the next word. */
const TAKES = ["separator", "nullvalue", "newline", "maxsize", "mmap", "vfs", "heap", "escape"];

/** A database program. Each statement must start with a word that reads. */
export function database(prog: string, args: readonly string[], a: Args, cmd: Cmd, piped: boolean): Step {
  let file: string | undefined;
  const texts: string[] = [];
  if (prog === "sqlite3") {
    // The first word is the file, the next ones are statements.
    const words: string[] = [];
    for (let i = 0; i < args.length; i++) {
      const option = args[i].replace(/^-+/, "");
      if (args[i] === "-cmd" || args[i] === "--cmd") {
        i += 1;
        if (args[i] !== undefined) texts.push(args[i]);
      } else if (!args[i].startsWith("-")) {
        words.push(args[i]);
      } else if (args[i].includes("init") || option.startsWith("A")) {
        return raw(prog, args);
      } else if (TAKES.includes(option)) {
        i += 1;
      }
    }
    file = words[0];
    texts.push(...words.slice(1));
  } else {
    if (!a.sure || a.has("-f", "--file")) return raw(prog, args);
    if (prog === "psql" && a.has("-l", "--list")) return read("read", "Queried", "Querying", "a database");
    texts.push(...a.values("-c", "--command", "-e", "--execute"));
  }
  if (cmd.heredoc !== null) texts.push(cmd.heredoc);
  if (piped || cmd.stdin !== null || !texts.length || !texts.every(onlyReads)) return raw(prog, args);
  return read("read", "Queried", "Querying", file === undefined ? "a database" : name(file));
}

const OWN_READS = [
  ".tables", ".schema", ".indexes", ".indices", ".databases", ".dbinfo", ".show", ".headers", ".header", ".mode",
  ".width", ".help", ".timeout", ".print", ".dump", ".fullschema", ".separator", ".nullvalue", ".stats", ".timer",
  ".eqp", ".quit", ".exit", ".echo", ".bail",
];

/** `\\d` and `\\dt+`. But `\\lo_unlink` deletes. */
const PSQL_READS = /^\\(d[A-Za-z+]*|l\+?|x|q|t|a|z|timing|pset|conninfo)$/;

/** Does each statement of the text only read? A no can be wrong, a yes cannot. */
function onlyReads(text: string): boolean {
  // Names and texts in quotes do not count, and neither does a comment.
  const code = text.replace(/'[^']*('|$)|"[^"]*("|$)|--[^\n]*(\n|$)|\/\*[^]*?(\*\/|$)/g, (m) =>
    m.startsWith("--") ? "\n" : m.startsWith("/*") ? " " : " x ");
  const lines = code.split("\n").map((l) => l.trim());
  // `.tables` and `\d` are statements of one line.
  const own = lines.filter((l) => /^[.\\]/.test(l));
  const sql = lines.filter((l) => !/^[.\\]/.test(l)).join(" ");
  const ownReads = own.every((l) => OWN_READS.includes(l.split(/\s/, 1)[0]) || PSQL_READS.test(l.split(/\s/, 1)[0]));
  return ownReads && sql.split(";").every(statementReads);
}

const CHANGES = ["insert", "update", "delete", "merge", "into", "drop", "create", "alter", "truncate", "call"];
const PRAGMAS = [
  "table_info", "table_xinfo", "table_list", "index_list", "index_info", "foreign_key_list", "integrity_check", "quick_check",
];

function statementReads(sql: string): boolean {
  const words = tokens(sql);
  if (!words.length) return true;
  if (words[0] === "pragma") return !sql.includes("=") && (!sql.includes("(") || PRAGMAS.includes(words[1]));
  return ["select", "with", "explain", "values", "show", "describe", "desc"].includes(words[0])
    && !words.some((w) => CHANGES.includes(w));
}
