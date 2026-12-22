/** What package managers, build tools and test programs do. */
import { known, parse, type Args } from "./options";
import { any, clip, LONG, list, name, names, raw, read, trimStartOf, write, wrote, type Step } from "./steps";

/** Runs the table again for a command in a command: `npx tsc`, `poetry run pytest`. */
export type Nested = {
  /** `prog` and its arguments. */
  simple: (prog: string, args: readonly string[]) => Step[];
  /** Words that can start with `sudo` or `NAME=value`. */
  words: (words: readonly string[]) => Step[];
  /** The command gets text on its input. */
  input: boolean;
  /** That text comes from another command or a file, so nobody sees it here. */
  hidden: boolean;
};

// ---- tests -----------------------------------------------------------------

export function testFiles(words: readonly string[]): string {
  // `./tests/./` is `tests`.
  const short = (w: string) =>
    (w.startsWith("/") ? "/" : "") + w.split("::", 1)[0].split("/").filter((p) => p !== "" && p !== ".").join("/");
  const files = words.filter((w) => /[./]/.test(w)).map(short).filter((w) => !["", "tests", "test"].includes(w));
  return files.length ? `tests in ${names(files, "")}` : "the tests";
}

const ranTests = (what = "the tests") => read("test", "Ran", "Running", what);
const checkedCode = (what = "the code") => read("test", "Checked", "Checking", what);
const checkedPackages = (what = "packages") => read("package", "Checked", "Checking", what);

export function tests(prog: string, args: readonly string[]): Step {
  const a = parse(prog, args);
  // `mocha -u` has a value: it is not an update of snapshots.
  const updates = (a.has("-u") && a.value("-u") === undefined) || a.has("--update", "--update-snapshots", "--updateSnapshot");
  if (a.has("-h", "--fixtures", "--markers", "--version", "--help", "--clearCache", "--showConfig", "--show-config")
    || ((prog === "vitest" || prog === "jest") && a.has("-v"))) {
    return raw(prog, args);
  }
  const lists = a.has("--collect-only", "--collectonly", "--co", "--listTests", "--list", "--show-only")
    || (prog === "ctest" && a.has("-N")) || (prog === "vitest" && a.words[0] === "list");
  if (lists) return read("test", "Listed", "Listing", "the tests");
  if (updates || (prog === "playwright" && a.words[0] !== "test")) return raw(prog, args);
  return ranTests(a.sure ? testFiles(a.words) : undefined);
}

function bunTests(rest: readonly string[]): Step {
  const a = parse("bun test", rest);
  if (a.has("-u", "--update-snapshots", "-h", "--help", "--version")) return raw("bun test", rest);
  return ranTests(a.sure ? testFiles(a.words) : undefined);
}

// ---- builds ----------------------------------------------------------------

const built = (what: string) => write("build", "Built", "Building", what);

