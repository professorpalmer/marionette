"use strict";

const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { test } = require("node:test");
const assert = require("node:assert/strict");
const {
  buildPuppetmasterBackendEnv,
  isInspectMode,
  resolveHarnessStateDir,
  resolveInspectUserDataDir,
  stateFileSearchDirs,
} = require("./inspect-isolation.cjs");

test("resolveHarnessStateDir without env uses <home>/.pmharness/state, then <home>/.pmharness", () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "marionette-home-"));
  const prevHome = process.env.HOME;
  const prevProfile = process.env.USERPROFILE;
  process.env.HOME = home;
  process.env.USERPROFILE = home;
  try {
    assert.equal(os.homedir(), home);
    const product = path.join(home, ".pmharness");
    assert.equal(resolveHarnessStateDir({}), product);
    fs.mkdirSync(path.join(product, "state"), { recursive: true });
    assert.equal(resolveHarnessStateDir({}), path.join(product, "state"));
    assert.equal(resolveHarnessStateDir({ HARNESS_STATE_DIR: "  " }), path.join(product, "state"));
    // The chats of a new user are in the folder itself: a later `state` folder must not hide them.
    fs.writeFileSync(path.join(product, "harness_sessions.json"), "{}");
    assert.equal(resolveHarnessStateDir({}), product);
    fs.writeFileSync(path.join(product, "state", "harness_sessions.json"), "{}");
    assert.equal(resolveHarnessStateDir({}), path.join(product, "state"));
    assert.equal(resolveHarnessStateDir({ HARNESS_STATE_DIR: "rel/state" }), path.resolve("rel/state"));
  } finally {
    if (prevHome === undefined) delete process.env.HOME;
    else process.env.HOME = prevHome;
    if (prevProfile === undefined) delete process.env.USERPROFILE;
    else process.env.USERPROFILE = prevProfile;
    fs.rmSync(home, { recursive: true, force: true });
  }
});
