/**
 * A short human title for a shell command: `rg -n foo src | head` is "Searched src for “foo”".
 *
 * The title comes from the command only, with a fixed table of programs. No model writes it, so it
 * is there at once and says the same thing each time. The app keeps the full command one step away.
 *
 * The rules:
 *
 * - A step that changes something (delete, push, stop, install, write) always shows in the title.
 *   A step that only reads can go into "+2 steps".
 * - Helpers say nothing: `cd`, `echo`, `date`, `head`, `sort`, `2>/dev/null`.
 * - A program that the table does not know gives "Ran <program>". The title never guesses.
 *
 * The native client has the same rules. `commandTitle.vectors.json` holds the examples that the
 * two clients share. Change the rules and the examples in both.
 */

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

export type CommandTitle = {
  /** What the first step does, for an icon. */
  kind: CommandKind;
  /** The first word or words: "Searched", or "Searching" while it runs. */
  verb: string;
  /** The rest: "src for “foo”, read lib.rs +2 steps". It can be empty. */
  rest: string;
};

export type ToolTitle = { past: string; now: string; object: string };

/** One thing that the command does. */
type Step = {
  kind: CommandKind;
  past: string;
  now: string;
  object: string;
  /** It changes files, processes, packages or a remote. */
  writes: boolean;
};

/** One simple command. */
type Cmd = {
  words: string[];
  /** It reads a here-document or a here-string. */
  heredoc: boolean;
  /** The file that `>` or `>>` writes, except `/dev/null` and other devices. */
  writesTo: string | null;
};

type Program = { prog: string; args: string[] };

/** How many steps a title names, when no more of them change something. */
const SHOWN = 2;
/** The longest object that shows in full. */
const LONG = 34;
/** `xargs xargs ...` and `uv run uv run ...` stop here. No real command goes this deep. */
const MAX_WRAPPERS = 8;

/** The whole title on one line. */
export function commandTitleText(title: CommandTitle): string {
  return title.rest ? `${title.verb} ${title.rest}` : title.verb;
}

/** How a tool other than a command reads. Null for a tool that the app names by its own words. */
export function toolTitle(name: string): ToolTitle | null {
  const t = (past: string, now: string, object: string): ToolTitle => ({ past, now, object });
  switch (name) {
    case "query_wiki": case "search_wiki": return t("Asked", "Asking", "the wiki");
    case "search_tools": return t("Looked for", "Looking for", "a tool");
    case "run_ipython": return t("Ran", "Running", "some Python");
    case "view_image": return t("Looked at", "Looking at", "an image");
    case "wait": return t("Waited", "Waiting", "for work to finish");
    case "read_output": case "read_tool_output": return t("Read", "Reading", "the output");
    case "browser": case "browser_use": return t("Used", "Using", "the browser");
    case "computer": case "computer_use": return t("Used", "Using", "the computer");
    case "manage_mcp": return t("Changed", "Changing", "MCP servers");
    case "call_mcp": return t("Used", "Using", "an MCP tool");
    case "memory": return t("Used", "Using", "memory");
    case "codegraph_search": case "codegraph_context": case "codegraph_affected": case "codegraph":
      return t("Searched", "Searching", "the code graph");
    case "open_project": return t("Opened", "Opening", "a project");
    case "todo": case "todowrite": return t("Updated", "Updating", "the plan");
    case "run_swarm": return t("Ran", "Running", "a swarm");
    case "run_parallel": return t("Ran", "Running", "workers");
    case "run_implement": return t("Ran", "Running", "a build worker");
    case "run_flow": case "flow_control": return t("Ran", "Running", "a flow");
    default: return null;
  }
}

/**
 * The title of `command`. `running` picks "Searching" over "Searched". Null when the command has
 * no words.
 */
export function commandTitle(command: string, running: boolean): CommandTitle | null {
  // The goal of `run_command_batch`: "command batch (4 commands)".
  const whole = trim(command);
  const batch = "command batch (";
  if (whole.startsWith(batch) && whole.endsWith(")")) {
    return { kind: "script", verb: running ? "Running" : "Ran", rest: whole.slice(batch.length, -1) };
  }
  const lines = pipelines(command);
  const found: Step[] = [];
  const seen = new Set<string>();
  for (const line of lines) {
    for (const step of pipelineSteps(line)) {
      const key = JSON.stringify([step.kind, step.past, step.now, step.object, step.writes]);
      if (seen.has(key)) continue;
      seen.add(key);
      found.push(step);
    }
  }
  // A pause says nothing beside real work.
  const work = found.filter((s) => s.kind !== "wait");
  const steps = work.length ? work : found;
  if (!steps.length) {
    const helper = onlyHelpers(lines);
    if (!helper) return null;
    steps.push(helper);
  }
  // Each step that writes shows. The first reads fill the places that are left.
  let room = Math.max(0, SHOWN - steps.filter((s) => s.writes).length);
  const shown = steps.filter((s) => {
    if (s.writes) return true;
    if (room === 0) return false;
    room -= 1;
    return true;
  });
  const first = shown[0];
  if (!first) return null;
  const word = (s: Step) => (running ? s.now : s.past);
  let rest = first.object;
  for (let i = 1; i < shown.length; i++) {
    const before = shown[i - 1];
    const s = shown[i];
    rest += ", ";
    // "Read a.rs, b.rs": the same verb shows once.
    const again = before.past === s.past && before.object !== "" && s.object !== "";
    if (!again) rest += lowerFirst(word(s)) + (s.object ? " " : "");
    rest += s.object;
  }
  const hidden = steps.length - shown.length;
  if (hidden === 1) rest += " +1 step";
  else if (hidden > 1) rest += ` +${hidden} steps`;
  while (rest.startsWith(", ")) rest = rest.slice(2);
  return { kind: first.kind, verb: word(first), rest: trim(rest) };
}

// ---- text ------------------------------------------------------------------

