const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { describe, it } = require("node:test");
const vm = require("node:vm");

describe("fs-bridge revealInFolder", () => {

  it("sandboxed preload exposes harnessIPC without requiring Node filesystem access", () => {
    const preload = fs.readFileSync(path.join(__dirname, "preload.cjs"), "utf8");
    let exposed = null;
    const invokes = [];
    const ipcRenderer = {
      invoke: (channel, value) => {
        invokes.push([channel, value]);
        return Promise.resolve(channel === "fs:isDirectory");
      },
      send: () => {},
      on: () => {},
      once: () => {},
      removeListener: () => {},
    };
    vm.runInNewContext(preload, {
      require: (name) => {
        if (name !== "electron") throw new Error(`sandbox module not found: ${name}`);
        return {
          contextBridge: { exposeInMainWorld: (_name, api) => { exposed = api; } },
          ipcRenderer,
          webUtils: { getPathForFile: () => "" },
        };
      },
      process: { env: {} },
      Uint8Array,
    });
    assert.ok(exposed, "preload must expose harnessIPC inside Electron's sandbox");
    assert.equal(typeof exposed.getJSON, "function");
    assert.equal(typeof exposed.isDirectory, "function");
    return exposed.isDirectory("/outside/folder").then(async (result) => {
      assert.equal(result, true);
      await exposed.fs.openPath("/outside/file.txt");
      await exposed.fs.revealInFolder("/repo/a.txt");
      assert.deepEqual(invokes, [
        ["fs:isDirectory", "/outside/folder"],
        ["fs:openPath", "/outside/file.txt"],
        ["fs:revealInFolder", "/repo/a.txt"],
      ]);
    });
  });
});
