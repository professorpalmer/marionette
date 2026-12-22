/** What each program does, in words. */
import { git } from "./git";
import { known, parse, type Args } from "./options";
import { assigns, build, isLanguage, script, tests, tool, type Nested } from "./packages";
import { KEYWORDS, pipelines, type Cmd } from "./shell";
import { device, distinct, any, clip, cutList, digits, list, LONG, name, names, plain, quote, raw, read, slashes, trim, trimEndOf, trimStartOf, write, wrote, type Step } from "./steps";
import { awkWrites, sedWrites } from "./scripts";
import { database } from "./sql";
import { curl, gh, wget } from "./web";

/** How many wrappers (`xargs`, `uv run`, `bash -c`, `$(...)`) can hold a command. */
const DEEPEST = 8;

/** Where a command runs. */
type At = {
  cmd: Cmd;
  /** It reads the output of the command before it. */
  piped: boolean;
  /** The wrappers around it. */
  deep: number;
};

const PROGRAM_NAME = /^[\p{Alphabetic}\p{N}][\p{Alphabetic}\p{N}\-_.+]*$/u;

// ---- a line ----------------------------------------------------------------

/** The steps of a text with commands. */
export function run(text: string, deep: number): Step[] {
  if (deep > DEEPEST) return trim(text) ? [raw(text, [])] : [];
  return pipelines(plain(text))?.flatMap((p) => pipeline(p, deep)) ?? [raw(text, [])];
}

function changes(steps: Step[]): Step[] {
  return steps.filter((s) => s.writes);
}

/**
 * The steps of one pipeline: the first command that says something, and each one that changes
 * something. `grep` after it adds what it looks for.
 */
function pipeline(cmds: Cmd[], deep: number): Step[] {
  const out: Step[] = [];
  cmds.forEach((cmd, i) => {
    const inner = cmd.subs.flatMap((s) => run(s, deep + 1));
    const found = program(cmd.words, deep);
    let steps = found.steps ?? [];
    if (found.prog !== undefined) {
      // `| grep x < file` reads the file, not the pipe.
      const own = cmd.stdin !== null || cmd.heredoc !== null;
      const wanted = out.length && !own ? filter(found.prog, found.args) : undefined;
      if (wanted === undefined) {
        steps = start(found, { cmd, piped: i > 0, deep });
      } else if (wanted !== null && !out[0].writes && !out[0].object.includes("“")) {
        out[0] = { ...out[0], object: trimStartOf(`${out[0].object} for ${wanted}`, " ") };
      }
    }
    const first = out.length === 0;
    const web = out.every((s) => s.kind === "web");
    // The commands in `$(...)` say what a helper such as `x=$(...)` does.
    out.push(...(steps.length === 0 && first ? inner : changes(inner)));
    out.push(...steps.filter((s) => first || s.writes || (s.kind === "script" && web)));
    out.push(...cmd.writesTo.map(wrote));
  });
  return out;
}

const GREPS = ["grep", "rg", "egrep", "fgrep", "zgrep", "ag", "ack"];

/**
 * A `grep` that reads the output of the command before it: what it looks for, or null when that
 * has no name. Undefined for another command.
 */
function filter(prog: string, args: readonly string[]): string | null | undefined {
  if (!GREPS.includes(prog)) return undefined;
  const a = parse(prog, args);
  const { text, at } = looksFor(a);
  return a.sure && !at.length && !a.has("--files") && !recursive(prog, a) ? text : undefined;
}

/** `grep -r` with no folder reads the files here, not its input. */
function recursive(prog: string, a: Args): boolean {
  // `-` is the input. The last of `-r` and `-d` wins.
  const last = a.last("-r", "-R", "--recursive", "--dereference-recursive", "-d", "--directories");
  return ["grep", "egrep", "fgrep", "zgrep"].includes(prog) && !a.words.includes("-")
    && last !== undefined && (last.value === null || /^rec(u(r(s(e)?)?)?)?$/.test(last.value));
}

/** What `grep` looks for, and where. No text for `-v` and for a file with patterns. */
function looksFor(a: Args): { text: string | null; at: string[] } {
  const given = a.values("-e", "--regexp", "--match");
  // `ag -f` follows links: it has no value.
  const fromFile = a.value("-f", "--file") !== undefined;
  const at = !given.length && !fromFile ? a.words.slice(1) : a.words;
  const text = given.length ? given.join("|") : fromFile ? undefined : a.words[0];
  return {
    text: text === undefined || fromFile || a.has("-v", "--invert-match") ? null : quote(text),
    at: at.filter((w) => w !== "-"),
  };
}

// ---- the program of a command ----------------------------------------------

/** A program and its arguments, or steps that are ready. Neither for a line with no command. */
type Found =
  | { prog: string; args: string[]; steps?: undefined }
  | { prog?: undefined; steps: Step[] };

const NOTHING: Found = { steps: [] };
/** `for x in a b c`: the body is the next command. */
const HEADS = ["for", "select", "done", "fi"];
const WRAPPERS = [
  "sudo", "doas", "env", "timeout", "gtimeout", "nice", "ionice", "stdbuf", "caffeinate", "time", "gtime", "nohup",
  "setsid", "exec", "command", "builtin", "noglob", "nocorrect", "chronic", "unbuffer", "coproc",
];