// `\s` and `trim()` do not agree with the native client on U+0085 and U+FEFF.
const SPACE = /\p{White_Space}/u;
const NOT_SPACE = /\P{White_Space}+/gu;
const DIGITS = /^[0-9]*$/;
const ALPHANUMERIC = /^[\p{Alphabetic}\p{N}]+$/u;
const PROGRAM_NAME = /^[\p{Alphabetic}\p{N}][\p{Alphabetic}\p{N}\-_.+]*$/u;

function trim(s: string): string {
  let from = 0;
  let to = s.length;
  while (from < to && SPACE.test(s[from])) from += 1;
  while (to > from && SPACE.test(s[to - 1])) to -= 1;
  return s.slice(from, to);
}

function trimEndOf(s: string, end: string): string {
  let to = s.length;
  while (to >= end.length && s.startsWith(end, to - end.length)) to -= end.length;
  return s.slice(0, to);
}

function trimStartOf(s: string, start: string): string {
  let from = 0;
  while (s.startsWith(start, from)) from += start.length;
  return s.slice(from);
}

function trimBoth(s: string, c: string): string {
  return trimEndOf(trimStartOf(s, c), c);
}

function lowerFirst(s: string): string {
  return s.slice(0, 1).toLowerCase() + s.slice(1);
}

function clip(text: string, max: number): string {
  const s = (text.match(NOT_SPACE) ?? []).join(" ");
  const chars = Array.from(s);
  return chars.length <= max ? s : `${trim(chars.slice(0, max - 1).join(""))}…`;
}

/** A quoted search text. */
function quote(s: string): string {
  return `“${clip(s, 30)}”`;
}

function lastPart(path: string): string {
  return path.slice(path.lastIndexOf("/") + 1);
}

// ---- the shell line --------------------------------------------------------

/**
 * Splits a shell line into pipelines of simple commands, in order. It reads only what a title
 * needs: quotes, escapes, `$(...)`, comments, redirections and here-documents. It runs nothing.
 */
function pipelines(text: string): Cmd[][] {
  const s = Array.from(text);
  const lastBreak = s.lastIndexOf("\n");
  const lines: Cmd[][] = [];
  let line: Cmd[] = [];
  let cmd: Cmd = { words: [], heredoc: false, writesTo: null };
  let word: string | null = null;
  // The next word is the target of a redirection: true when that writes a file.
  let target: boolean | null = null;
  let docs: string[] = [];

  const push = (c: string) => { word = (word ?? "") + c; };
  const endWord = () => {
    if (word === null) return;
    const w: string = word;
    const to = target;
    word = null;
    target = null;
    if (to === null) cmd.words.push(w);
    else if (to && !w.startsWith("/dev/") && !w.startsWith("&")) cmd.writesTo = w;
  };
  const endCmd = () => {
    endWord();
    target = null;
    if (cmd.words.length || cmd.writesTo !== null) line.push(cmd);
    cmd = { words: [], heredoc: false, writesTo: null };
  };
  const endLine = () => {
    endCmd();
    if (line.length) lines.push(line);
    line = [];
  };

  let i = 0;
  while (i < s.length) {
    const c = s[i];
    const next = s[i + 1];
    if (c === "\\") {
      if (next !== undefined && next !== "\n") push(next);
      i += 1;
    } else if (c === "'") {
      push("");
      i += 1;
      while (i < s.length && s[i] !== "'") push(s[i++]);
    } else if (c === '"') {
      push("");
      i += 1;
      while (i < s.length && s[i] !== '"') {
        const after = s[i + 1];
        if (s[i] === "\\" && (after === '"' || after === "\\" || after === "$" || after === "`")) i += 1;
        push(s[i++]);
      }
    } else if (c === "$" && next === "(") {
      // `$( ... )` goes into the word as text. A count finds its end, so depth costs nothing.
      push("$");
      let depth = 0;
      i += 1;
      while (i < s.length) {
        if (s[i] === "(") depth += 1;
        else if (s[i] === ")") depth -= 1;
        push(s[i]);
        if (depth === 0) break;
        i += 1;
      }
    } else if (c === "`") {
      push("`");
      i += 1;
      while (i < s.length && s[i] !== "`") push(s[i++]);
      push("`");
    } else if (c === "#" && word === null) {
      while (i < s.length && s[i] !== "\n") i += 1;
      continue;
    } else if (c === "\n") {
      endLine();
      for (const end of docs) i = skipDoc(s, i, end);
      docs = [];
    } else if (c === ";" || c === "(" || c === ")") {
      endLine();
    } else if (c === "&") {
      if (next === "&") {
        endLine();
        i += 1;
      } else if (next === ">") {
        endWord();
        i += 1;
        if (s[i + 1] === ">") i += 1;
        target = true;
      } else if (target !== null && word === null) {
        // `2>&1`: the target of a redirection.
        push("&");
      } else {
        endLine();
      }
    } else if (c === "|") {
      if (next === "|") {
        endLine();
        i += 1;
      } else {
        endCmd();
        if (next === "&") i += 1;
      }
    } else if (c === "<" && next === "<") {
      endWord();
      cmd.heredoc = true;
      i += 2;
      if (s[i] === "<") {
        // `<<< word`: the word is input.
        target = false;
      } else {
        if (s[i] === "-") i += 1;
        while (s[i] === " ") i += 1;
        let end = "";
        while (i < s.length && !SPACE.test(s[i]) && !";|&)><".includes(s[i])) {
          if (s[i] !== "'" && s[i] !== '"' && s[i] !== "\\") end += s[i];
          i += 1;
        }
        if (end && lastBreak < i) {
          // A command that lost its line breaks: the text goes to the end word.
          i = afterEndWord(s, i, Array.from(end));
        } else if (end) {
          docs.push(end);
        }
        i -= 1;
      }
    } else if (c === "<" || c === ">") {
      // `2>`: the number is not a word.
      if (word && DIGITS.test(word)) word = null;
      endWord();
      if (c === ">" && next === ">") i += 1;
      target = c === ">";
    } else if (SPACE.test(c)) {
      endWord();
    } else {
      push(c);
    }
    i += 1;
  }
  endLine();
  return lines;
}

