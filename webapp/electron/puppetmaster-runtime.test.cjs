"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const runtime = require("./puppetmaster-runtime.cjs");
const pm = require("./update-pm.cjs");

const REPO = "/home/u/.marionette/marionette";
const PYTHON = "/home/u/.marionette/marionette/.venv/bin/python";

function pinAt(version) {
  return () => ({
    pinnedSpec: `puppetmaster-ai==${version}`,
    distName: "puppetmaster-ai",
    planPuppetmasterUpgrade: pm.planPuppetmasterUpgrade,
  });
}

function showOutput(body) {
  return `Name: puppetmaster-ai\n${body}`;
}

/**
 * Fake child runner: `uv --version` succeeds unless uv is disabled, `pip show`
 * returns the given text, and installs succeed unless installFails is set.
 */
function fakeRun({ show = "", hasUv = true, installFails = "" } = {}) {
  const calls = [];
  const run = async (cmd, args) => {
    calls.push([cmd, ...args].join(" "));
    if (cmd === "uv" && args[0] === "--version") {
      return hasUv ? { ok: true, out: "uv 0.5.0", err: "" } : { ok: false, out: "", err: "ENOENT" };
    }
    if (args.includes("show")) return { ok: true, out: show, err: "" };
    if (args.includes("install")) {
      return installFails
        ? { ok: false, out: "", err: installFails }
        : { ok: true, out: "Installed 1 package", err: "" };
    }
    return { ok: true, out: "", err: "" };
  };
  return { run, calls, installs: () => calls.filter((c) => c.includes(" install ")) };
}

function ensure(opts, extra = {}) {
  return runtime.ensurePuppetmasterRuntime({
    repoRoot: REPO,
    python: PYTHON,
    exists: () => true,
    env: {},
    ...opts,
    ...extra,
  });
}

test("runtime parity: a venv behind the checkout pin is upgraded to the CHECKOUT pin", async () => {
  const fake = fakeRun({ show: showOutput("Version: 1.20.10\nLocation: /venv/site-packages") });
  // The pin the checkout asks for, deliberately newer than this shell's frozen
  // DEFAULT_PUPPETMASTER_SPEC -- installing the frozen one would stay stale.
  const res = await ensure({ run: fake.run, resolvePin: pinAt("9.9.9") });
  assert.equal(res.status, "upgraded");
  assert.equal(res.from, "1.20.10");
  assert.equal(res.to, "9.9.9");
  assert.deepEqual(fake.installs(), [
    `uv pip install --python ${PYTHON} --upgrade puppetmaster-ai==9.9.9`,
  ]);
});

test("runtime parity: an editable dev checkout is never clobbered", async () => {
  const fake = fakeRun({
    show: showOutput("Version: 1.20.10\nEditable project location: /Users/dev/Puppetmaster"),
  });
  const res = await ensure({ run: fake.run, resolvePin: pinAt("1.22.4") });
  assert.equal(res.status, "skipped");
  assert.match(res.reason, /editable/);
  assert.deepEqual(fake.installs(), []);
});
