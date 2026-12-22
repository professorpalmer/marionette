/** What a `git` command does. */
import { known, parse, type Args } from "./options";
import { pipelines } from "./shell";
import { device, any, clip, cutList, LONG, name, names, quote, raw, read, trim, trimEndOf, trimStartOf, write, wrote, type Step } from "./steps";

/** `[past, now, object]` of the subcommands that only read. */
const READS: Record<string, [string, string, string]> = {
  status: ["Checked", "Checking", "git status"],
  diff: ["Compared", "Comparing", "changes"],
  difftool: ["Compared", "Comparing", "changes"],
  log: ["Read", "Reading", "git history"],
  shortlog: ["Read", "Reading", "git history"],
  whatchanged: ["Read", "Reading", "git history"],
  show: ["Read", "Reading", "a commit"],
  "cat-file": ["Read", "Reading", "a commit"],
  blame: ["Read", "Reading", "who changed the lines"],
  annotate: ["Read", "Reading", "who changed the lines"],
  "ls-files": ["Listed", "Listing", "files in git"],
  "ls-tree": ["Listed", "Listing", "files in git"],
};

const CHECKS = [
  "rev-parse", "rev-list", "merge-base", "describe", "for-each-ref", "ls-remote", "check-ignore", "check-attr", "version",
  "", "name-rev", "show-ref", "count-objects", "var", "diff-tree", "diff-index", "diff-files", "range-diff", "cherry",
  "show-branch", "check-ref-format", "merge-tree",
];

/** `[past, now, object]` of the subcommands that change something and need no look at their words. */
const WRITES: Record<string, [string, string, string]> = {
  pull: ["Pulled", "Pulling", "changes"],
  fetch: ["Fetched", "Fetching", "from the remote"],
  init: ["Made", "Making", "a git repo"],
};

/** One `git` command, ready to name. */
type Git = {
  /** The subcommand: "commit". */
  sub: string;
  /** The arguments after it. */
  args: string[];
  /** The same arguments, sorted. */
  a: Args;
  /** The first word, for a name. `none` when there is no plain one. */
  word: (none: string) => string;
};

const did = (past: string, now: string, object: string) => write("git", past, now, object);
const saw = (past: string, now: string, object: string) => read("git", past, now, object);
const gone = (object: string) => write("delete", "Deleted", "Deleting", object);

/** `searched` names what `grep` looks for. `heredoc` is the text that the command reads. */
export function git(
  all: readonly string[],
  top: Args,
  heredoc: string | null,
  searched: (a: Args) => string | null,
): Step[] {
  const sub = top.words[0] ?? "";
  const args = top.words.length ? top.rest.slice(1) : [];
  if (top.has("-h", "--help", "--version", "-v", "--html-path", "--man-path", "--info-path")) {
    return [saw("Checked", "Checking", "the help of git")];
  }
  const key = `git ${sub}`;
  const a = parse(key, args);
  // `--abort` and `--dry-run` are not in `options.json`: they change what the words mean.
  if (known(key) && !a.sure) return [raw("git", all)];
  const word = (none: string) => named(a.words[0] ?? "") ?? none;
  const g: Git = { sub, args, a, word };
  const step = simpleStep(g, heredoc, searched) ?? branchStep(g) ?? refStep(g) ?? raw("git", all);
  return SHOWS.includes(sub) ? [step, ...outputs(args)] : [step];
}

/** The subcommands with `--output`. */
const SHOWS = [
  "diff", "log", "show", "shortlog", "whatchanged", "diff-tree", "diff-index", "diff-files", "range-diff", "reflog",
];

/** `git diff --output=x` */
function outputs(args: readonly string[]): Step[] {
  const end = args.indexOf("--");
  const out: Step[] = [];
  for (let i = 0; i < (end < 0 ? args.length : end); i++) {
    if (args[i].startsWith("--output=")) {
      const file = args[i].slice("--output=".length);
      if (!device(file)) out.push(wrote(file));
    } else if (args[i] === "--output") {
      i += 1;
      if (i < (end < 0 ? args.length : end) && !device(args[i])) out.push(wrote(args[i]));
    }
  }
  return out;
}