/** The program of a command after assignments, shell keywords and wrappers such as `sudo` and `env`. */
function program(all: readonly string[], deep: number): Found {
  let words = all;
  let at = 0;
  let wraps = 0;
  while (at < words.length) {
    const w = words[at];
    if (assigns(w) || KEYWORDS.includes(w)) {
      at += 1;
      continue;
    }
    if (HEADS.includes(w)) return NOTHING;
    if (w === "function") {
      const body = words.indexOf("{", at);
      if (body < 0) return NOTHING;
      at = body + 1;
      continue;
    }
    // The stored command ends here ("...").
    if (w.endsWith("...")) return NOTHING;
    // The name of the program is the output of a command.
    if (w.includes("$(")) return { steps: [raw(w, words.slice(at + 1))] };
    const prog = w.slice(Math.max(w.lastIndexOf("/"), w.lastIndexOf("\\")) + 1);
    const args = words.slice(at + 1);
    if (!WRAPPERS.includes(prog)) return { prog, args };
    wraps += 1;
    const inner = unwrap(prog, args, wraps + deep);
    if (!Array.isArray(inner)) return inner;
    words = inner;
    at = 0;
  }
  return NOTHING;
}

/** The words that a wrapper runs, or steps that are ready. */
function unwrap(prog: string, args: string[], deep: number): string[] | Found {
  const a = parse(prog, args);
  if (!a.sure || deep > DEEPEST) return { steps: [raw(prog, args)] };
  if (prog === "command" && a.has("-v", "-V")) return { steps: lookedFor(a.words) };
  // `env - cmd` is `env -i cmd`.
  const skip = prog === "timeout" || prog === "gtimeout" || (prog === "env" && a.rest[0] === "-");
  const words = skip ? a.rest.slice(1) : a.rest;
  if (prog === "env" && words.every(assigns)) {
    return { steps: [read("machine", "Checked", "Checking", "the environment")] };
  }
  if (prog === "caffeinate" && !words.length) return { steps: [raw(prog, args)] };
  return words;
}

function start(found: Found, at: At): Step[] {
  if (found.prog === undefined) return found.steps;
  return simple(found.prog, found.args, at);
}

/** The steps of a command that is an argument, such as `find -exec`. */
function nested(words: readonly string[], at: At): Step[] {
  return start(program(words, at.deep), { ...at, deep: at.deep + 1 });
}

function inside(at: At): Nested {
  return {
    simple: (prog, args) => simple(prog, [...args], { ...at, deep: at.deep + 1 }),
    words: (words) => nested(words, at),
    input: at.cmd.heredoc !== null || at.piped || at.cmd.stdin !== null,
    hidden: at.cmd.heredoc === null && (at.piped || at.cmd.stdin !== null),
  };
}

function lookedFor(words: readonly string[]): Step[] {
  const all = cutList(words);
  return all ? [read("machine", "Looked for", "Looking for", all)] : [];
}

// ---- one command -----------------------------------------------------------

/** Programs that only print, move or shape text around the real work. */
const HELPERS = new Set([
  "cd", "echo", "printf", "date", "pwd", "set", "unset", "export", "true", "false", ":", "exit", "return", "shift",
  "local", "declare", "typeset", "alias", "unalias", "shopt", "setopt", "unsetopt", "read", "test", "[", "[[", "break",
  "continue", "tr", "column", "fold", "paste", "rev", "tac", "seq", "yes", "basename", "dirname", "realpath", "readlink",
  "wait", "clear", "umask", "ulimit", "pushd", "popd", "fmt", "expand", "od", "hexdump", "let", "getopts", "readonly",
  "disown", "bg", "fg", "tput", "stty", "mktemp",
]);
const DELETERS = ["rm", "rmdir", "unlink", "trash", "shred"];
const ACCESS = ["chmod", "chown", "chgrp"];
const KILLERS = ["kill", "pkill", "killall"];
const TESTERS = ["pytest", "vitest", "jest", "mocha", "playwright", "ctest"];
const PACKAGERS = [
  "cargo", "npm", "pnpm", "yarn", "bun", "go", "uv", "pip", "pip3", "poetry", "brew", "npx", "bunx", "uvx", "pipx", "apt",
  "apt-get", "rustup",
];
const BUILDERS = ["make", "gmake", "cmake", "ninja", "gradle", "gradlew", "mvn", "xcodebuild", "swiftc"];
const SHELLS = ["bash", "sh", "zsh", "fish", "dash", "ksh"];

const VERSION_V = ["python", "python3", "curl", "wget", "ssh", "cargo", "rustc", "rustfmt", "pytest", "pip", "pip3", "uv", "tmux"];
const VERSION_WORD = ["java", "javac", "ffmpeg", "ffprobe", "xcodebuild", "convert", "magick"];
const VERSION_SMALL_V = [
  "node", "npm", "pnpm", "yarn", "bun", "ruby", "php", "lua", "perl", "make", "gmake", "mvn", "gradle", "gradlew",
  "tsc", "vitest", "jest",
];

/** Programs that run another one: `--help` can be for that one. */
const RUN_OTHERS = [
  "npx", "bunx", "uvx", "uv", "npm", "pnpm", "yarn", "bun", "poetry", "pipx", "xargs", "find", "fd", "ssh", "docker",
  "podman", "kubectl", "python", "python3", "node", "deno", "ruby", "perl", "php", "bash", "sh", "zsh", "tsx", "xcrun",
  "eval", "trap",
];

/** Does the command only ask for the version of `prog`? */
function asksVersion(prog: string, args: readonly string[]): boolean {
  if (args.length !== 1) return false;
  if (args[0] === "--version") return true;
  if (args[0] === "-version") return VERSION_WORD.includes(prog);
  return args[0] === "-V" ? VERSION_V.includes(prog) : args[0] === "-v" && VERSION_SMALL_V.includes(prog);
}