/** A build tool: the names of what it makes decide. */
export function build(prog: string, args: readonly string[], a: Args): Step {
  if (known(prog) && !a.sure) return raw(prog, args);
  switch (prog) {
    case "make": case "gmake": {
      const targets = a.words.filter((w) => !w.includes("="));
      return targets.length ? write("build", "Ran", "Running", clip(`make ${targets.join(" ")}`, LONG)) : built("the project");
    }
    case "cmake": return args.some((w) => /^(-[EPhN]|-version|--install|--open|(-L|--version|--help|--system-information|--list).*)$/s.test(w)) ? raw(prog, args) : built("the project");
    case "swiftc":
      return args.some((w) => /^(-h|--?help|--?version|-print.*)$/s.test(w)) ? raw(prog, args) : built("the app");
    case "xcodebuild": {
      // `-scheme test`: the value of an option is no action.
      const takes = [
        "-project", "-workspace", "-scheme", "-target", "-configuration", "-destination", "-sdk", "-arch",
        "-derivedDataPath", "-resultBundlePath", "-archivePath", "-exportPath", "-exportOptionsPlist", "-xcconfig",
        "-toolchain", "-testPlan", "-jobs", "-xctestrun", "-parallel-testing-enabled",
        "-parallel-testing-worker-count", "-maximum-parallel-testing-workers",
        "-maximum-concurrent-test-simulator-destinations", "-destination-timeout", "-enableCodeCoverage",
        "-resultBundleVersion", "-clonedSourcePackagesDirPath", "-test-iterations", "-testLanguage", "-testRegion",
        "-enableAddressSanitizer", "-enableThreadSanitizer", "-enableUndefinedBehaviorSanitizer",
        "-localizationPath", "-exportLanguage", "-framework", "-library", "-headers", "-output",
      ];
      const actions = args.filter((_, i) => !takes.includes(args[i - 1]));
      if (any(actions, ["-list", "-showBuildSettings", "-showsdks", "-showdestinations", "-checkFirstLaunchStatus"])) {
        return read("machine", "Checked", "Checking", "the Xcode project");
      }
      if (any(actions, ["clean", "archive", "install", "-exportArchive", "-runFirstLaunch", "-license", "-downloadPlatform", "-downloadComponent", "-help", "-usage", "-version"])) {
        return raw(prog, args);
      }
      return any(actions, ["test", "test-without-building"]) ? ranTests() : built("the app");
    }
    default: {
      const quiet = ["-q", "--quiet", "--info", "--offline", "--no-daemon"];
      const goals = args.filter((w) => !w.startsWith("-")).map((w) => (prog === "mvn" ? w : w.slice(w.lastIndexOf(":") + 1)));
      if ((!goals.length && args.length) || args.some((w) => w.startsWith("-") && !quiet.includes(w))) return raw(prog, args);
      if (goals.every((g) => /^(build|package|all|classes|jar|(assemble|compile)[^:]*)$/.test(g))) return built("the app");
      return goals.every((g) => /^(test|check|verify|test.*Test)$/s.test(g)) ? ranTests() : raw(prog, args);
    }
  }
}

/** `NAME=value`, `NAME+=value`, `NAME[0]=value`. */
export function assigns(w: string): boolean {
  return /^[A-Za-z_][A-Za-z0-9_]*(\[.*\])?\+?=/s.test(w);
}

// ---- packages --------------------------------------------------------------