/** The index after the first " end" from `from`, or the end of the text. */
function afterEndWord(s: string[], from: number, end: string[]): number {
  for (let at = from; at + end.length < s.length; at++) {
    if (s[at] === " " && end.every((c, k) => s[at + 1 + k] === c)) return at + 1 + end.length;
  }
  return s.length;
}

/**
 * Skips the lines of a here-document. `at` is the line break before its first line. Gives the
 * index of the line break after its end line.
 */
function skipDoc(s: string[], at: number, end: string): number {
  let i = at + 1;
  while (i < s.length) {
    const found = s.indexOf("\n", i);
    const stop = found < 0 ? s.length : found;
    if (trim(s.slice(i, stop).join("")) === end) return stop;
    i = stop + 1;
  }
  return s.length;
}

// ---- words and paths -------------------------------------------------------

function read(kind: CommandKind, past: string, now: string, object: string): Step {
  return { kind, past, now, object, writes: false };
}

function write(kind: CommandKind, past: string, now: string, object: string): Step {
  return { kind, past, now, object, writes: true };
}

/** The last part of a path. A saved tool result (`toolu_...txt`) has no useful name. */
function name(path: string): string {
  let p = path;
  for (;;) {
    p = trimEndOf(p, "/");
    switch (p) {
      case "": return "/";
      case ".": case "./.": case "$PWD": return "this folder";
      case "..": return "the folder above";
      case "~": case "$HOME": return "home";
      default: break;
    }
    const last = lastPart(p);
    // A shell variable has no name before the shell runs.
    if ((last.includes("$") && !last.includes("$(")) || p.includes("`") || p.includes("$(")) return "a file";
    if (last.startsWith("*.") && ALPHANUMERIC.test(last.slice(2))) return `${last.slice(1)} files`;
    if (last.startsWith("toolu_") || last.startsWith("call_")) return "a saved result";
    if (last !== "*" && last !== "**") return clip(last, LONG);
    p = p.slice(0, -last.length);
  }
}

/** "a.rs", "a.rs and b.rs", "a.rs +2 more". `none` when there is no path. */
function names(paths: readonly string[], none: string): string {
  const all = paths.map(name);
  if (all.length > 1 && all.every((n) => n === "a saved result")) return `${all.length} saved results`;
  const some = all.filter((n, i) => i === 0 || n !== all[i - 1]);
  if (!some.length) return none;
  if (some.length === 1) return some[0];
  if (some.length === 2) return `${some[0]} and ${some[1]}`;
  return `${some[0]} +${some.length - 1} more`;
}

/** The arguments that are not options. An option in `takes` has a value after it. */
function plain(args: readonly string[], takes: readonly string[] = []): string[] {
  const out: string[] = [];
  let only = false;
  for (let i = 0; i < args.length; i++) {
    const a = args[i];
    if (only || !a.startsWith("-") || a === "-") out.push(a);
    else if (a === "--") only = true;
    else if (takes.includes(a)) i += 1;
  }
  return out;
}

/** The value of the first option in `options`: `-m x`, `--name x` or `--name=x`. */
function value(args: readonly string[], options: readonly string[]): string | undefined {
  for (let i = 0; i < args.length; i++) {
    const a = args[i];
    if (options.includes(a)) {
      if (i + 1 < args.length) return args[i + 1];
      continue;
    }
    for (const n of options) {
      if (n.startsWith("--") && a.startsWith(`${n}=`)) return a.slice(n.length + 1);
    }
  }
  return undefined;
}

function has(args: readonly string[], ...options: string[]): boolean {
  return args.some((a) => options.includes(a));
}

function isGrep(prog: string): boolean {
  return prog === "grep" || prog === "rg" || prog === "egrep" || prog === "fgrep";
}

// ---- programs --------------------------------------------------------------

/**
 * The steps of one pipeline. Mostly one: the first command that says something. `grep` after it
 * adds what it looks for. A later command that changes something is a step of its own.
 */
function pipelineSteps(cmds: readonly Cmd[]): Step[] {
  const out: Step[] = [];
  let written = false;
  const add = (s: Step) => {
    out.push(s);
    written ||= s.writes;
  };
  cmds.forEach((c, i) => {
    const found = program(c.words);
    if (!found) {
      if (c.writesTo !== null) add(write("edit", "Wrote", "Writing", name(c.writesTo)));
      return;
    }
    const { prog, args } = found;
    const first = out[0];
    if (isGrep(prog) && first) {
      const p = pattern(args);
      if (p !== undefined && !first.object.includes("“") && !has(args, "-v", "--invert-match") && !first.writes) {
        first.object = trim(`${first.object} for ${quote(p)}`);
      }
    } else {
      const s = simple(prog, args, c);
      if (s && (!first || s.writes || (s.kind === "script" && out.every((o) => o.kind === "web")))) {
        // `echo $x | grep y` reads the pipe, not files.
        if (i > 0 && s.kind === "search") s.object = s.object.replace("the files here", "the output");
        add(s);
      }
    }
    if (c.writesTo !== null && !written) add(write("edit", "Wrote", "Writing", name(c.writesTo)));
  });
  return out;
}

/** The program after assignments, shell keywords and wrappers such as `sudo` and `env`. */
function program(words: readonly string[]): Program | null {
  let i = 0;
  while (i < words.length) {
    const w = words[i];
    if (/^[A-Za-z0-9_]+=/.test(w)) {
      i += 1;
      continue;
    }
    switch (w) {
      case "do": case "then": case "else": case "elif": case "if": case "while": case "until": case "!":
      case "{": case "}": case "time": case "nohup": case "exec": case "sudo": case "doas": case "stdbuf":
      case "nice": case "caffeinate": case "builtin": case "eval":
        i += 1;
        continue;
      case "timeout": case "gtimeout":
        i += 2;
        continue;
      // `for x in a b c`, `case $x in`: their bodies are the next commands.
      case "for": case "case": case "select": case "done": case "fi": case "esac": case "function": case "in":
        return null;
      default: break;
    }
    if (w === "env" && words.length > i + 1) i += 1;
    else if (w.endsWith("()")) i += 1;
    // The stored command ends here ("...").
    else if (w.endsWith("...")) return null;
    // An option of a wrapper (`stdbuf -oL`, `caffeinate -i`).
    else if (i > 0 && w.startsWith("-")) i += 1;
    else return { prog: lastPart(w), args: words.slice(i + 1) };
  }
  return null;
}