/** What one command does. Nothing for a helper. */
function simple(prog: string, given: string[], at: At): Step[] {
  if (HELPERS.has(prog)) return [];
  if (at.deep > DEEPEST) return [raw(prog, given)];
  if (asksVersion(prog, given)) return [read("machine", "Checked", "Checking", `the ${clip(prog, LONG)} version`)];
  const end = given.indexOf("--");
  const own = end < 0 ? given : given.slice(0, end);
  // After another option it can be a value: `git commit -m --help`.
  const asks = own.some((w, i) => w === "--help" && (i === 0 || !own[i - 1].startsWith("-")));
  if (asks && (given.length === 1 || !RUN_OTHERS.includes(prog) && !prog.startsWith("python3."))) {
    return [read("machine", "Checked", "Checking", `the help of ${clip(prog, LONG)}`)];
  }
  if (own.includes("--dry-run")) return [raw(prog, given)];
  // `chmod -x file`: a mode that looks like an option.
  const args = prog === "chmod" ? given.map((w) => (/^-[rwxXst]+$/.test(w) ? `a${w}` : w)) : given;
  const a = parse(prog, args);
  // An option that `options.json` does not list can change what the command does. The signals of
  // `kill` look like options, and no option of a test program changes that it runs the tests.
  if (known(prog) && !a.sure && prog !== "sysctl" && !KILLERS.includes(prog) && !TESTERS.includes(prog)) {
    if (DELETERS.includes(prog)) return [write("delete", "Deleted", "Deleting", "files")];
    if (ACCESS.includes(prog)) return [write("edit", "Changed", "Changing", "access of files")];
    return [raw(prog, args)];
  }
  return [...table(prog, args, a, at), ...a.outs.map(wrote)];
}

/** One group of programs. Null when the program is not in the group. */
type Group = (prog: string, args: string[], a: Args, at: At) => Step[] | null;

function table(prog: string, args: string[], a: Args, at: At): Step[] {
  for (const group of GROUPS) {
    const steps = group(prog, args, a, at);
    if (steps) return steps;
  }
  // A word that is no name, such as a variable.
  if (!PROGRAM_NAME.test(prog)) return [raw(prog, args)];
  return [write("script", "Ran", "Running", clip(prog, LONG))];
}

/** Programs that run other commands or have rules in a file of their own. */
const runners: Group = (prog, args, a, at) => {
  if (GREPS.includes(prog)) {
    return [a.has("--files") ? read("read", "Listed", "Listing", names(a.words, "the files here")) : search(prog, a, at)];
  }
  if (isLanguage(prog)) return script(prog.startsWith("python3.") ? "python3" : prog, args, inside(at));
  if (SHELLS.includes(prog)) return shell(prog, a, at);
  if (KILLERS.includes(prog)) return kill(prog, args);
  if (TESTERS.includes(prog)) return [tests(prog, args)];
  if (PACKAGERS.includes(prog)) return tool(prog, args, inside(at));
  if (BUILDERS.includes(prog)) return [build(prog, args, a)];
  switch (prog) {
    case "git": return git(args, a, at.cmd.heredoc, (g) => looksFor(g).text);
    case "gh": return gh(args, a);
    case "curl": return curl(args, a);
    case "wget": return [wget(args, a)];
    case "find": return find(args, at);
    case "fd": case "fdfind": return fd(args, a, at);
    case "eval": return run(args.join(" "), at.deep + 1);
    // The text runs later, but it runs.
    case "trap": {
      const text = (args[0] === "--" ? args[1] : args[0]) ?? "";
      return text.startsWith("-") ? [] : changes(run(text, at.deep + 1));
    }
    case "source": case ".": {
      const file = a.words[0];
      return file === undefined || file.endsWith("activate") ? [] : [write("script", "Ran", "Running", name(file))];
    }
    case "xargs": return nested(a.rest, { ...at, piped: true });
    case "xcrun": return xcrun(args, at);
    case "ssh": {
      const to = a.words[0];
      const host = to === undefined ? "a server" : clip(to.slice(to.lastIndexOf("@") + 1), LONG);
      const there = a.words.length > 1 ? a.words.slice(1).join(" ") : at.cmd.heredoc ?? "";
      return [write("web", "Connected to", "Connecting to", host), ...run(there, at.deep + 1)];
    }
    default: return null;
  }
};

/** Programs that show or shape the text of files. */
const readers: Group = (prog, args, a, at) => {
  const show = (words: readonly string[], none = "") => [read("read", "Read", "Reading", names(words, none))];
  switch (prog) {
    case "ls": case "tree": case "eza": case "exa":
      return [read("read", "Listed", "Listing", names(a.words, "this folder"))];
    case "cat": case "bat": case "batcat": case "less": case "more": case "nl": case "strings": case "tail": case "head":
    case "wc": case "cut": case "sort": case "uniq": case "zcat": case "base64": {
      if (prog === "uniq" && a.words.length > 1) return second(a.words);
      const files = a.words.filter((w) => w !== "-");
      if (prog === "base64") files.push(...a.values("-i", "--input").filter((w) => w !== "-"));
      if (!files.length && at.cmd.stdin !== null) files.push(at.cmd.stdin);
      return files.length ? show(files) : [];
    }
    case "sed": case "awk": case "gawk": case "mawk": case "jq": case "yq": return filters(prog, args, a, at);
    case "perl": {
      // Code that comes from another command: nobody sees it here.
      const step = perl(args, a);
      return [step.object === "some Perl" && a.words[0] === "-" && inside(at).hidden ? { ...step, raw: true } : step];
    }
    case "xxd":
      if (a.words.length > 1) return second(a.words);
      if (a.words.length && a.words[0] !== "-") return show(a.words);
      return at.cmd.stdin !== null ? show([at.cmd.stdin]) : [];
    case "plutil":
      return ["-p", "-lint"].includes(args[0]) && args.length > 1
        ? show(args.slice(1).filter((w) => !w.startsWith("-")), "a file")
        : [raw(prog, args)];
    case "pdftotext":
      return args.length > 1 && args[args.length - 1] === "-" && !args[args.length - 2].startsWith("-") ? show([args[args.length - 2]]) : [raw(prog, args)];
    case "mdfind": case "locate": {
      const text = prog === "locate"
        ? a.words[0]
        : args.find((w, i) => !w.startsWith("-") && (i === 0 || !["-onlyin", "-s"].includes(args[i - 1])));
      const q = text === undefined ? null : quote(text);
      return [q ? read("search", "Looked for", "Looking for", `files named ${q}`) : raw(prog, args)];
    }
    case "diff": case "cmp": case "colordiff": case "comm":
      return [read("read", "Compared", "Comparing", names(a.words.filter((w) => w !== "-"), "files"))];
    case "shasum": case "sha256sum": case "sha1sum": case "sha512sum": case "md5": case "md5sum": case "file": case "stat":
    case "nm": case "otool": case "readelf": {
      if (prog === "md5" && !a.words.length && a.has("-s")) return [raw(prog, args)];
      if (prog === "otool" && args.includes("-arch")) return [raw(prog, args)];
      const inspected = a.words.filter((w) => w !== "-");
      return !inspected.length && at.piped ? [] : [read("read", "Inspected", "Inspecting", names(inspected, "a file"))];
    }
    case "lipo":
      return [any(args, ["-info", "-archs", "-detailed_info"])
        ? read("read", "Inspected", "Inspecting", names(args.filter((w) => !w.startsWith("-")), "a file"))
        : raw(prog, args)];
    case "sqlite3": case "psql": case "mysql": return [database(prog, args, a, at.cmd, at.piped)];
    default: return null;
  }
};