function simpleStep({ sub, args, a, word }: Git, heredoc: string | null, searched: (a: Args) => string | null): Step | null {
  if (Object.hasOwn(READS, sub)) return saw(...READS[sub]);
  if (Object.hasOwn(WRITES, sub)) return did(...WRITES[sub]);
  if (CHECKS.includes(sub)) return saw("Checked", "Checking", "git");
  switch (sub) {
    case "reflog":
      return ["expire", "delete", "drop"].includes(args[0]) ? null : saw("Read", "Reading", "git history");
    case "grep": {
      const text = searched(a);
      return read("search", "Searched", "Searching", text ? `the repo for ${text}` : "the repo");
    }
    case "symbolic-ref":
      return a.words.length < 2 && !a.has("-d", "--delete") ? saw("Checked", "Checking", "git") : null;
    case "config": {
      const reads = a.has("-l", "--list", "--get", "--get-all", "--get-regexp", "--get-urlmatch", "--get-color", "--get-colorbool")
        || a.words[0] === "get" || a.words[0] === "list";
      const one = a.words.length === 1 && a.words[0] !== "edit"
        && !a.has("--add", "--replace-all", "--unset", "--unset-all", "--remove-section", "--rename-section", "--edit");
      return reads || one ? saw("Checked", "Checking", "git settings") : did("Changed", "Changing", "git settings");
    }
    case "add":
      return did("Staged", "Staging", a.words.length === 1 && a.words[0] === "." ? "changes" : names(a.words, "changes"));
    case "commit": return did("Committed", "Committing", message(a, heredoc) ?? "changes");
    case "clone": {
      const url = trimEndOf(a.words[0] ?? "", "/");
      const from = name(url.endsWith(".git") ? url.slice(0, -".git".length) : url);
      return did("Cloned", "Cloning", !a.words[0] || from === "a file" ? "a repo" : from);
    }
    case "restore": return did("Restored", "Restoring", names(a.words, "files"));
    case "merge": return did("Merged", "Merging", word("a branch"));
    case "rebase": return did("Rebased", "Rebasing", word("the branch"));
    case "reset":
      return did("Reset", "Resetting", a.has("--hard") ? "the branch and its files" : names(a.words, "the branch"));
    case "revert": return did("Reverted", "Reverting", word("a commit"));
    case "cherry-pick":
      return args.some((w) => w.startsWith("--") && w !== "--no-commit") ? null : did("Copied", "Copying", "a commit");
    case "clean": return gone("files that git does not know");
    case "rm":
      // `--cached`: the file stays on the disk.
      return a.has("--cached")
        ? did("Untracked", "Untracking", names(a.words, "files"))
        : gone(names(a.words, "files"));
    case "submodule":
      return !args.length || args[0] === "status" ? saw("Checked", "Checking", "submodules") : null;
    case "apply":
      if (args.includes("--apply")) return null;
      return any(args, ["--check", "--stat", "--numstat", "--summary"])
        ? saw("Checked", "Checking", "a patch")
        : did("Applied", "Applying", "a patch");
    case "am": return args.some((w) => w.startsWith("--")) ? null : did("Applied", "Applying", "a patch");
    default: return null;
  }
}

/** A branch and a tag show with their folder. */
function refs(words: readonly string[]): string | null {
  return words.length && words.every((w) => named(w) !== null) ? cutList(words) : null;
}

/** Null for a variable: it has no name before the shell runs. */
function named(word: string): string | null {
  const w = clip(word, LONG);
  return w && !word.includes("$") ? w : null;
}

function goneRef(kind: string, many: string, a: Args): Step {
  const all = refs(a.words);
  return gone(all ? `${kind} ${all}` : a.words.length > 1 ? many : `a ${kind}`);
}

function madeRef(kind: string, word: string): Step {
  const w = named(word);
  return did("Made", "Making", w ? `${kind} ${w}` : `a ${kind}`);
}