const GREP_TAKES = [
  "-A", "-B", "-C", "-m", "-g", "--glob", "-t", "--type", "-T", "--include", "--exclude", "--exclude-dir",
  "-f", "--max-count", "--max-depth", "-d", "-j", "--sort",
];

/** What `grep` looks for. */
function pattern(args: readonly string[]): string | undefined {
  return value(args, ["-e", "--regexp"]) ?? plain(args, GREP_TAKES)[0];
}

/** Programs that only print, move or shape text around the real work. */
const HELPERS = new Set([
  "cd", "echo", "printf", "date", "pwd", "set", "unset", "export", "true", "false", ":", "exit", "return",
  "shift", "trap", "source", ".", "local", "declare", "typeset", "alias", "shopt", "setopt", "read", "test",
  "[", "[[", "break", "continue", "tr", "column", "fold", "paste", "rev", "tac", "seq", "yes", "basename",
  "dirname", "realpath", "readlink", "wait", "clear", "umask", "ulimit", "pushd", "popd", "fmt", "expand",
  "xxd", "od", "base64",
]);

/** The command that `xargs` or `uv run` starts. Undefined for a program that starts no other one. */
function wrapped(prog: string, args: string[]): string[] | undefined {
  if (prog === "xargs") {
    const at = args.findIndex((a) => !a.startsWith("-") && !DIGITS.test(a) && a !== "{}" && a !== "%");
    return at < 0 ? [] : args.slice(at);
  }
  if (prog !== "uv") return undefined;
  const own = toolArgs(args);
  if (own[0] !== "run") return undefined;
  const rest = own.slice(1);
  const at = plain(rest, ["--with", "--python", "-p", "--extra", "--group", "--project", "--directory"])[0];
  return at === undefined ? [] : rest.slice(rest.indexOf(at));
}

const NO_CMD: Cmd = { words: [], heredoc: false, writesTo: null };

