"use strict";

const { home } = require("./test-home.cjs");

// Unit tests for the pure self-update helpers. These run without booting
// Electron: `node --test electron/*.test.cjs` (see package.json `test:electron`).

const { test } = require("node:test");
const assert = require("node:assert/strict");
const os = require("node:os");
const fs = require("node:fs");
const path = require("node:path");

const remote = require("./update-remote.cjs");
const count = require("./update-count.cjs");
const steps = require("./update-steps.cjs");
const rebuild = require("./update-rebuild.cjs");
const pm = require("./update-pm.cjs");
const env = require("./update-env.cjs");
const marker = require("./update-marker.cjs");
const bridge = require("./update-bridge.cjs");

test("checkForUpdate: only a fast-forwardable source checkout is actionable", async (t) => {
  const { execFileSync } = require("node:child_process");
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "marionette-update-availability-"));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const seed = path.join(root, "seed");
  const remoteDir = path.join(root, "remote.git");
  const behindOnly = path.join(root, "behind-only");
  const diverged = path.join(root, "diverged");
  const gitEnv = {
    ...process.env,
    GIT_CONFIG_GLOBAL: os.devNull,
    GIT_CONFIG_NOSYSTEM: "1",
    GIT_AUTHOR_NAME: "Test",
    GIT_AUTHOR_EMAIL: "test@example.invalid",
    GIT_COMMITTER_NAME: "Test",
    GIT_COMMITTER_EMAIL: "test@example.invalid",
  };
  const runGit = (args) => execFileSync("git", args, { encoding: "utf8", env: gitEnv });
  const git = (cwd, args) => runGit(["-C", cwd, "-c", "commit.gpgsign=false", ...args]);

  fs.mkdirSync(path.join(seed, "webapp"), { recursive: true });
  git(seed, ["init", "-q", "-b", "main"]);
  fs.writeFileSync(
    path.join(seed, "webapp", "package.json"),
    JSON.stringify({ version: "0.9.383" }),
  );
  git(seed, ["add", "webapp/package.json"]);
  git(seed, ["commit", "-q", "-m", "base"]);
  runGit(["clone", "-q", "--bare", seed, remoteDir]);
  runGit(["clone", "-q", remoteDir, behindOnly]);
  runGit(["clone", "-q", remoteDir, diverged]);
  git(diverged, ["commit", "--allow-empty", "-q", "-m", "local feature"]);
  git(seed, ["remote", "add", "origin", remoteDir]);
  fs.writeFileSync(
    path.join(seed, "webapp", "package.json"),
    JSON.stringify({ version: "0.9.384" }),
  );
  git(seed, ["add", "webapp/package.json"]);
  git(seed, ["commit", "-q", "-m", "upstream main"]);
  git(seed, ["push", "-q", "origin", "main"]);

  const fastForward = await bridge.checkForUpdate({
    repoRoot: behindOnly,
    branch: "main",
    currentVersion: "0.9.383",
  });
  const fork = await bridge.checkForUpdate({
    repoRoot: diverged,
    branch: "main",
    currentVersion: "0.9.383",
  });

  assert.equal(fastForward.behind, 1);
  assert.equal(fastForward.ahead, 0);
  assert.equal(fastForward.latest, "0.9.384");
  assert.equal(fastForward.available, true);
  assert.equal(fork.behind, 1);
  assert.equal(fork.ahead, 1);
  assert.equal(fork.latest, "0.9.384");
  assert.equal(fork.available, false);
});

function registerUpdateApplyHarness({
  dirty,
  sourceResult,
  shellVersion = "0.9.385",
  checkoutVersion = shellVersion,
  updatedCheckoutVersion = "0.9.386",
  packagedAvailable = true,
}) {
  const handlers = {};
  const observed = { sourceStrategies: [], shellInstalls: 0 };
  const checkoutVersions = [checkoutVersion, updatedCheckoutVersion];
  let checkoutVersionRead = 0;
  const packagedUpdater = {
    enabled: true,
    check: async () => ({ available: packagedAvailable, latest: "0.9.386" }),
    isDownloaded: () => false,
    downloadAndInstall: async () => {
      observed.shellInstalls += 1;
      return { ok: true };
    },
  };

  bridge.registerUpdateBridge(
    {
      handle(channel, handler) {
        handlers[channel] = handler;
      },
    },
    { isPackaged: true, getVersion: () => shellVersion },
    { openExternal: async () => true },
    {
      getRepoRoot: () => path.join(os.tmpdir(), "marionette-update-test"),
      packagedUpdater,
      readCheckoutVersion: () => (
        checkoutVersions[Math.min(checkoutVersionRead++, checkoutVersions.length - 1)]
      ),
      checkSourceUpdate: async () => ({
        available: true,
        dirty,
        ahead: 0,
      }),
      applySourceUpdate: async ({ strategy }) => {
        observed.sourceStrategies.push(strategy);
        return sourceResult;
      },
      relaunch: () => {},
    },
  );

  return {
    apply: () => handlers["updates:apply"]({
      sender: { isDestroyed: () => false, send() {} },
    }),
    observed,
  };
}