/** The version part of `pkg@latest` says nothing. */
function packageName(given: string): string {
  // `npx ./tools/@scope/x.js`: a path has no version. But `x@github:a/b` has one.
  // `x@github:a/b` and `@s/x@https://a.com/b.tgz` name the package first.
  const named = /^(@[^@/:+]*\/[^@/:+]*|[^@/:+]+)@(?![^:]*\.[^:]*:)/.exec(given);
  if (named) return named[1].replace(/^([^=<>~![;]+)[=<>~![;].*$/s, "$1");
  const scheme = given.indexOf("://");
  if (scheme >= 0) {
    // `git+https://me@a.com/b/black.git@feature/x`: the ref comes after the path.
    const path = given.slice(scheme + 3).replace(/^[^/]*\/?/, "").split(/[@#]/, 1)[0].replace(/\/+$/, "");
    return path.slice(path.lastIndexOf("/") + 1).replace(/(\.git)+$/, "");
  }
  if (/^[^@]*\//.test(given)) return given.slice(given.lastIndexOf("/") + 1);
  // `requests==2.31`, `rich[all]>=13`
  const end = given.search(/[=<>~![;]/);
  const p = end > 0 ? given.slice(0, end) : given;
  const at = p.indexOf("@", 1);
  return at < 0 ? p : p.slice(0, at);
}

/** A script of `package.json`. */
function packageScript(script: string, rest: readonly string[]): Step {
  const plain = !rest.some((w) => w === "-u" || (w !== "--fix-dry-run" && /^--(fix|write|update)/.test(w)));
  if (script === "build") return built("the app");
  if (plain && ["test", "tests", "test:unit", "test:ci"].includes(script)) return ranTests();
  if (plain && ["lint", "typecheck", "type-check", "check", "tsc", "format:check"].includes(script)) return checkedCode();
  return write("script", "Ran", "Running", clip(script, LONG));
}

/** One command of a package manager. */
type Call = {
  prog: string;
  /** All arguments, for the raw text. */
  args: readonly string[];
  /** The options before the subcommand, and the words. */
  a: Args;
  /** "install". */
  sub: string;
  /** The arguments after it. */
  rest: string[];
};

const NODE = ["npm", "pnpm", "yarn", "bun"];

/** Package managers. */
export function tool(prog: string, given: readonly string[], nested: Nested): Step[] {
  // `cargo +nightly test`
  const args = prog === "cargo" && given[0]?.startsWith("+") ? given.slice(1) : given;
  const a = parse(prog, args);
  if (known(prog) && !a.sure) return [raw(prog, given)];
  const sub = a.words[0] ?? "";
  const rest = a.words.length ? a.rest.slice(1) : [];
  const call: Call = { prog, args: given, a, sub, rest };
  if (sub === "version" && !rest.length) return [read("machine", "Checked", "Checking", `the ${prog} version`)];
  const own = prog === "cargo" || prog === "go" || prog === "rustup"
    ? compiled(call)
    : runs(call, nested) ?? (NODE.includes(prog) ? node(call, nested) : null) ?? (prog === "uv" ? uv(call, nested) : null);
  if (own) return own;
  return [manage(call)];
}

/** Steps that all package managers have in common. */
function manage({ prog, args, sub, rest }: Call): Step {
  if (["brew", "cargo"].includes(prog) && rest.includes("-n")) return raw(prog, args);
  // `apt install -s`: apt only shows what it would do.
  if (["apt", "apt-get"].includes(prog) && rest.some((w) => /^(-[A-Za-z]*s[A-Za-z]*|--simulate|--just-print|--no-act|--recon)$/.test(w))) return raw(prog, args);
  const change = (past: string, now: string) => write("package", past, now, packages(prog, rest));
  if (sub === "install" && rest.includes("--list")) return checkedPackages();
  switch (sub) {
    case "install": case "i": case "add": case "in": case "reinstall": return change("Installed", "Installing");
    case "ci": return NODE.includes(prog) ? write("package", "Installed", "Installing", "packages") : raw(prog, args);
    case "get": return prog === "go" ? change("Installed", "Installing") : raw(prog, args);
    case "upgrade": case "update": case "up": return change("Updated", "Updating");
    case "uninstall": case "remove": case "rm": case "un": return change("Removed", "Removing");
    case "publish": return write("package", "Published", "Publishing", "the package");
    case "ls": case "list": case "ll": case "show": case "view": case "info": case "outdated": case "why": case "explain":
    case "search": case "freeze": case "tree": case "desc": case "deps": case "leaves": case "help": case "":
      return prog === "cargo" || prog === "go" ? raw(prog, args) : checkedPackages();
    case "index": case "check": case "inspect": return prog.startsWith("pip") ? checkedPackages() : raw(prog, args);
    default: return raw(prog, args);
  }
}

/** The packages that an install names. */
function packages(prog: string, rest: readonly string[]): string {
  const python = ["pip", "pip3", "uv", "poetry", "pipx"].includes(prog);
  const a = parse(prog === "cargo" ? "cargo install" : python ? "pip install" : "npm install", rest);
  if (!a.sure) return "packages";
  // `brew install python@3.12` names the formula. `go get a.org/x/tools@v1` has a path.
  const paths = prog === "go" || prog === "brew";
  const short = (w: string) =>
    prog === "brew" ? w.slice(w.lastIndexOf("/") + 1) : packageName(prog === "go" ? w.split("@", 1)[0].replace(/\/v[0-9]+$/, "") : w);
  const all = a.words
    .filter((w) => w.startsWith("@") || (!/^[.~$]/.test(w) && (paths || !w.includes("/") || w.includes("://") || /^[^/@]+@(?![^:]*\.[^:]*:)/.test(w))))
    .map((w) => clip(short(w), LONG))
    .filter((w) => w);
  return list(all, "packages");
}

/** `npx tsc`, `pipx run x`, `poetry run x`, `poetry build`. */
function runs({ prog, args, sub, rest }: Call, nested: Nested): Step[] | null {
  if (["npx", "bunx", "uvx"].includes(prog)) return sub ? nested.simple(packageName(sub), rest) : [raw(prog, args)];
  if ((prog === "pipx" && sub === "run") || (prog === "uv" && sub === "x")) {
    return rest.length && !rest[0].startsWith("-") ? nested.simple(packageName(rest[0]), rest.slice(1)) : [raw(prog, args)];
  }
  if (prog === "poetry" && sub === "run") return rest.length ? nested.words(rest) : [raw(prog, args)];
  if (prog === "poetry" && sub === "build") return [built("the package")];
  return null;
}

/** What npm, pnpm, yarn and bun have of their own. */
function node({ prog, args, a, sub, rest }: Call, nested: Nested): Step[] | null {
  const bun = prog === "bun";
  if (bun ? sub === "x" : sub === "exec" || sub === "dlx") {
    const r = parse("npx", rest);
    return r.sure && r.words.length ? nested.simple(packageName(r.words[0]), r.rest.slice(r.rest[1] === "--" ? 2 : 1)) : [raw(prog, args)];
  }
  if (bun && sub === "test") return [bunTests(rest)];
  if (!bun && (sub === "test" || sub === "t")) return [packageScript("test", rest)];
  if (sub === "run" || sub === "run-script") {
    const r = parse(prog, rest);
    if (!r.sure) return [raw(prog, args)];
    const script = r.words[0];
    if (script === undefined) return [read("package", "Listed", "Listing", "scripts")];
    const file = bun && /[./]/.test(script);
    return [file ? write("script", "Ran", "Running", name(script)) : packageScript(script, rest)];
  }
  if ((prog === "pnpm" || prog === "yarn") && ["build", "lint", "typecheck", "check"].includes(sub)) {
    return [packageScript(sub, rest)];
  }
  if (prog === "yarn" && !sub) return [write("package", "Installed", "Installing", "packages")];
  if (bun && !sub && !a.has("-e", "-p", "--eval", "--print")) return [raw(prog, args)];
  if (bun && (!sub || /[./]/.test(sub))) return script(prog, args, nested);
  return null;
}

/** What uv has of its own. */
function uv({ prog, args, sub, rest }: Call, nested: Nested): Step[] | null {
  switch (sub) {
    case "run": {
      const r = parse("uv run", rest);
      if (!r.sure || (!r.rest.length && r.value("-m", "--module") === undefined)) return [raw(prog, args)];
      if (r.has("-m", "--module")) {
        // `uv run -m pytest` and `uv run -mpytest`.
        return script("python", ["-m", ...r.values("-m", "--module").slice(0, 1), ...r.rest], nested);
      }
      if (r.words[0]?.endsWith(".py")) return [write("script", "Ran", "Running", name(r.words[0]))];
      return nested.words(r.rest);
    }
    case "pip": return tool("pip", rest, nested);
    case "tool":
      if (rest[0] === "list" || rest[0] === "dir") return [checkedPackages()];
      if (rest[0] === "run" && rest.length > 1) return tool("uvx", rest.slice(1), nested);
      return ["install", "uninstall", "upgrade"].includes(rest[0]) ? tool("pip", rest, nested) : [raw(prog, args)];
    case "sync": case "lock":
      if (any(rest, ["--check", "--locked", "--check-exists"])) return [raw(prog, args)];
      return [sub === "lock"
        ? write("package", "Updated", "Updating", "the lock file")
        : write("package", "Installed", "Installing", "packages")];
    case "venv": return [write("package", "Made", "Making", "a Python environment")];
    case "python": return ["list", "find", "dir"].includes(rest[0]) ? [checkedPackages("Python versions")] : null;
    case "build": return [built("the package")];
    default: return null;
  }
}

/** The value of the first of `names` in `rest`: `-p x`, `-px`, `--package x`, `--package=x`. */
function valueOf(rest: readonly string[], names: string[], none: string): string {
  return firstValue(rest, names) || none;
}

function firstValue(rest: readonly string[], names: string[]): string {
  const end = rest.indexOf("--");
  const upTo = end < 0 ? rest.length : end;
  for (let i = 0; i < upTo; i++) {
    for (const n of names) {
      if (!rest[i].startsWith(n)) continue;
      const after = rest[i].slice(n.length);
      if (after === "") {
        if (i + 1 < upTo) return clip(rest[i + 1], LONG);
      } else if (!n.startsWith("--")) {
        return clip(trimStartOf(after, "="), LONG);
      } else if (after.startsWith("=")) {
        return clip(after.slice(1), LONG);
      }
    }
  }
  return "";
}

/** What cargo, go and rustup have of their own. */
function compiled({ prog, args, sub, rest }: Call): Step[] | null {
  const cargo = prog === "cargo";
  const end = rest.indexOf("--");
  if (any(end < 0 ? rest : rest.slice(0, end), ["-h", "--help"])) return [raw(prog, args)];
  if (prog === "rustup") {
    const lists = ["toolchain", "target", "component"].includes(sub) && rest[0] === "list";
    return [lists || ["show", "which", "check"].includes(sub) ? checkedPackages("Rust versions") : raw(prog, args)];
  }
  if (prog === "go" && sub === "test" && rest.some((w) => w === "-list" || w.startsWith("-list="))) return [raw(prog, args)];
  if (cargo && sub === "nextest" && rest[0] !== "run") return [raw(prog, args)];
  if (cargo && ["test", "t", "nextest"].includes(sub) && rest.includes("--list")) return [raw(prog, args)];
  if (cargo && ["test", "t", "nextest"].includes(sub) && rest.includes("--no-run")) return [built("the tests")];
  if (sub === "test" || (cargo && (sub === "nextest" || sub === "t"))) {
    const p = cargo ? valueOf(rest, ["-p", "--package"], "") : "";
    return [ranTests(p ? `tests of ${p}` : undefined)];
  }
  if (sub === "fmt") return [cargo && rest.includes("--check") ? checkedCode() : write("edit", "Formatted", "Formatting", "the code")];
  if (cargo) {
    switch (sub) {
      case "check": case "c": case "clippy":
        return [rest.includes("--fix") ? write("edit", "Fixed", "Fixing", "the code") : checkedCode()];
      case "build": case "b": return [built(valueOf(rest, ["-p", "--package", "--bin"], "the app"))];
      case "run": case "r":
        return [write("script", "Ran", "Running", valueOf(rest, ["-p", "--package", "--bin", "--example"], "the app"))];
      case "tree": case "metadata": case "search": case "info": case "pkgid": case "locate-project": case "help":
        return [checkedPackages()];
      default: return null;
    }
  }
  switch (sub) {
    case "vet": return [checkedCode()];
    case "build": return [built("the app")];
    case "run": return [write("script", "Ran", "Running", rest.length && !rest[0].startsWith("-") ? name(rest[0]) : "the app")];
    case "list": case "doc": case "help": return [checkedPackages()];
    case "env": return any(rest, ["-w", "-u"]) ? null : [checkedPackages()];
    default: return null;
  }
}

// ---- programs in a language ------------------------------------------------

const LANGUAGES: Record<string, string> = {
  python: "Python", python3: "Python", ipython: "Python",
  node: "JavaScript", deno: "JavaScript", tsx: "JavaScript", "ts-node": "JavaScript", bun: "JavaScript",
  ruby: "Ruby", swift: "Swift", osascript: "AppleScript", php: "PHP", lua: "Lua",
};

/** The options with code on the line, for a runtime with its own. */
const INLINE: Record<string, string[]> = { python: ["-c"], php: ["-r"], ruby: ["-e"], lua: ["-e"], osascript: ["-e"] };

/** A language runtime: a script file, a module, or code on the line. */
export function script(prog: string, args: readonly string[], nested: Nested): Step[] {
  const lang = Object.hasOwn(LANGUAGES, prog) ? LANGUAGES[prog] : "Python";
  const key = lang === "Python" ? "python" : prog;
  const first = args[0] ?? "";
  const own = swiftOrDeno(prog, first, args, nested.hidden);
  if (own) return own;
  const a = parse(key, args);
  // `deno -q test`: the subcommand comes after an option.
  const hidden = prog === "deno" && first.startsWith("-") && a.words.length > 0 && !a.words[0].includes(".");
  if (hidden || (known(key) && !a.sure) || (key === "swift" && first.startsWith("-"))) return [raw(prog, args)];
  if (key === "php" && a.has("-f")) {
    const file = a.value("-f") ?? a.rest[0];
    return [file === undefined ? raw(prog, args) : write("script", "Ran", "Running", name(file))];
  }
  if (a.has("--test")) return [ranTests(testFiles(a.words))];
  if (key === "python" && a.has("-m")) return pythonModule(prog, args, a, nested);
  const inline = a.has(...(Object.hasOwn(INLINE, key) ? INLINE[key] : ["-e", "-p", "-pe", "--eval", "--print"]));
  const file = a.words[0];
  if (file !== undefined && file !== "-" && !inline) return [write("script", "Ran", "Running", name(file))];
  const code = inline || nested.input || a.words.length > 0;
  const step = write("script", "Ran", "Running", code ? `some ${lang}` : lang);
  return [nested.hidden && !inline ? { ...step, raw: true } : step];
}

function swiftOrDeno(prog: string, sub: string, args: readonly string[], hidden: boolean): Step[] | null {
  if (prog === "swift") {
    const plain = args.slice(1).every((w) => ["-c", "--configuration", "release", "debug", "-v", "--parallel"].includes(w));
    if (sub === "build") return [plain ? built("the app") : raw(prog, args)];
    if (sub === "test") return [plain ? ranTests() : raw(prog, args)];
    return sub === "run" || sub === "package" ? [raw(prog, args)] : null;
  }
  if (prog !== "deno") return null;
  if (["test", "check", "lint"].includes(sub) && any(args, ["-h", "--help", "--version"])) return [raw(prog, args)];
  if (sub === "test") {
    return [args.some((w) => w === "-u" || w.startsWith("--update")) ? raw(prog, args) : ranTests()];
  }
  if (sub === "check") return [checkedCode("types")];
  if (sub === "lint" && !args.includes("--fix")) return [checkedCode()];
  if (sub === "run") {
    const r = parse("deno", args.slice(1));
    if (r.sure && r.words[0] === "-") {
      const step = write("script", "Ran", "Running", "some JavaScript");
      return [hidden ? { ...step, raw: true } : step];
    }
    return [r.sure && r.words.length ? write("script", "Ran", "Running", name(r.words[0])) : raw(prog, args)];
  }
  const others = [
    "fmt", "lint", "task", "install", "add", "compile", "eval", "cache", "bundle", "publish", "upgrade",
    "init", "repl", "info", "doc", "bench", "coverage", "types", "jupyter", "serve", "clean", "remove", "uninstall",
    "outdated", "help", "completions", "lsp", "vendor", "approve-scripts",
  ];
  return others.includes(sub) ? [raw(prog, args)] : null;
}

/** `python -mpytest` and `python -m pytest`. */
function pythonModule(prog: string, args: readonly string[], a: Args, nested: Nested): Step[] {
  const attached = a.value("-m");
  const module = attached ?? a.rest[0] ?? "";
  const rest = attached === undefined ? a.rest.slice(1) : a.rest;
  const own = ["unittest", "json.tool", "http.server", "venv", "virtualenv", "py_compile", "compileall"];
  if (own.includes(module) && any(rest, ["-h", "--help"])) return [raw(prog, args)];
  switch (module) {
    case "pytest": case "pip": case "mypy": case "ruff": case "black": return nested.simple(module, rest);
    case "unittest": return [ranTests()];
    case "json.tool": {
      const files = rest.filter((w, i) => (w === "-" || !w.startsWith("-")) && rest[i - 1] !== "--indent");
      if (files.length === 2 && files[1] !== "-") return [wrote(files[1])];
      return [read("read", "Read", "Reading", names(files.filter((f) => f !== "-"), "JSON"))];
    }
    case "http.server": return [write("web", "Served", "Serving", "a folder")];
    case "venv": case "virtualenv": return [write("package", "Made", "Making", "a Python environment")];
    case "py_compile": case "compileall": return [checkedCode("the Python code")];
    case "": return [raw(prog, args)];
    default: return [write("script", "Ran", "Running", clip(module, LONG))];
  }
}

/** Is it the name of a language runtime? */
export function isLanguage(prog: string): boolean {
  return prog !== "bun" && (Object.hasOwn(LANGUAGES, prog) || /^python3\.[0-9]+$/.test(prog));
}
