// Native git bridge for the source-control pane. Adapted from the Hermes Agent
// desktop git-scm.cjs pattern (MIT, Nous Research): shell out to git for status,
// diff, and branch list. Read-only operations.
const { execFile } = require("node:child_process");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const crypto = require("node:crypto");
const {
  denyOutsideAllowedRoots,
  loadWorkspaceAllowedRoots,
} = require("./path-confine.cjs");

// git 2.54+ also runs hooks that repo config defines (hook.<name>.command),
// whatever core.hooksPath says. Keep this list equal to _GIT_EXTRA_ARGS in
// harness/git_spawn.py (tests/test_git_spawn.py compares them).
const HOOK_EVENTS = [
  "applypatch-msg", "pre-applypatch", "post-applypatch", "pre-commit",
  "pre-merge-commit", "prepare-commit-msg", "commit-msg", "post-commit",
  "pre-rebase", "post-checkout", "post-merge", "pre-push", "pre-receive",
  "update", "proc-receive", "post-receive", "post-update",
  "reference-transaction", "push-to-checkout", "pre-auto-gc", "post-rewrite",
  "sendemail-validate", "fsmonitor-watchman", "p4-changelist",
  "p4-prepare-changelist", "p4-post-changelist", "p4-pre-submit",
  "post-index-change",
];

const GIT_EXTRA_ARGS = [
  "-c", "core.hooksPath=",
  "-c", "core.fsmonitor=",
  "-c", "core.fsmonitorHook=",
  "-c", "alias.help=help",
  "-c", "log.showSignature=false",
  "-c", "safe.bareRepository=explicit",
  ...HOOK_EVENTS.flatMap((event) => ["-c", `hook.${event}.enabled=false`]),
];

// "a*.txt" is the name of one file here, not a pattern.
const literal = (file) => `:(literal)${file}`;

// Content diffs ignore a configured external diff and textconv drivers: both
// run programs named in repo config. The prefixes are fixed, whatever
// diff.noprefix says (see harness/git_spawn.py).
const GIT_DIFF_CONTENT_ARGS = ["--no-ext-diff", "--no-textconv", "--no-color", "--src-prefix=a/", "--dst-prefix=b/"];

function git(repo, args) {
  return new Promise((resolve) => {
    execFile(
      "git",
      ["-C", repo, ...GIT_EXTRA_ARGS, ...args],
      { maxBuffer: 10_000_000, windowsHide: true },
      (err, stdout, stderr) => {
        if (err) return resolve({ ok: false, error: stderr || String(err) });
        resolve({ ok: true, out: stdout });
      },
    );
  });
}

/**
 * @param {import("electron").IpcMain} ipcMain
 * @param {{ getAllowedRoots?: () => string[] }} [opts]
 */
function registerGitBridge(ipcMain, opts = {}) {
  const getAllowedRoots =
    typeof opts.getAllowedRoots === "function"
      ? opts.getAllowedRoots
      : () => loadWorkspaceAllowedRoots();

  const guardRepo = (repo) =>
    denyOutsideAllowedRoots(repo, getAllowedRoots());

  ipcMain.handle("git:status", async (_e, repo) => {
    const denied = guardRepo(repo);
    if (denied) return { ok: false, error: denied };
    // -z gives each name as it is. A rename is two rows, each with one real name.
    const r = await git(repo, ["status", "--porcelain=v1", "-b", "-z", "--no-renames"]);
    if (!r.ok) return r;
    const lines = r.out.split("\0").filter(Boolean);
    let branch = "";
    const files = [];
    for (const line of lines) {
      if (line.startsWith("## ")) { branch = line.slice(3).split("...")[0].replace("No commits yet on ", ""); continue; }
      files.push({ status: line.slice(0, 2), path: line.slice(3) });
    }
    return { ok: true, branch, files };
  });

  ipcMain.handle("git:diff", async (_e, repo, file) => {
    const denied = guardRepo(repo);
    if (denied) return { ok: false, error: denied };
    const args = ["diff", ...GIT_DIFF_CONTENT_ARGS];
    if (file) args.push("--", literal(file));
    return git(repo, args);
  });

  ipcMain.handle("git:branches", async (_e, repo) => {
    const denied = guardRepo(repo);
    if (denied) return { ok: false, error: denied };
    const r = await git(repo, ["branch", "--format=%(refname:lstrip=2)\t%(HEAD)"]);
    if (!r.ok) return r;
    const branches = r.out.split("\n").filter(Boolean).map((l) => {
      const [name, head] = l.split("\t");
      return { name, active: head === "*" };
      // Not a detached checkout "(HEAD detached at 1a2b3c)", and not the scratch branch of a worker.
    }).filter((b) => b.name && !b.name.includes(" ") && (b.active || !/^pm(edit|worker)-/.test(b.name)));
    return { ok: true, branches };
  });

  ipcMain.handle("git:stageFile", async (_e, repo, file) => {
    const denied = guardRepo(repo);
    if (denied) return { ok: false, error: denied };
    return git(repo, ["add", "--", literal(file)]);
  });

  ipcMain.handle("git:unstageFile", async (_e, repo, file) => {
    const denied = guardRepo(repo);
    if (denied) return { ok: false, error: denied };
    return git(repo, ["reset", "-q", "--", literal(file)]);
  });

  ipcMain.handle("git:stageAll", async (_e, repo) => {
    const denied = guardRepo(repo);
    if (denied) return { ok: false, error: denied };
    return git(repo, ["add", "-A"]);
  });

  ipcMain.handle("git:unstageAll", async (_e, repo) => {
    const denied = guardRepo(repo);
    if (denied) return { ok: false, error: denied };
    return git(repo, ["reset", "-q"]);  // Without HEAD: a new repository has no commit.
  });

  ipcMain.handle("git:commit", async (_e, repo, message) => {
    const denied = guardRepo(repo);
    if (denied) return { ok: false, error: denied };
    if (!message || typeof message !== "string" || message.trim() === "") {
      return { ok: false, error: "empty commit message" };
    }
    return git(repo, ["commit", "-m", message]);
  });

  ipcMain.handle("git:diffStaged", async (_e, repo, file) => {
    const denied = guardRepo(repo);
    if (denied) return { ok: false, error: denied };
    const args = ["diff", "--cached", ...GIT_DIFF_CONTENT_ARGS];
    if (file) args.push("--", literal(file));
    return git(repo, args);
  });

  ipcMain.handle("git:applyHunk", async (_e, repo, patchText, reverse) => {
    const denied = guardRepo(repo);
    if (denied) return { ok: false, error: denied };
    const filename = `git-hunk-${crypto.randomBytes(16).toString("hex")}.patch`;
    const tmpfile = path.join(os.tmpdir(), filename);
    try {
      // Binary write so Windows does not translate LF → CRLF and corrupt
      // unified diffs before ``git apply``.
      await fs.writeFile(tmpfile, Buffer.from(String(patchText || ""), "utf8"));
      const args = ["apply", "--cached"];
      if (reverse) {
        args.push("--reverse");
      }
      args.push("--unidiff-zero", tmpfile);
      return await git(repo, args);
    } catch (err) {
      return { ok: false, error: String(err) };
    } finally {
      try {
        await fs.unlink(tmpfile);
      } catch (e) {
        // ignore
      }
    }
  });
}

module.exports = { registerGitBridge, GIT_EXTRA_ARGS };