/** One command. Null for a helper. */
function simple(startProg: string, startArgs: string[], startCmd: Cmd): Step | null {
  let prog = startProg;
  let args = startArgs;
  let c = startCmd;
  // A loop, not recursion: a long chain of wrappers must not fill the stack.
  for (let depth = 0; ; depth++) {
    if (HELPERS.has(prog) || depth > MAX_WRAPPERS) return null;
    const inner = wrapped(prog, args);
    if (!inner) break;
    const found = program(inner);
    if (!found) return null;
    if (prog === "uv") c = NO_CMD;
    ({ prog, args } = found);
  }
  if (prog.startsWith("python3.")) return script("python3", args, c);
  const first = args[0] ?? "";
  switch (prog) {
    case "ls": case "tree": case "eza": case "exa":
      return read("read", "Listed", "Listing", names(plain(args, ["-L", "-I", "-w"]), "this folder"));
    case "cat": case "bat": case "less": case "more": case "nl": case "strings": case "tail": case "head":
    case "wc": case "plutil": case "pdftotext": case "cut": case "sort": case "uniq": {
      const files = plain(args, ["-n", "-c", "-r", "--lines", "-d", "-f", "-k", "-t", "-o"]);
      if (!files.length || (files.length === 1 && files[0] === "-")) return null;
      return read("read", "Read", "Reading", names(files, ""));
    }
    case "sed": case "awk": case "gawk": case "perl": case "jq": case "yq": {
      const inPlace = prog !== "jq"
        && args.some((a) => a.startsWith("-i") || a === "--in-place" || (prog === "perl" && a.startsWith("-pi")));
      // `sed -i ''` on macOS: the empty text is the backup suffix.
      const words = plain(args, ["-e", "-f", "-F", "-v", "--arg", "--expression"]).filter((w) => w !== "");
      const files = (has(args, "-e", "-f", "--expression") ? words : words.slice(1)).filter((f) => !/[{$;]/.test(f));
      if (inPlace) return write("edit", "Edited", "Editing", names(files, "a file"));
      return files.length ? read("read", "Read", "Reading", names(files, "")) : null;
    }
    case "grep": case "rg": case "egrep": case "fgrep": case "ag": case "ack": {
      const words = plain(args, GREP_TAKES);
      if (has(args, "--files")) return read("read", "Listed", "Listing", names(words, "the files here"));
      const given = value(args, ["-e", "--regexp"]);
      const p = given ?? words[0];
      const at = names(given === undefined ? words.slice(1) : words, "the files here");
      return read("search", "Searched", "Searching", p === undefined ? at : `${at} for ${quote(p)}`);
    }
    case "find": case "fd": case "mdfind": case "locate": return find(prog, args);
    case "git": return git(args);
    case "gh": return gh(args);
    case "python": case "python3": case "ipython": case "node": case "ruby": case "deno": case "bun":
    case "tsx": case "ts-node": case "swift": case "osascript": case "php": case "lua":
      return script(prog, args, c);
    case "bash": case "sh": case "zsh": case "fish": case "pwsh": case "powershell": {
      // `bash -c "cmd"`: the title of the text. Each level needs its own quotes, so the depth is small.
      const at = args.findIndex((a) => a.startsWith("-") && a.endsWith("c"));
      if (at >= 0 && at + 1 < args.length) {
        for (const line of pipelines(args[at + 1])) {
          const step = pipelineSteps(line)[0];
          if (step) return step;
        }
        return null;
      }
      const f = plain(args, ["-o"])[0];
      return write("script", "Ran", "Running", f === undefined ? "a shell script" : name(f));
    }
    case "pytest": case "vitest": case "jest": case "mocha": case "playwright": case "ctest":
      return read("test", "Ran", "Running", tests(args));
    case "cargo": case "npm": case "pnpm": case "yarn": case "go": case "uv": case "pip": case "pip3":
    case "poetry": case "brew": case "make": case "npx": case "bunx": case "xcodebuild": case "swiftc":
    case "tsc": case "cmake": case "ninja": case "gradle": case "mvn": case "uvx": case "pipx": case "apt":
    case "apt-get": case "rustup": case "corepack":
      return tool(prog, args);
    case "curl": case "wget": case "http": return web(prog, args);
    case "ps": case "pgrep": case "top": case "htop": case "jobs":
      return read("process", "Checked", "Checking", "what is running");
    case "lsof": case "netstat": case "ss": return read("process", "Checked", "Checking", "open ports and files");
    case "kill": case "pkill": case "killall": {
      if (has(args, "-0")) return null;
      const who = plain(args, ["-s", "-u", "-P"])[0];
      const named = who !== undefined && !/^[$%]/.test(who) && !DIGITS.test(who);
      return write("process", "Stopped", "Stopping", named ? clip(trimBoth(who, '"'), LONG) : "a process");
    }
    case "rm": case "rmdir": case "unlink": case "trash": case "shred":
      return write("delete", "Deleted", "Deleting", names(plain(args), "files"));
    case "mv": return moved(args, "Moved", "Moving");
    case "cp": case "rsync": case "ditto": case "scp": return moved(args, "Copied", "Copying");
    case "ln": return write("edit", "Linked", "Linking", names(plain(args).slice(0, 1), "a file"));
    case "mkdir": return write("edit", "Made", "Making", `folder ${names(plain(args, ["-m"]), "")}`);
    case "touch": case "truncate":
      return write("edit", "Made", "Making", names(plain(args, ["-t", "-s", "-r"]), "a file"));
    case "tee": {
      const f = plain(args).find((a) => !a.startsWith("/dev/"));
      return f === undefined ? null : write("edit", "Wrote", "Writing", name(f));
    }
    case "chmod": case "chown": case "chgrp": case "xattr":
      return write("edit", "Changed", "Changing", `access of ${names(plain(args).slice(1), "a file")}`);
    case "patch": return write("edit", "Applied", "Applying", "a patch");
    case "tar": case "zip": case "unzip": case "gzip": case "gunzip": case "zstd": {
      const file = plain(args, ["-C", "-d"]).find((a) => a.includes("."));
      const packed = file === undefined ? "an archive" : name(file);
      const opens = prog.startsWith("un") || prog === "gunzip" || args.some((a) => !a.includes("/") && /^-*x/.test(a));
      return opens ? write("edit", "Unpacked", "Unpacking", packed) : write("edit", "Packed", "Packing", packed);
    }
    case "sleep": return read("wait", "Waited", "Waiting", waitTime(first));
    case "df": case "du": return read("machine", "Checked", "Checking", "disk space");
    case "launchctl": case "defaults":
      return ["write", "delete", "load", "unload", "bootstrap", "bootout", "kickstart", "setenv"].includes(first)
        ? write("machine", "Changed", "Changing", "system settings")
        : read("machine", "Checked", "Checking", "this machine");
    case "uname": case "sw_vers": case "sysctl": case "system_profiler": case "hostname": case "uptime":
    case "vm_stat": case "free": case "pmset": case "nvidia-smi": case "ioreg": case "whoami": case "id":
    case "arch": case "nproc": case "xcode-select":
      return read("machine", "Checked", "Checking", "this machine");
    case "env": case "printenv": return read("machine", "Checked", "Checking", "the environment");
    case "which": case "type": case "whereis": case "command": case "hash": {
      const p = plain(args)[0];
      return p === undefined ? null : read("machine", "Looked for", "Looking for", clip(p, LONG));
    }
    case "diff": case "cmp": case "colordiff":
      return read("read", "Compared", "Comparing", names(plain(args, ["-U"]), "files"));
    case "shasum": case "sha256sum": case "md5": case "md5sum": case "file": case "stat": case "codesign":
    case "otool": case "nm": case "readelf": case "lipo":
      return read("read", "Inspected", "Inspecting", names(plain(args, ["-a", "-f", "-s"]), "a file"));
    case "open": case "xdg-open":
      return write("process", "Opened", "Opening", names(plain(args, ["-a", "-b"]), value(args, ["-a"]) ?? "a file"));
    case "ssh": {
      const host = plain(args, ["-i", "-p", "-o", "-L", "-R"])[0];
      return write("web", "Connected to", "Connecting to", host === undefined ? "a server" : clip(host, LONG));
    }
    case "docker": case "podman": case "docker-compose": case "kubectl": {
      const what = trim(`${prog} ${first}`);
      return ["ps", "images", "logs", "inspect", "version", "info", "stats", "get", "describe"].includes(first)
        ? read("machine", "Checked", "Checking", what)
        : write("machine", "Ran", "Running", what);
    }
    case "sqlite3": case "psql": case "mysql":
      return read("read", "Queried", "Querying", names(plain(args, ["-c", "-cmd"]).slice(0, 1), "a database"));
    case "ffmpeg": case "ffprobe": case "sips": case "convert": case "magick":
      return write("edit", "Processed", "Processing", "media");
    case "screencapture": return write("edit", "Took", "Taking", "a screenshot");
    case "security": return read("machine", "Checked", "Checking", "the keychain");
    default:
      // A word that is no program name: a variable, or a piece of a script.
      if (!PROGRAM_NAME.test(prog)) return null;
      // `print(x)` in a cut here-document: a word with a dot is no program, except a script file.
      if (prog.includes(".") && !/\.(sh|py|js|exe)$/.test(prog)) return null;
      return write("script", "Ran", "Running", clip(prog, LONG));
  }
}

/** "5 s", "2 min". Empty for a time that is no plain number (`$n`, `5m`, `infinity`). */
function waitTime(text: string): string {
  if (!/^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/.test(text)) return "";
  const n = Number(text);
  if (!Number.isFinite(n)) return "";
  // No exponent: 1e-7 is "0.0000001".
  const show = (x: number) =>
    String(x).includes("e") ? x.toLocaleString("en-US", { useGrouping: false, maximumFractionDigits: 100 }) : String(x);
  return n >= 60 ? `${show(Math.round(n / 60))} min` : `${show(n)} s`;
}

function find(prog: string, args: string[]): Step {
  if (has(args, "-delete") || value(args, ["-exec", "-execdir"]) === "rm") {
    return write("delete", "Deleted", "Deleting", "files that match");
  }
  const byName = value(args, ["-name"]);
  const named = prog === "find"
    ? findNames(args)
    : byName === undefined ? plain(args, ["-e", "-t", "-d", "-onlyin"]).slice(0, 1) : [byName];
  const n = named.map((x) => trimBoth(x, "*")).find((x) => x !== "");
  let object: string;
  if (n === undefined) {
    const end = args.findIndex((a) => /^[-(!\\]/.test(a));
    object = `files in ${names(end < 0 ? args : args.slice(0, end), "this folder")}`;
  } else if (n.startsWith(".") && new TextEncoder().encode(n).length < 7) {
    object = `${n} files`;
  } else {
    object = `files named ${quote(n)}`;
  }
  return read("search", "Looked for", "Looking for", object);
}

/** The names that `find` tests, less those in a group that it skips (`\( -name x \) -prune`). */
function findNames(args: readonly string[]): string[] {
  const out: string[] = [];
  let pruned = false;
  for (let i = args.length - 1; i >= 0; i--) {
    switch (args[i]) {
      case "-prune":
        pruned = true;
        break;
      case "-print": case "-print0": case "-type":
        pruned = false;
        break;
      case "-name": case "-iname": case "-path": case "-ipath":
        if (!pruned && i + 1 < args.length) out.push(args[i + 1]);
        break;
      default: break;
    }
  }
  return out.reverse();
}

function moved(args: string[], past: string, now: string): Step {
  const p = plain(args, ["-e", "--exclude", "--include"]);
  let object = "files";
  if (p.length > 1) {
    const from = names(p.slice(0, -1), "files");
    const to = name(p[p.length - 1]);
    object = from === to ? from : `${from} to ${to}`;
  }
  return write("edit", past, now, object);
}

function git(args: string[]): Step {
  // Options before the subcommand: `git -C dir -c a=b status`.
  let i = 0;
  while (i < args.length && args[i].startsWith("-")) {
    i += ["-C", "-c", "--git-dir", "--work-tree"].includes(args[i]) ? 2 : 1;
  }
  const sub = args[i] ?? "";
  const rest = args.slice(i + 1);
  const words = plain(rest, ["-m", "-n", "-b", "-B", "--format", "--pretty", "-o"]);
  const word = (none: string) => (words.length ? clip(words[0], LONG) : none);
  const w = (past: string, now: string, object: string) => write("git", past, now, object);
  const r = (past: string, now: string, object: string) => read("git", past, now, object);
  switch (sub) {
    case "status": return r("Checked", "Checking", "git status");
    case "diff": case "difftool": return r("Compared", "Comparing", "changes");
    case "log": case "shortlog": case "reflog": return r("Read", "Reading", "git history");
    case "show": case "cat-file": return r("Read", "Reading", "a commit");
    case "blame": return r("Read", "Reading", "who changed the lines");
    case "grep": return read("search", "Searched", "Searching", `the repo for ${quote(word("text"))}`);
    case "ls-files": case "ls-tree": return r("Listed", "Listing", "files in git");
    case "rev-parse": case "rev-list": case "merge-base": case "describe": case "remote": case "config":
    case "symbolic-ref": case "for-each-ref": case "ls-remote": case "check-ignore": case "version": case "":
      return r("Checked", "Checking", "git");
    case "add":
      return w("Staged", "Staging", words.length === 1 && words[0] === "." ? "changes" : names(words, "changes"));
    case "commit": {
      const m = value(rest, ["-m", "-qm", "-am", "-qam", "--message"]);
      return w("Committed", "Committing", m === undefined ? "changes" : quote(m.split("\n", 1)[0]));
    }
    case "push": return w("Pushed", "Pushing", words.length > 1 ? `to ${clip(words[1], LONG)}` : "");
    case "pull": return w("Pulled", "Pulling", "changes");
    case "fetch": return w("Fetched", "Fetching", "from the remote");
    case "clone": return w("Cloned", "Cloning", trimEndOf(names(words.slice(0, 1), "a repo"), ".git"));
    case "checkout": case "switch": {
      const b = value(rest, ["-b", "-B", "-c"]);
      if (b !== undefined) return w("Made", "Making", `branch ${clip(b, LONG)}`);
      if (has(rest, "--")) return w("Restored", "Restoring", names(words, "files"));
      return w("Switched to", "Switching to", word("a branch"));
    }
    case "restore": return w("Restored", "Restoring", names(words, "files"));
    case "merge": return w("Merged", "Merging", word("a branch"));
    case "rebase": return w("Rebased", "Rebasing", word("the branch"));
    case "reset": return w("Reset", "Resetting", "the branch");
    case "revert": return w("Reverted", "Reverting", word("a commit"));
    case "cherry-pick": return w("Copied", "Copying", "a commit");
    case "clean": return write("delete", "Deleted", "Deleting", "files that git does not know");
    case "branch": case "tag": case "worktree": case "stash": {
      const noun = sub === "branch" ? "branches" : sub === "tag" ? "tags" : sub === "worktree" ? "worktrees" : "the stash";
      const lists = (!words.length && !(sub === "stash" && !rest.length))
        || words[0] === "list"
        || words[0] === "show"
        || has(rest, "-l", "--list", "-a", "-r", "-v", "-vv", "--contains", "--show-current");
      return lists ? r("Checked", "Checking", noun) : w("Changed", "Changing", noun);
    }
    case "init": return w("Made", "Making", "a git repo");
    case "apply": case "am": return w("Applied", "Applying", "a patch");
    default: return w("Ran", "Running", `git ${clip(sub, 20)}`);
  }
}

function ghNoun(area: string): string {
  switch (area) {
    case "pr": return "a pull request";
    case "issue": return "an issue";
    case "run": case "workflow": return "CI";
    case "release": return "releases";
    case "repo": return "the repo";
    case "secret": case "variable": return "repo settings";
    case "auth": return "the GitHub sign-in";
    default: return "GitHub";
  }
}

function gh(args: string[]): Step {
  const area = args[0] ?? "";
  const noun = ghNoun(area);
  const verb = args[1] ?? "";
  switch (verb) {
    case "create": return write("web", "Opened", "Opening", noun);
    case "merge": return write("web", "Merged", "Merging", noun);
    case "comment": case "review": return write("web", "Commented on", "Commenting on", noun);
    case "watch": return read("web", "Watched", "Watching", noun);
    default: break;
  }
  if (area === "api") {
    const method = value(args, ["-X", "--method"]);
    const changes = (method !== undefined && method.toUpperCase() !== "GET")
      || has(args, "-f", "-F", "--field", "--raw-field", "--input");
    return changes ? write("web", "Changed", "Changing", "GitHub") : read("web", "Asked", "Asking", "GitHub");
  }
  const writes = [
    "close", "edit", "delete", "reopen", "rerun", "cancel", "upload", "set", "ready", "sync", "fork", "rename", "archive",
  ].includes(verb);
  return writes ? write("web", "Changed", "Changing", noun) : read("web", "Checked", "Checking", noun);
}

function language(prog: string): string {
  switch (prog) {
    case "python": case "python3": case "ipython": return "Python";
    case "node": case "deno": case "bun": case "tsx": case "ts-node": return "JavaScript";
    case "ruby": return "Ruby";
    case "swift": return "Swift";
    case "osascript": return "AppleScript";
    case "php": return "PHP";
    default: return "a script";
  }
}

/** A language runtime: a script file, a module, or code on the line. */
function script(prog: string, args: string[], c: Cmd): Step {
  const lang = language(prog);
  if (has(args, "--version", "-V")) return read("machine", "Checked", "Checking", `the ${lang} version`);
  const m = lang === "Python" ? value(args, ["-m"]) : undefined;
  if (m !== undefined) {
    const after = args.slice(args.indexOf(m) + 1);
    switch (m) {
      case "pytest": case "unittest": return read("test", "Ran", "Running", tests(after));
      case "pip": return tool("pip", after) ?? read("package", "Checked", "Checking", "packages");
      case "json.tool": return read("read", "Read", "Reading", names(plain(after), "JSON"));
      case "http.server": return write("web", "Served", "Serving", "a folder");
      case "venv": case "virtualenv": return write("package", "Made", "Making", "a Python environment");
      case "py_compile": case "compileall": case "mypy": case "ruff": case "black":
        return read("test", "Checked", "Checking", "the Python code");
      default: return write("script", "Ran", "Running", clip(m, LONG));
    }
  }
  const inline = has(args, "-c", "-e", "-p", "--eval", "--print");
  const file = plain(args, ["-c", "-e", "-p", "-W", "-X", "-r", "--import"])[0];
  if (file !== undefined && file !== "-" && !inline) {
    const f = prog === "bun" || prog === "deno" ? args.find((a) => a.includes(".")) ?? file : file;
    return write("script", "Ran", "Running", name(f));
  }
  const some = (inline || c.heredoc) && lang !== "a script";
  return write("script", "Ran", "Running", some ? `some ${lang}` : lang);
}

/** "the tests", or the test files. */
function tests(args: readonly string[]): string {
  const files = plain(args, ["-k", "-m", "-n", "-c", "--maxfail", "--timeout", "-t", "-p", "-o", "--config", "--reporter"])
    .filter((a) => !["run", "test", "tests", "tests/", ".", "discover"].includes(a))
    .map((a) => a.split("::", 1)[0]);
  return files.length ? `tests in ${names(files, "")}` : "the tests";
}

/** The arguments from the subcommand on: `npm --prefix webapp run build`, `cargo +nightly test`. */
function toolArgs(args: string[]): string[] {
  let i = 0;
  while (i < args.length) {
    const a = args[i];
    if (["--prefix", "-C", "--cwd", "--dir", "--directory", "--project", "--filter"].includes(a)) i += 2;
    else if ((a.startsWith("-") && a !== "--version" && a !== "-V") || a.startsWith("+")) i += 1;
    else break;
  }
  return args.slice(i);
}

function packages(list: readonly string[]): string {
  return names(list.filter((p) => !p.startsWith(".") && !p.includes("/")), "packages");
}

/** Package managers and build tools. `simple` opens `uv run` before this. */
function tool(startProg: string, startArgs: string[]): Step | null {
  let prog = startProg;
  let args = toolArgs(startArgs);
  const versionOf = () => args[0] === "--version" || args[0] === "-V" || (args[0] === "version" && prog !== "npm");
  if (prog === "uv" && args[0] === "pip") {
    prog = "pip";
    args = toolArgs(args.slice(1));
  }
  const first = args[0] ?? "";
  const rest = args.slice(1);
  const build = (what: string) => read("build", "Built", "Building", what);
  const install = (what: string) => write("package", "Installed", "Installing", what);
  const ran = (what: string) => write("script", "Ran", "Running", what);
  const testRun = (what: string) => read("test", "Ran", "Running", what);
  const check = (what: string) => read("test", "Checked", "Checking", what);
  const look = () => read("package", "Checked", "Checking", "packages");
  if (versionOf()) return read("machine", "Checked", "Checking", `the ${prog} version`);

  // The words that only this program has.
  switch (prog) {
    case "cargo": case "go": {
      if (first === "test" || (prog === "cargo" && first === "nextest")) {
        const p = value(args, ["-p", "--package"]);
        return testRun(p === undefined ? "the tests" : `tests of ${clip(p, LONG)}`);
      }
      if (first === "fmt" || (prog === "cargo" ? first === "check" || first === "clippy" : first === "vet")) return check("the code");
      if (first === "build" || (prog === "cargo" && first === "b")) return build("the app");
      if (prog === "go") break;
      if (first === "run") {
        const p = value(args, ["-p", "--bin", "--example"]);
        return ran(p === undefined ? "the app" : clip(p, LONG));
      }
      if (first === "tree" || first === "metadata" || first === "search") return look();
      break;
    }
    case "xcodebuild": case "swiftc": case "ninja": case "gradle": case "mvn": return build("the app");
    case "cmake": return build("the project");
    case "make": return first ? write("build", "Ran", "Running", `make ${clip(first, 20)}`) : build("the project");
    case "tsc": return check("types");
    case "npx": case "bunx": case "uvx": case "pipx": {
      const p = first === "run" ? rest[0] ?? "" : first;
      switch (p) {
        case "tsc": return check("types");
        case "vitest": case "jest": case "playwright": case "mocha": case "pytest": return testRun(tests(rest));
        case "eslint": case "prettier": case "ruff": return check("the code");
        case "": return null;
        default: return ran(clip(lastPart(p), LONG));
      }
    }
    case "uv":
      if (first === "sync" || first === "lock" || first === "venv") return install("packages");
      if (first === "tool") return install(packages(plain(rest.slice(1))));
      if (first === "build") return build("the package");
      break;
    case "poetry":
      if (first === "build") return build("the package");
      break;
    default: break;
  }

  // The words that package managers share.
  const isNode = prog === "npm" || prog === "pnpm" || prog === "yarn";
  switch (first) {
    case "install": case "i": case "ci": case "add": case "upgrade": case "update": case "get":
      return install(packages(plain(rest, ["-r", "-e", "-c", "--python", "--extra", "-t", "--target"])));
    case "uninstall": case "remove": case "rm": case "un":
      return write("package", "Removed", "Removing", packages(plain(rest)));
    case "test": case "t":
      if (isNode) return testRun("the tests");
      break;
    case "run": case "exec": {
      if (!isNode) break;
      const s = rest.find((r) => !r.startsWith("-")) ?? "";
      if (s === "build") return build("the app");
      if (s.startsWith("test")) return testRun("the tests");
      if (s === "lint" || s === "typecheck" || s === "check" || s === "format") return check("the code");
      return s ? ran(clip(s, LONG)) : read("package", "Listed", "Listing", "scripts");
    }
    case "publish":
      if (isNode || prog === "poetry" || prog === "cargo") return write("package", "Published", "Publishing", "the package");
      break;
    case "ls": case "list": case "show": case "view": case "info": case "outdated": case "freeze":
    case "search": case "index": case "why": case "":
      if (["npm", "pnpm", "pip", "pip3", "brew", "poetry", "uv"].includes(prog)) return look();
      break;
    default: break;
  }
  return ran(first ? `${prog} ${clip(first, 20)}` : prog);
}

const WEB_TAKES = [
  "-H", "-X", "-d", "-o", "-A", "-u", "-m", "-w", "-F", "-b", "-c", "-e", "-T", "--data", "--data-raw",
  "--data-binary", "--header", "--request", "--output", "--max-time", "--connect-timeout", "--retry", "--user",
  "--form-string", "--write-out", "--url", "--cacert", "--proto", "--proto-redir",
];

function webHost(url: string): string {
  const scheme = url.indexOf("://");
  const afterScheme = scheme < 0 ? url : url.slice(scheme + 3);
  const authority = afterScheme.split(/[/?#]/, 1)[0];
  const host = authority.slice(authority.lastIndexOf("@") + 1);
  if (!host || host.startsWith("$")) return "";
  const bare = host.split(":", 1)[0];
  if (bare === "localhost" || bare === "127.0.0.1" || bare === "0.0.0.0") return "a local server";
  return clip(trimStartOf(host, "www."), LONG);
}

function web(prog: string, args: string[]): Step {
  const takes = prog === "wget" ? [...WEB_TAKES, "-O"] : WEB_TAKES;
  const url = value(args, ["--url"])
    ?? plain(args, takes).find((a) => a.includes(".") || a.startsWith("localhost") || a.includes(":"));
  const host = (url === undefined ? "" : webHost(url)) || "a web page";
  const method = value(args, ["-X", "--request"]);
  if ((method !== undefined && method !== "GET" && method !== "HEAD")
    || has(args, "-d", "--data", "--data-raw", "--data-binary", "-F", "-T", "--form-string", "--json")) {
    return write("web", "Sent a request to", "Sending a request to", host);
  }
  const file = value(args, ["-o", "--output"]);
  const saves = (file !== undefined && !file.startsWith("/dev/") && file !== "-") || has(args, "-O") || prog === "wget";
  return saves
    ? write("web", "Downloaded from", "Downloading from", host)
    : read("web", "Fetched", "Fetching", host);
}

/** The title of a command that has only helpers: `echo hi`, `date; pwd`. */
function onlyHelpers(lines: readonly Cmd[][]): Step | null {
  for (const line of lines) {
    for (const c of line) {
      const found = program(c.words);
      if (!found) continue;
      switch (found.prog) {
        case "cd": case "pwd": case "pushd": case "popd": return read("read", "Checked", "Checking", "the folder");
        case "date": return read("machine", "Checked", "Checking", "the time");
        case "echo": case "printf": return read("script", "Printed", "Printing", "some text");
        default: return read("script", "Ran", "Running", "a shell command");
      }
    }
  }
  return null;
}