test("updates:apply preserves dirty self-edits in the same source-to-shell transaction", async () => {
  const update = registerUpdateApplyHarness({
    dirty: true,
    sourceResult: { ok: true, mainProcessChanged: false },
  });

  const result = await update.apply();

  assert.deepEqual(update.observed.sourceStrategies, ["stash"]);
  assert.equal(result.ok, true);
  assert.equal(update.observed.shellInstalls, 1);
});

test("updates:apply does not install the packaged shell after a source failure", async () => {
  const update = registerUpdateApplyHarness({
    dirty: false,
    sourceResult: {
      ok: false,
      code: "conflict",
      error: "source update failed",
    },
  });

  const result = await update.apply();

  assert.equal(result.code, "conflict");
  assert.equal(update.observed.shellInstalls, 0);
});

test("buildUpdaterEnv: login-shell PATH is prepended so npm/uv resolve (fixes spawn ENOENT)", () => {
  // Join fixture PATHs with the platform delimiter -- hardcoded ":" would not
  // split on Windows and the assertions below would see one giant segment.
  const joinPath = (...dirs) => dirs.join(path.delimiter);
  const merged = env.buildUpdaterEnv({
    processEnv: { PATH: joinPath("/usr/bin", "/bin"), HARNESS_TOKEN: "keep-me" },
    shellEnv: { PATH: joinPath("/opt/homebrew/bin", "/usr/bin"), SSH_AUTH_SOCK: "/tmp/agent.sock" },
  });
  const parts = merged.PATH.split(path.delimiter);
  assert.equal(parts[0], "/opt/homebrew/bin", "homebrew (shell) dir comes first");
  assert.ok(parts.includes("/bin"), "base PATH dirs are preserved");
  assert.equal(parts.filter((p) => p === "/usr/bin").length, 1, "duplicate dirs are de-duplicated");
  assert.equal(merged.SSH_AUTH_SOCK, "/tmp/agent.sock", "shell-only vars are merged in");
  assert.equal(merged.HARNESS_TOKEN, "keep-me", "base env vars are preserved");
});

test("recoverOrphanedAutoUpdateStashes: reapplies a real git stash from a crash window", async () => {
  const { execFileSync } = require("node:child_process");
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "pmh-orphan-stash-"));
  const git = (args) =>
    execFileSync("git", ["-C", dir, ...args], {
      encoding: "utf8",
      env: {
        ...process.env,
        GIT_AUTHOR_NAME: "Marionette Test",
        GIT_AUTHOR_EMAIL: "test@marionette.local",
        GIT_COMMITTER_NAME: "Marionette Test",
        GIT_COMMITTER_EMAIL: "test@marionette.local",
      },
    });
  git(["init"]);
  git(["config", "user.email", "test@marionette.local"]);
  git(["config", "user.name", "Marionette Test"]);
  fs.writeFileSync(path.join(dir, "tracked.txt"), "base\n");
  git(["add", "tracked.txt"]);
  git(["commit", "-m", "init"]);
  fs.writeFileSync(path.join(dir, "tracked.txt"), "self-edit\n");
  git(["stash", "push", "-u", "-m", "marionette-auto-update"]);
  // Clean tree + orphaned stash = the crash window after stash push.
  assert.equal(fs.readFileSync(path.join(dir, "tracked.txt"), "utf8"), "base\n");
  const listed = git(["stash", "list"]);
  assert.match(listed, /marionette-auto-update/);

  const result = await bridge.recoverOrphanedAutoUpdateStashes(dir);
  assert.equal(result.recovered, 1);
  assert.equal(result.conflicts, 0);
  assert.equal(result.dropped, 0);
  assert.equal(fs.readFileSync(path.join(dir, "tracked.txt"), "utf8"), "self-edit\n");
  assert.equal(git(["stash", "list"]).trim(), "");
});

test("readLiveUpdateMarker: dead pid is treated as no live update and the marker is cleared", () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "pmh-marker-"));
  marker.writeMarker(home, 4242);
  const deadKill = () => { const e = new Error("no such process"); e.code = "ESRCH"; throw e; };
  const live = marker.readLiveUpdateMarker(home, { kill: deadKill });
  assert.equal(live, null);
  assert.equal(fs.existsSync(marker.markerPath(home)), false);
});