/** `uniq in out`: the second file is the output. `-` and a device are none. */
function second([from, to]: readonly string[]): Step[] {
  if (to !== "-" && !device(to)) return [wrote(to)];
  return from === "-" ? [] : [read("read", "Read", "Reading", name(from))];
}

/** Programs that change files. */
const files: Group = (prog, args, a) => {
  const one = a.words.slice(0, 1);
  const edit = (past: string, now: string, object: string) => [write("edit", past, now, object)];
  if (DELETERS.includes(prog)) return [write("delete", "Deleted", "Deleting", names(a.words, "files"))];
  if (ACCESS.includes(prog)) {
    const after = a.words.slice(a.has("--reference") ? 0 : 1);
    return edit("Changed", "Changing", `access of ${names(after, "files")}`);
  }
  switch (prog) {
    case "mv": return [moved(a, "Moved", "Moving")];
    // `-n` and `--delete` of rsync are not in `options.json`.
    case "cp": case "scp": case "ditto": case "rsync": return [moved(a, "Copied", "Copying")];
    case "ln": return edit("Linked", "Linking", names(one, "a file"));
    case "mkdir": return edit("Made", "Making", `${distinct(a.words).length > 1 ? "folders" : "folder"} ${names(a.words, "")}`);
    case "touch": return edit("Made", "Making", names(a.words, "a file"));
    case "truncate": return edit("Changed", "Changing", names(a.words, "a file"));
    case "tee": {
      const to = a.words.filter((f) => !device(f));
      return to.length ? edit("Wrote", "Writing", names(to, "")) : [];
    }
    case "xattr":
      if (!a.has("-c", "-d", "-w")) {
        return [read("read", "Inspected", "Inspecting", names(a.words.slice(a.has("-p") ? 1 : 0), "a file"))];
      }
      return edit("Changed", "Changing", `access of ${names(a.words.slice(a.has("-w") ? 2 : a.has("-d") ? 1 : 0), "files")}`);
    case "patch": return edit("Applied", "Applying", "a patch");
    case "tar": return [tar(args, a)];
    case "zip": return edit("Packed", "Packing", names(one, "an archive"));
    case "unzip":
      return a.has("-l", "-t", "-v", "-Z", "-p", "-c", "-z")
        ? [read("read", "Read", "Reading", names(one, "an archive"))]
        : edit("Unpacked", "Unpacking", names(one, "an archive"));
    case "gzip": case "gunzip": case "bzip2": case "bunzip2": case "xz": case "unxz": case "zstd": case "unzstd": {
      if (a.has("-l", "-t", "--list", "--test")) return [read("read", "Read", "Reading", names(a.words, "an archive"))];
      if (!a.words.length) return [];
      if (a.has("-c", "--stdout", "--to-stdout")) return [read("read", "Read", "Reading", names(a.words, ""))];
      const open = prog.includes("un") || a.has("-d", "--decompress", "--uncompress");
      return open ? edit("Unpacked", "Unpacking", names(a.words, "")) : edit("Packed", "Packing", names(a.words, ""));
    }
    case "ffprobe": return [read("read", "Inspected", "Inspecting", "media")];
    case "ffmpeg": case "convert": case "magick": return edit("Processed", "Processing", "media");
    case "sips":
      return args[0] === "-g" || args[0] === "--getProperty" ? [read("read", "Inspected", "Inspecting", "media")] : edit("Processed", "Processing", "media");
    case "screencapture": return edit("Took", "Taking", "a screenshot");
    default: return null;
  }
};

/** Programs that check or format code. */
const code: Group = (prog, args, a) => {
  const checked = (what = "the code") => [read("test", "Checked", "Checking", what)];
  const formatted = [write("edit", "Formatted", "Formatting", "the code")];
  const fixed = [write("edit", "Fixed", "Fixing", "the code")];
  switch (prog) {
    case "tsc": return any(args, ["--clean", "--init", "-h", "--all", "--showConfig"]) ? [raw(prog, args)] : checked("types");
    case "mypy": case "pyright": case "flake8": case "pylint": case "shellcheck": return checked();
    case "eslint": return a.has("--fix") ? fixed : checked();
    case "prettier": return a.has("-w", "--write") ? formatted : checked();
    case "black": return a.has("--check", "--diff") ? checked() : formatted;
    case "ruff": {
      const sub = a.words[0];
      if (a.has("--add-noqa") || (sub !== "check" && sub !== "format")) return [raw(prog, args)];
      if (sub === "format") return a.has("--check", "--diff") ? checked() : formatted;
      return a.last("--fix", "--no-fix")?.name === "--fix" && !a.has("--diff") ? fixed : checked();
    }
    case "gofmt": return args.includes("-w") ? formatted : checked();
    case "rustfmt":
      if (args.some((w) => /^(--emit|--print-config|-h$|-V$)/.test(w))) return [raw(prog, args)];
      return args.includes("--check") ? checked() : formatted;
    default: return null;
  }
};

