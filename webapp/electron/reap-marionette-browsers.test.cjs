"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const {
  cmdlineIsMarionetteBrowser,
  parsePosixPs,
  parseWmicList,
  profileOwnership,
  reapMarionetteBrowsers,
  userDataDir,
} = require("./reap-marionette-browsers.cjs");

const CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const MAC = { home: "/Users/t", platform: "darwin" };

function withKill(fn) {
  const killed = [];
  const orig = process.kill;
  process.kill = (pid, sig) => {
    killed.push([pid, sig]);
  };
  try {
    return { result: fn(), killed };
  } finally {
    process.kill = orig;
  }
}

test("reap signals own and orphaned profiles, never a sibling's live ones", () => {
  const ps = [
    `  11  1 ${CHROME} --user-data-dir=/Users/t/Library/Application Support/Google/Chrome`,
    `  22  1 ${CHROME} --user-data-dir=/Users/t/.pmharness/browser-profile --no-first-run`,
    `  33  1 ${CHROME} --user-data-dir=/Users/t/.pse-harness/home/.pmharness/browser-profile --no-first-run`,
    "  40  1 /Applications/Marionette.app/Contents/MacOS/Marionette",
    "  41 40 python -m harness.cli gui --port 5",
    `  42 41 ${CHROME} --headless=new --user-data-dir=/var/folders/x/T/pm-cdp-sib --no-first-run`,
    "  50  1 python -m harness.cli gui --port 6",
    `  51 50 ${CHROME} --headless=new --user-data-dir=/var/folders/x/T/pm-cdp-mine --no-first-run`,
    `  61  1 ${CHROME} --headless=new --user-data-dir=/var/folders/x/T/pm-cdp-orphan --no-first-run`,
    `  71 999 ${CHROME} --headless=new --user-data-dir=/var/folders/x/T/pm-cdp-deadparent --no-first-run`,
  ].join("\n");
  const spawnSync = (cmd) => ({ stdout: cmd === "ps" ? ps : "" });
  const { result, killed } = withKill(() =>
    reapMarionetteBrowsers({ spawnSync, ...MAC, selfPid: 50 })
  );
  assert.deepEqual(result.signaled, [22, 51, 61, 71]);
  assert.deepEqual(killed.map(([pid]) => pid), [22, 51, 61, 71]);
});
