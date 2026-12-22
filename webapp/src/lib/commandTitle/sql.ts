/** What a database program does: `sqlite3`, `psql` and `mysql`. */
import type { Args } from "./options";
import type { Cmd } from "./shell";
import { name, plain, raw, read, tokens, trim, type Step } from "./steps";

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
function onlyReads(given: string): boolean {
  const text = plain(given);
  // Comments, `$$ text $$` and a second backslash command can hide a statement. `\\'` ends no text in
  // one database and ends it in another one.
  if (/\$[\p{Alphabetic}\p{N}_]*\$|\/\*|--|[`[#]/u.test(text) || /'[^']*\\|"[^"]*\\/.test(text)) return false;
  // A function can write: `writefile('x', 'y')`.
  // `"lo_unlink"(1)`: a name in quotes is a function too.
  const ahead = text.split("(").slice(0, -1).map((p) => p.replace(/\p{White_Space}+$/u, ""));
  const calls = ahead.map((p) => /["']$|[\p{Alphabetic}\p{N}_$.@]*$/u.exec(p)?.[0] ?? "");
  // `app . count(1)` is a function of `app`, and psql puts any text in `:x(1)`. `a::numeric(9, 2)` is a type.
  if (ahead.some((p, i) => /(\.|(^|[^:]):)$/.test(p.slice(0, p.length - calls[i].length).replace(/\p{White_Space}+$/u, "")))) return false;
  if (!calls.every((w) => w === "" || SAFE_CALLS.includes(w.toLowerCase()))) return false;
  // Names and texts in quotes do not count.
  const code = text.replace(/'[^']*('|$)|"[^"]*("|$)/g, " x ");
  const lines = code.split("\n").map(trim);
  // `.tables` and `\d` are statements of one line.
  const own = lines.filter((l) => /^[.\\]/.test(l));
  const sql = lines.filter((l) => !/^[.\\]/.test(l)).join(" ");
  const ownReads = own.every((l) => l.split("\\").length < 3 && (OWN_READS.includes(l.split(/\p{White_Space}/u, 1)[0]) || PSQL_READS.test(l.split(/\p{White_Space}/u, 1)[0])));
  // `select 1 \\! touch x`: a backslash in a statement starts a command.
  return ownReads && !sql.includes("\\") && sql.split(";").every(statementReads);
}

/** The words before a `(` that only read: functions, and words of SQL. */
const SAFE_CALLS = [
  "count", "sum", "min", "max", "avg", "total", "length", "substr", "substring", "lower", "upper", "trim", "coalesce",
  "ifnull", "nullif", "round", "abs", "date", "datetime", "time", "strftime", "julianday", "now", "json_extract", "json_each",
  "json_array_length", "printf", "format", "group_concat", "string_agg", "cast", "typeof", "instr", "replace", "hex",
  "row_number", "rank", "in", "values", "exists", "over", "distinct", "and", "or", "not", "where", "from", "select", "as",
  "on", "by", "having", "join", "union", "all", "then", "when", "else", "like", "between", "is", "limit", "table_info",
  "table_xinfo", "index_list", "index_info", "foreign_key_list", "integrity_check", "quick_check", "table_list", "using",
  "char_length", "extract",
];

const CHANGES = ["insert", "update", "delete", "merge", "into", "drop", "create", "alter", "truncate", "call"];
/** The pragmas that give a value when they stand alone. Others, such as `optimize`, do work. */
const VALUES = [
  "user_version", "schema_version", "journal_mode", "page_count", "page_size", "freelist_count", "foreign_keys", "encoding",
  "database_list", "compile_options", "table_list", "integrity_check", "quick_check", "foreign_key_check", "synchronous",
  "cache_size", "auto_vacuum", "application_id", "data_version", "function_list", "collation_list", "pragma_list",
  "module_list",
];
const PRAGMAS = [
  "table_info", "table_xinfo", "table_list", "index_list", "index_info", "foreign_key_list", "integrity_check", "quick_check",
];

function statementReads(sql: string): boolean {
  const words = tokens(sql);
  if (!words.length) return true;
  if (words[0] === "pragma") {
    if (sql.includes("=")) return false;
    return sql.includes("(") ? PRAGMAS.includes(words[1]) : words.length === 2 && VALUES.includes(words[1]);
  }
  return ["select", "with", "explain", "values", "show", "describe", "desc"].includes(words[0])
    && !words.some((w) => CHANGES.includes(w));
}