/** Steps that move between branches or send them. */
function branchStep({ sub, args, a, word }: Git): Step | null {
  switch (sub) {
    case "push": {
      const sent = a.words.slice(1);
      // `:old` and `+:old` delete the branch `old`.
      const empty = sent.filter((w) => /^\+*:/.test(w)).length;
      // `:` sends each branch that both sides have.
      if (sent.some((w) => /^\+*:$/.test(w))) return null;
      if (a.has("-d", "--delete") || (empty > 0 && empty === sent.length)) {
        const old = refs(sent.map((w) => trimStartOf(w, "+:"))) ?? (sent.length > 1 ? "branches" : "a branch");
        return gone(`${old} on the remote`);
      }
      // `--prune` can delete branches there.
      if (empty > 0 || a.has("--prune")) return null;
      const force = a.has("-f", "--force", "--force-with-lease", "--mirror") || sent.some((w) => w.startsWith("+"));
      const to = refs(sent.map((w) => trimStartOf(w, "+")).map((w) => w.slice(w.lastIndexOf(":") + 1)));
      const object = to ? `to ${to}` : "";
      return force ? did("Force pushed", "Force pushing", object) : did("Pushed", "Pushing", object);
    }
    case "checkout": case "switch": {
      const made = a.value("-b", "-B", "-c", "-C", "--orphan", "--create", "--force-create");
      if (made !== undefined) return madeRef("branch", made);
      if (sub === "switch") return did("Switched to", "Switching to", word("a branch"));
      // `git checkout -- file` puts the file back.
      const files = args.indexOf("--");
      if (files >= 0 && files === args.length - 1) return did("Checked out", "Checking out", word("a branch"));
      if (files >= 0) return did("Restored", "Restoring", names(args.slice(files + 1), "files"));
      if (a.has("--ours", "--theirs", "-2", "-3")) return did("Restored", "Restoring", names(a.words, "files"));
      const restores = (a.has("-p", "--patch") && a.words.length < 2) || (a.words.length === 1 && a.words[0] === ".");
      if (restores) return did("Restored", "Restoring", names(a.words, "files"));
      // `git checkout main src/a.rs`
      return a.words.length > 1
        ? did("Restored", "Restoring", "files")
        : did("Checked out", "Checking out", word("a branch"));
    }
    case "branch":
      if (a.has("-d", "-D", "--delete")) return goneRef("branch", "branches", a);
      if (a.has("-m", "-M", "-c", "-C", "-u", "--move", "--copy", "--set-upstream-to", "--unset-upstream", "--edit-description")) {
        return did("Changed", "Changing", "branches");
      }
      return !a.words.length || a.has("-l", "--list", "-a", "--all", "-r", "--remotes", "--contains", "--no-contains", "--merged", "--no-merged", "--points-at", "--show-current")
        ? saw("Checked", "Checking", "branches")
        : madeRef("branch", a.words[0]);
    default: return null;
  }
}

/** Tags, remotes, the stash and worktrees. */
function refStep({ sub, a }: Git): Step | null {
  const first = a.words[0] ?? "";
  switch (sub) {
    case "remote":
      return ["", "show", "get-url"].includes(first)
        ? saw("Checked", "Checking", "git remotes")
        : did("Changed", "Changing", "git remotes");
    case "tag":
      if (a.has("-d", "--delete")) return goneRef("tag", "tags", a);
      return !a.words.length || a.has("-l", "--list", "-v", "--verify", "-n", "--contains", "--no-contains", "--merged", "--no-merged", "--points-at")
        ? saw("Checked", "Checking", "tags")
        : madeRef("tag", a.words[0]);
    case "stash":
      if (first === "list" || first === "show") return saw("Checked", "Checking", "the stash");
      if (["", "push", "save"].includes(first)) return did("Stashed", "Stashing", "changes");
      if (first === "pop" || first === "apply") return did("Restored", "Restoring", "stashed changes");
      return first === "drop" || first === "clear" ? gone("stashed changes") : null;
    case "worktree":
      if (first === "list") return saw("Checked", "Checking", "worktrees");
      if (first === "add") return did("Made", "Making", "a worktree");
      return first === "remove" || first === "prune" ? gone("a worktree") : null;
    default: return null;
  }
}

/** The first line of a commit message, in quotes. */
function message(a: Args, heredoc: string | null): string | null {
  // The first message is the subject.
  let text: string | null = a.values("-m", "--message")[0] ?? null;
  if (text?.startsWith("$(")) {
    // `-m "$(cat <<'EOF' ...)"`: the first line of the text.
    text = pipelines(trimEndOf(text.slice(2), ")"))?.[0]?.[0]?.heredoc ?? null;
  } else if (text === null && a.value("-F", "--file") === "-") {
    text = heredoc;
  }
  if (text === null) return null;
  const line = trimEndOf(trim(text).split("\n", 1)[0], "\r");
  return line.includes("$") ? null : quote(line);
}
