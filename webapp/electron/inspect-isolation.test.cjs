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

test("preload inspect flag stays env-only and never requires inspect-isolation", () => {
  const preload = fs.readFileSync(path.join(__dirname, "preload.cjs"), "utf8");
  assert.match(preload, /__HARNESS_INSPECT__/);
  assert.doesNotMatch(preload, /inspect-isolation/);
  assert.doesNotMatch(preload, /node:fs/);
});

test("normal backend spawn relocates Puppetmaster state only in inspect", () => {
  const main = fs.readFileSync(path.join(__dirname, "main.cjs"), "utf8");
  assert.match(main, /buildPuppetmasterBackendEnv/);
  assert.match(main, /isInspectMode\(process\.env\) \? \{ stateDir: harnessStateDir \}/);
});

test("backend Puppetmaster env replaces inherited standalone policy", () => {
  const env = buildPuppetmasterBackendEnv(
    {
      PATH: "/usr/bin",
      PUPPETMASTER_STATE_DIR: "/global/state",
      PUPPETMASTER_MODELS_PATH: "/global/models.json",
      PUPPETMASTER_ONLY_ADAPTERS: "codex",
      PUPPETMASTER_DISABLED_PROVIDERS: "agentic,openrouter",
    },
    {
      modelsPath: "/mari/marionette-models.json",
    },
  );

  assert.equal(env.PATH, "/usr/bin");
  assert.equal("PUPPETMASTER_STATE_DIR" in env, false);
  assert.equal(env.PUPPETMASTER_MODELS_PATH, "/mari/marionette-models.json");
  assert.equal("PUPPETMASTER_ONLY_ADAPTERS" in env, false);
  assert.equal("PUPPETMASTER_DISABLED_PROVIDERS" in env, false);
});

test("inspect backend Puppetmaster env pins isolated state dir", () => {
  const env = buildPuppetmasterBackendEnv(
    {
      HARNESS_INSPECT: "1",
      PUPPETMASTER_STATE_DIR: "/global/state",
      PUPPETMASTER_ONLY_ADAPTERS: "codex",
    },
    {
      stateDir: "/inspect/state",
      modelsPath: "/mari/marionette-models.json",
    },
  );

  assert.equal(env.PUPPETMASTER_STATE_DIR, "/inspect/state");
  assert.equal(env.PUPPETMASTER_MODELS_PATH, "/mari/marionette-models.json");
  assert.equal("PUPPETMASTER_ONLY_ADAPTERS" in env, false);
});

test("isInspectMode accepts 1/true/yes only", () => {
  assert.equal(isInspectMode({}), false);
  assert.equal(isInspectMode({ HARNESS_INSPECT: "0" }), false);
  assert.equal(isInspectMode({ HARNESS_INSPECT: "1" }), true);
  assert.equal(isInspectMode({ HARNESS_INSPECT: "TRUE" }), true);
  assert.equal(isInspectMode({ HARNESS_INSPECT: "yes" }), true);
});

test("inspect mode never falls back to ~/.pmharness for markers", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "marionette-inspect-"));
  const state = path.join(tmp, "inspect-state");
  fs.mkdirSync(state, { recursive: true });
  const env = {
    HARNESS_INSPECT: "1",
    HARNESS_STATE_DIR: state,
  };
  assert.deepEqual(stateFileSearchDirs(env), [path.resolve(state)]);
  assert.equal(resolveHarnessStateDir(env), path.resolve(state));
});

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

test("non-inspect still searches product home after the explicit state dir", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "marionette-state-"));
  const state = path.join(tmp, "state");
  fs.mkdirSync(state, { recursive: true });
  const dirs = stateFileSearchDirs({ HARNESS_STATE_DIR: state });
  assert.equal(dirs[0], path.resolve(state));
  assert.equal(dirs[1], path.join(os.homedir(), ".pmharness"));
});

test("resolveInspectUserDataDir honors an explicit override", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "marionette-udata-"));
  assert.equal(
    resolveInspectUserDataDir({ HARNESS_USER_DATA_DIR: tmp }),
    path.resolve(tmp),
  );
  assert.equal(resolveInspectUserDataDir({}), "");
});
