"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const bootstrap = require("./bootstrap.cjs");

test("runAsync keeps the event loop free during child lifetime", async () => {
  // Regression for DMG hang: spawnSync froze Electron's main thread so macOS
  // reported Marionette as hung and the setup window never painted. If runAsync
  // were secretly sync, this setTimeout could not fire until after the child.
  let breathed = false;
  setTimeout(() => { breathed = true; }, 40);
  await bootstrap.runAsync(process.execPath, ["-e", "setTimeout(() => {}, 250)"]);
  assert.equal(breathed, true);
});

test("the setup takes the newest Node of nvm, not the last in the alphabet", { skip: process.platform === "win32" }, () => {
  const { hydratePath } = require("./bootstrap.cjs");
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "mn-node-"));
  const bin = (v) => path.join(home, ".nvm", "versions", "node", v, "bin");
  for (const v of ["v9.11.2", "v20.11.0", "v20.9.0"]) {
    fs.mkdirSync(bin(v), { recursive: true });
    fs.writeFileSync(path.join(bin(v), "node"), "");
  }
  const old = { HOME: process.env.HOME, PATH: process.env.PATH };
  try {
    process.env.HOME = home;
    hydratePath();
    const found = process.env.PATH.split(path.delimiter).filter((p) => p.startsWith(home));
    assert.deepEqual(found, [bin("v20.11.0")]);
  } finally {
    Object.assign(process.env, old);
    fs.rmSync(home, { recursive: true, force: true });
  }
});