const SETTINGS: Record<string, (args: readonly string[], a: Args) => boolean> = {
  sysctl: (_, a) => a.sure && !a.words.some((w) => w.includes("=")),
  launchctl: ([first]) => [
    "list", "print", "print-cache", "print-disabled", "blame", "version", "managername", "managerpid", "manageruid",
    "hostinfo", "help", "error", "getenv", "dumpstate", "procinfo", "plist",
  ].includes(first),
  defaults: (args) => {
    const verb = args[args[0] === "-currentHost" ? 1 : args[0] === "-host" ? 2 : 0];
    return ["read", "read-type", "domains", "find", "help"].includes(verb)
      || (verb === "export" && args[args.length - 1] === "-");
  },
  pmset: ([first]) => first === undefined || first === "-g" || first === "-h",
  scutil: ([first, next]) => ["--get", "--dns", "--proxy", "--nwi", "-r"].includes(first)
    || (first === "--nc" && ["list", "status", "show", "statistics"].includes(next)),
  "xcode-select": (args) => args.every((w) => ["-p", "--print-path", "-v", "--version", "-h", "--help"].includes(w)),
};

const GPU_READS = ["-L", "-q", "-i", "-l", "-a", "-x", "-d"];

/** Programs that look at the machine and its processes. */
const machine: Group = (prog, args, a) => {
  const checked = (what: string) => [read("machine", "Checked", "Checking", what)];
  const first = args[0] ?? "";
  if (Object.hasOwn(SETTINGS, prog)) {
    return SETTINGS[prog](args, a) ? checked("this machine") : [write("machine", "Changed", "Changing", "system settings")];
  }
  switch (prog) {
    case "ps": case "pgrep": case "top": case "htop": case "jobs":
      return [read("process", "Checked", "Checking", "what is running")];
    case "ss":
      if (args.some((w) => w === "--kill" || /^-[^-]*K/.test(w))) return [raw(prog, args)];
      return [read("process", "Checked", "Checking", "open ports and files")];
    case "lsof": case "netstat": return [read("process", "Checked", "Checking", "open ports and files")];
    case "sleep": return [read("wait", "Waited", "Waiting", waitTime(first))];
    case "df": case "du": return checked("disk space");
    case "uname": case "sw_vers": case "system_profiler": case "uptime": case "vm_stat": case "free": case "ioreg":
    case "whoami": case "id": case "nproc": case "memory_pressure":
      return checked("this machine");
    // `arch -arm64 cmd` runs the command.
    case "arch": return args.length ? [raw(prog, args)] : checked("this machine");
    case "hostname":
      return args.every((w) => ["-s", "-f", "-d", "-i", "-I", "-A", "-y", "--fqdn", "--short", "--all-ip-addresses"].includes(w))
        ? checked("this machine")
        : [raw(prog, args)];
    case "nvidia-smi": {
      const reads = args.every((w) => !w.startsWith("-") || GPU_READS.includes(w) || /^--(query|format|id|loop)/.test(w));
      return reads ? checked("this machine") : [raw(prog, args)];
    }
    case "printenv": return checked("the environment");
    case "which": case "type": case "whereis": case "hash": return lookedFor(a.words);
    case "open": case "xdg-open":
      return [write("process", "Opened", "Opening", names(a.words, name(a.value("-a", "-b") ?? "a file")))];
    case "docker": case "podman": case "docker-compose": case "kubectl": return [containers(prog, args, a)];
    case "codesign": {
      const signs = args.some((w) => w.startsWith("--sign") || w === "--remove-signature" || /^-[fvd]*s[fsvd]*$/.test(w));
      const reads = args.some((w) => w === "--verify" || w === "--display" || /^-(v+$|d)/.test(w));
      return reads && !signs ? [read("read", "Checked", "Checking", "the code signature")] : [raw(prog, args)];
    }
    case "security":
      return !(first.startsWith("list-") && args.includes("-s")) && ["find-", "list-", "show-", "dump-"].some((p) => first.startsWith(p)) ? checked("the keychain") : [raw(prog, args)];
    case "powershell": case "pwsh": case "cmd": case "cmd.exe": return [raw(prog, args)];
    default: return null;
  }
};

const GROUPS: Group[] = [runners, readers, files, code, machine];

/** "5 s", "2 min". Empty for a time that is no plain number (`$n`, `5m`, `infinity`). */
function waitTime(text: string): string {
  if (text.length > 15 || !/^(\d+\.?\d*|\.\d+)$/.test(text)) return "";
  const n = Number(text);
  if (n > 0 && n < 0.001) return "";
  return n >= 60 ? `${Math.round(n / 60)} min` : `${n} s`;
}

// ---- read and search -------------------------------------------------------

function search(prog: string, a: Args, at: At): Step {
  const { text, at: places } = looksFor(a);
  const { stdin, heredoc } = at.cmd;
  const none = recursive(prog, a) ? "the files here"
    : stdin !== null ? name(stdin)
      : heredoc !== null ? "some text"
        : at.piped ? "the output" : "the files here";
  const where = names(places, none);
  return read("search", "Searched", "Searching", text ? `${where} for ${text}` : where);
}

