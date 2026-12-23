"use strict";

// Load this first in a test that uses the update code: the update log then goes
// to a temp folder, and not to the ~/.pmharness of the developer.
// Only os.homedir() of this process changes. Child processes keep the real HOME,
// so macOS does not ask for a missing keychain.
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const home = fs.mkdtempSync(path.join(os.tmpdir(), "mn-test-home-"));
fs.mkdirSync(path.join(home, ".pmharness"));
os.homedir = () => home;
process.on("exit", () => fs.rmSync(home, { recursive: true, force: true }));

module.exports = { home };
