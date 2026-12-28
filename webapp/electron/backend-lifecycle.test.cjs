"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const {
  shouldUnlinkBackendMarker,
  classifyBackendExit,
  actionAfterBackendExit,
  shouldRespawnAfterBackendExit,
  shouldRelaunchAppAfterBackendExit,
  isFreshIntentionalRestartSignal,
  shouldCountTowardCrashLoop,
  windowsBackendShutdownPlan,
  childProcessStillAlive,
  shutdownOwnedBackendTree,
  WINDOWS_SHUTDOWN_GRACE_MS,
} = require("./backend-lifecycle.cjs");

test("actionAfterBackendExit: crash respawns backend; /api/restart relaunches the app", () => {
  const restartArgs = {
    backendRef: {},
    backendOwned: true,
    quitting: false,
    restarting: false,
    intentionalRestart: true,
  };
  assert.equal(actionAfterBackendExit("intentional_restart"), "relaunch_app");
  assert.equal(actionAfterBackendExit("unexpected"), "respawn_backend");
  assert.equal(actionAfterBackendExit("ignore"), "none");
  assert.equal(shouldRespawnAfterBackendExit(restartArgs), false);
  assert.equal(shouldRelaunchAppAfterBackendExit(restartArgs), true);
  assert.equal(shouldCountTowardCrashLoop("intentional_restart"), false);
  assert.equal(shouldCountTowardCrashLoop("unexpected"), true);
});

test("shutdownOwnedBackendTree windows: awaits grace before force; no replacement race", async () => {
  const calls = [];
  let clock = 0;
  const child = { pid: 99, exitCode: null, killed: false, kill() { this.killed = true; } };
  const spawnSync = (cmd, args) => {
    calls.push([cmd, ...args]);
  };
  const sleep = async (ms) => {
    calls.push(["sleep", ms]);
    clock += ms;
    // Still alive through the grace window so force must run after awaits.
  };

  const result = await shutdownOwnedBackendTree({
    platform: "win32",
    child,
    spawnSync,
    sleep,
    graceMs: 100,
    now: () => clock,
  });

  assert.equal(result.forced, true);
  assert.equal(result.softSignaled, true);
  assert.deepEqual(calls[0], ["taskkill", "/pid", "99", "/T"]);
  assert.ok(calls.some((c) => c[0] === "sleep"), "must await grace before force");
  const forceIdx = calls.findIndex(
    (c) => c[0] === "taskkill" && c.includes("/F"),
  );
  const firstSleepIdx = calls.findIndex((c) => c[0] === "sleep");
  assert.ok(forceIdx > firstSleepIdx, "force must come after awaited grace sleeps");
  assert.deepEqual(calls[forceIdx], ["taskkill", "/pid", "99", "/T", "/F"]);
});