function filters(prog: string, args: string[], a: Args, at: At): Step[] {
  const words = a.words.filter((w) => w !== "-");
  const inPlace = prog === "sed" ? a.has("-i", "-I", "--in-place")
    : prog === "yq" ? a.has("-i", "--inplace")
      : prog !== "jq" && a.values("-i", "--include").includes("inplace");
  const fromFile = a.has("-f", "--file", "--from-file");
  const given = prog === "sed" ? a.values("-e", "--expression") : [];
  // `sed -i '' 's/a/b/' x` on macOS: the empty word is the end of the backup name.
  if (inPlace && prog === "sed" && words[0] === "") words.shift();
  // `sed -i .bak 's/a/b/' x` on macOS: the first word is the end of the backup name.
  if (inPlace && prog === "sed" && !given.length && !fromFile && words.length > 2 && /^(~|\.[A-Za-z0-9._~]*|[A-Za-z]{2,})$/.test(words[0])) {
    words.shift();
  }
  if (prog === "yq" && ["eval", "e", "eval-all", "ea"].includes(words[0])) words.shift();
  const texts = fromFile ? [] : given.length ? given : words.slice(0, 1);
  const awk = prog.endsWith("awk");
  const paths = (fromFile || given.length ? words : words.slice(1)).filter((f) => f && (f === "{}" || !/[{;]/.test(f)) && !(awk && assigns(f)));
  // The text of a `sed` or `awk` program can write files and start programs.
  const writes = prog === "sed" ? sedWrites : awk ? awkWrites : null;
  if (writes && (fromFile || texts.some(writes))) return [raw(prog, args)];
  if (inPlace) return [write("edit", "Edited", "Editing", names(paths, "a file"))];
  if (!paths.length && at.cmd.stdin !== null) paths.push(at.cmd.stdin);
  return paths.length ? [read("read", "Read", "Reading", names(paths, ""))] : [];
}

function perl(args: string[], a: Args): Step {
  // `perl -pi -e 'code' files`: the files come after the code.
  const inline = a.has("-e", "-E");
  if (a.has("-i") || (inline && a.rest.some((w) => /^-[0-9acfhlnpsSTtuUvwWX]*i/.test(w)))) {
    const after: string[] = [];
    for (let i = a.value("-e", "-E") === undefined ? 1 : 0; i < a.rest.length; i++) {
      // `-e`, `-pe`. But `-Mlocale` is a module.
      if (/^-[0-9acfhlnpsSTtuUvwWX]*[eE]$/.test(a.rest[i]) || ["-I", "-M", "-m"].includes(a.rest[i])) i += 1;
      else if (!a.rest[i].startsWith("-")) after.push(a.rest[i]);
    }
    return write("edit", "Edited", "Editing", names(inline ? after : a.words.slice(1), "a file"));
  }
  // `perl -` reads the code from its input.
  if (inline || a.words[0] === "-") return write("script", "Ran", "Running", "some Perl");
  return a.words.length ? write("script", "Ran", "Running", name(a.words[0])) : raw("perl", args);
}

/** "files named “notes”", ".rs files", "files in src". */
function wanted(named: readonly string[], folders: readonly string[]): string {
  const bare = (n: string) => trimStartOf(trimEndOf(n, "*"), "*");
  const text = named.find((n) => trim(bare(n)));
  if (text === undefined) return `files in ${names(folders, "this folder")}`;
  if (/^\*\.[\p{Alphabetic}\p{N}]+$/u.test(text)) return `${text.slice(1)} files`;
  // `*notes*` is "notes", but `*.*` and `.*` stay.
  const q = quote(/[\p{Alphabetic}\p{N}]/u.test(text) ? bare(text) : text);
  return q ? `files named ${q}` : "files";
}

const FIND_ALONE = new Set([
  "(", ")", "\\(", "\\)", "!", "-not", "-o", "-or", "-a", "-and", ",", "-prune", "-print", "-print0", "-ls", "-empty",
  "-quit", "-true", "-false", "-depth", "-mount", "-xdev", "-daystart", "-follow", "-nouser", "-nogroup", "-readable",
  "-writable", "-executable", "-noleaf", "-ignore_readdir_race",
]);
const FIND_NAMES = ["-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename"];
const FIND_VALUES = new Set([
  ...FIND_NAMES, "-regex", "-iregex", "-type", "-xtype", "-maxdepth", "-mindepth", "-size", "-mtime", "-mmin", "-ctime",
  "-cmin", "-atime", "-amin", "-Btime", "-Bmin", "-newer", "-anewer", "-cnewer", "-newermt", "-newerct", "-newerat",
  "-newerBt", "-perm", "-user", "-group", "-uid", "-gid", "-links", "-inum", "-samefile", "-lname", "-ilname", "-flags",
  "-fstype", "-regextype", "-printf", "-used", "-context",
]);

function find(args: string[], at: At): Step[] {
  let i = 0;
  while (["-L", "-H", "-P", "-E", "-X", "-x", "-s", "-d"].includes(args[i])) i += 1;
  const from = i;
  while (i < args.length && !args[i].startsWith("-") && !["(", ")", "!", ",", "\\(", "\\!"].includes(args[i])) i += 1;
  const folders = args.slice(from, i);
  // Each test with its value.
  const tested: string[][] = [];
  const done: Step[] = [];
  while (i < args.length) {
    const w = args[i];
    let next = i + 1;
    if (FIND_VALUES.has(w)) {
      next += 1;
    } else if (w === "-delete") {
      done.push(write("delete", "Deleted", "Deleting", "files that match"));
    } else if (["-exec", "-execdir", "-ok", "-okdir"].includes(w)) {
      const ends = (at: number) => args[at] === ";" || args[at] === "\\;" || (args[at] === "+" && args[at - 1] === "{}");
      while (next < args.length && !ends(next)) next += 1;
      done.push(...changes(nested(args.slice(i + 1, next), at)));
      next += 1;
    } else if (["-fprint", "-fprint0", "-fls"].includes(w) && next < args.length) {
      if (!device(args[next])) done.push(wrote(args[next]));
      next += 1;
    } else if (!FIND_ALONE.has(w)) {
      return [raw("find", args)];
    }
    tested.push(args.slice(i, next));
    i = next;
  }
  return done.length ? done : [read("search", "Looked for", "Looking for", wanted(foundNames(tested), folders))];
}

/**
 * One open group of `find`: the names of the group, of the part since `-o`, and if that part
 * prunes. A name with `no` is refused. `not` turns the next test or group around.
 */
type FindName = { name: string; no: boolean };
type FindGroup = { all: FindName[]; part: FindName[]; prunes: boolean; not: boolean };

/** The names that `find` looks for: not the ones it skips (`-prune`) or refuses (`!`). */
function foundNames(tested: readonly string[][]): string[] {
  const group = (): FindGroup => ({ all: [], part: [], prunes: false, not: false });
  const endPart = (g: FindGroup) => {
    if (!g.prunes) g.all.push(...g.part);
    g.part = [];
    g.prunes = false;
  };
  const closed: FindGroup[] = [];
  let g = group();
  const leave = () => {
    const inner = g;
    endPart(inner);
    g = closed.pop() ?? group();
    const not = g.not;
    g.part.push(...inner.all.map((n) => ({ name: n.name, no: n.no !== not })));
    g.not = false;
  };
  for (const [test, value] of tested) {
    if (test === "(" || test === "\\(") {
      closed.push(g);
      g = group();
    } else if (test === ")" || test === "\\)") {
      if (closed.length) leave();
      else g.not = false;
    } else if (test === "!" || test === "-not") {
      g.not = !g.not;
    } else if (test === "-o" || test === "-or" || test === ",") {
      endPart(g);
    } else if (test === "-prune") {
      g.prunes = true;
    } else {
      if (FIND_NAMES.includes(test) && value !== undefined) g.part.push({ name: value, no: g.not });
      g.not = false;
    }
  }
  while (closed.length) leave();
  endPart(g);
  return g.all.filter((n) => !n.no).map((n) => n.name);
}

function fd(args: string[], a: Args, at: At): Step[] {
  if (a.has("-x", "-X", "--exec", "--exec-batch")) {
    const done = a.value("-x", "-X", "--exec", "--exec-batch") === undefined ? changes(nested(a.rest, at)) : [raw("fd", args)];
    if (done.length) return done;
  }
  const ends = a.values("-e", "--extension").map((e) => `.${trimStartOf(e, ".")}`);
  const folders = [...a.values("--search-path", "--base-directory"), ...a.words.slice(1)];
  const text = a.words[0] ?? "";
  const object = trimEndOf(text, "*") !== "" && text !== "." ? wanted([text], folders)
    : ends.length ? `${list(ends, "")} files` : wanted([], folders);
  return [read("search", "Looked for", "Looking for", object)];
}

// ---- files and processes ---------------------------------------------------

function moved(a: Args, past: string, now: string): Step {
  const target = a.value("-t", "--target-directory");
  const from = target === undefined ? a.words.slice(0, -1) : a.words;
  const to = target ?? a.words[a.words.length - 1];
  if (!from.length || to === undefined) return write("edit", past, now, "files");
  const [what, where] = [names(from, "files"), name(to)];
  // The target of `-t` is always a folder.
  if (what !== where || target !== undefined) return write("edit", past, now, `${what} to ${where}`);
  // `cp a/x.txt b/x.txt`: the folder says more.
  const path = trimEndOf(slashes(to), "/");
  const slash = path.lastIndexOf("/");
  // `cp a/x b/x/`: the target is a folder.
  if (slashes(to).endsWith("/")) return write("edit", past, now, `${what} to folder ${where}`);
  const folder = slash < 0 ? what : name(path.slice(0, slash));
  return write("edit", past, now, folder === what ? what : `${what} to ${folder}`);
}

const TAR_MODES: Array<[string, string]> = [
  ["x", "extract"], ["x", "get"], ["c", "create"], ["t", "list"], ["r", "append"], ["u", "update"],
];

function tar(args: string[], a: Args): Step {
  // `tar xf a.tar`: the letters have no dash, and their values follow in order.
  const old = args.length && /^[A-Za-z]*$/.test(args[0]) ? args[0] : null;
  let mode: string;
  let file: string | undefined;
  if (old !== null) {
    mode = old;
    const place = Array.from(old).filter((c) => "fCTXbIgHNKLVs".includes(c)).indexOf("f");
    file = (place < 0 ? undefined : args[place + 1]) ?? a.values("-f", "--file").pop();
  } else {
    mode = TAR_MODES.filter(([s, l]) => a.has(`-${s}`, `--${l}`)).map(([s]) => s).join("");
    file = a.values("-f", "--file").pop();
  }
  const what = file === undefined || file === "-" ? "an archive" : name(file);
  if (mode.includes("x") && (old?.includes("O") || a.has("-O", "--to-stdout"))) return read("read", "Read", "Reading", what);
  const kinds = [mode.includes("x"), mode.includes("c"), mode.includes("t"), /[ru]/.test(mode)];
  if (kinds.filter(Boolean).length !== 1 || kinds[3]) return raw("tar", args);
  if (kinds[0]) return write("edit", "Unpacked", "Unpacking", what);
  return kinds[1] ? write("edit", "Packed", "Packing", what) : read("read", "Read", "Reading", what);
}

function kill(prog: string, args: string[]): Step[] {
  // `-9` and `-KILL` name the signal.
  const names = prog === "kill" ? /^-([0-9]+|[A-Za-z]{2}[A-Za-z0-9]*)$/ : /^-([0-9]+|[A-Z]{2}[A-Z0-9]*)$/;
  const signal = (w: string) => names.test(w);
  // After `--`, `-123` is a group of processes.
  const end = args.includes("--") ? args.indexOf("--") : args.length;
  const a = parse(prog, args.filter((w, i) => i > end || !signal(w)));
  if (args.slice(0, end).includes("-0") || a.value("-s", "-n", "--signal") === "0") return [];
  if ((prog === "kill" && a.has("-l", "-L")) || (prog === "killall" && a.has("-l"))) return [read("process", "Listed", "Listing", "signals")];
  const none = a.words.length > 1 ? "processes" : "a process";
  const who = a.sure && prog !== "kill" ? a.words.filter((w) => !/^[$%`]/.test(w) && !digits(w)) : [];
  return [write("process", "Stopped", "Stopping", list(who.map((w) => clip(trimStartOf(trimEndOf(w, '"'), '"'), LONG)), none))];
}

function shell(prog: string, a: Args, at: At): Step[] {
  // `bash +x file`
  if (a.words[0]?.startsWith("+")) return [raw(prog, a.words)];
  const checks = a.has("-n", "--no-execute");
  // Only a check of the text: nothing runs.
  if (checks && (!a.words.length || a.words[0] === "-" || a.has("-c", "--command"))) return [read("test", "Checked", "Checking", "a shell script")];
  if (prog === "fish" && a.has("-c", "--command")) return run(a.value("-c", "--command") ?? a.rest[0] ?? "", at.deep + 1);
  // `bash -` reads its input.
  const first = a.words[0] === "-" ? undefined : a.words[0];
  // `bash -c "cmd"`: the steps of the text.
  if (first !== undefined && a.has("-c")) return run(first, at.deep + 1);
  if (first !== undefined && checks) return [read("test", "Checked", "Checking", name(first))];
  if (first !== undefined && !a.has("-s")) return [write("script", "Ran", "Running", name(first))];
  const steps = at.cmd.heredoc === null ? [] : run(at.cmd.heredoc, at.deep + 1);
  return steps.length ? steps : [{ ...write("script", "Ran", "Running", "a shell script"), raw: true }];
}

/** `xcrun` finds a developer tool and runs it. */
function xcrun(args: string[], at: At): Step[] {
  const [first, ...rest] = args;
  if (first === undefined) return [raw("xcrun", args)];
  if (/^--?show-/.test(first)) return [read("machine", "Checked", "Checking", "this machine")];
  if (["--find", "-find", "-f"].includes(first) && args.length === 2) return lookedFor(rest);
  if ((first === "--sdk" || first === "-sdk") && rest.length > 1) return xcrun(rest.slice(1), { ...at, deep: at.deep + 1 });
  if (first === "simctl" && rest[0] === "list") return [read("machine", "Checked", "Checking", "the simulators")];
  if (known(first) || ["swift", "swiftc", "lipo", "codesign"].includes(first)) {
    return simple(first, rest, { ...at, deep: at.deep + 1 });
  }
  return [raw("xcrun", args)];
}

const COMPOSE_READS = ["ps", "logs", "images", "top", "ls", "version"];
const CONTAINER_READS = ["ps", "images", "logs", "inspect", "version", "info", "stats", "top", "port", "history", "events"];
const CLUSTER_READS = ["get", "describe", "logs", "version", "explain", "top", "cluster-info", "api-resources"];

function containers(prog: string, args: string[], a: Args): Step {
  const sub = a.words[0] ?? "";
  const rest = a.rest.slice(1);
  // `kubectl config --kubeconfig x view`
  const config = parse("kubectl", rest);
  const next = (prog === "kubectl" ? config.words : rest)[0] ?? "";
  const checked = (what: string) => read("machine", "Checked", "Checking", what);
  let reads: boolean;
  if (prog === "docker-compose" && sub === "ls") {
    reads = true;
  } else if (prog === "kubectl") {
    reads = CLUSTER_READS.includes(sub)
      || (sub === "config" && config.sure && ["view", "current-context", "get-contexts"].includes(next));
  } else if (sub === "compose" && prog !== "docker-compose") {
    const c = parse("docker-compose", rest);
    const what = c.words[0] ?? (c.has("--version") ? "version" : "");
    return c.sure && COMPOSE_READS.includes(what) ? checked(`${prog} compose ${what}`) : raw(prog, args);
  } else {
    const groups = ["image", "container", "volume", "network", "context", "system"];
    reads = CONTAINER_READS.includes(sub)
      || (groups.includes(sub) && ["ls", "list", "inspect", "history", "df", "logs", "ps", "show"].includes(next));
  }
  return reads ? checked(`${prog} ${sub}`) : raw(prog, args);
}

/** The step of a command that has only helpers: `echo hi`, `date; pwd`. */
export function onlyHelpers(command: string, deep = 0): Step | null {
  for (const cmd of (pipelines(command) ?? []).flat()) {
    const { prog } = program(cmd.words, 0);
    if (prog === undefined) {
      // `x=$(date)`
      for (const sub of deep < DEEPEST ? cmd.subs : []) {
        const step = onlyHelpers(sub, deep + 1);
        if (step) return step;
      }
      continue;
    }
    if (["cd", "pwd", "pushd", "popd"].includes(prog)) return read("read", "Checked", "Checking", "the folder");
    if (prog === "date") return read("machine", "Checked", "Checking", "the time");
    if (["echo", "printf", "cat"].includes(prog)) return read("script", "Printed", "Printing", "some text");
    return read("script", "Ran", "Running", "a shell command");
  }
  return null;
}
