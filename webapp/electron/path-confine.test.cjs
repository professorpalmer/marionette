const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { describe, it } = require("node:test");
const {
  pathWithin,
  denyOutsideAllowedRoots,
  loadWorkspaceAllowedRoots,
} = require("./path-confine.cjs");

describe("fs-bridge path confinement wiring", () => {
  it("registers guards that reject paths outside injected roots", async () => {
    // Plain node --test has no Electron binary; stub the shell import.
    const electronPath = require.resolve("electron");
    require.cache[electronPath] = {
      id: electronPath,
      filename: electronPath,
      loaded: true,
      exports: { shell: { showItemInFolder() {} } },
    };
    delete require.cache[require.resolve("./fs-bridge.cjs")];
    const { registerFsBridge } = require("./fs-bridge.cjs");
    const handlers = new Map();
    const ipcMain = {
      handle(channel, fn) {
        handlers.set(channel, fn);
      },
    };
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "pmh-fs-ok-"));
    const secret = path.join(os.tmpdir(), "pmh-fs-secret.txt");
    fs.writeFileSync(secret, "top-secret", "utf8");
    fs.writeFileSync(path.join(root, "ok.txt"), "safe", "utf8");
    try {
      registerFsBridge(ipcMain, { getAllowedRoots: () => [root] });
      const readFile = handlers.get("fs:readFile");
      assert.ok(readFile);
      const ok = await readFile(null, path.join(root, "ok.txt"));
      assert.equal(ok.ok, true);
      assert.equal(ok.content, "safe");
      const denied = await readFile(null, secret);
      assert.equal(denied.ok, false);
      assert.match(denied.error, /not allowed/);
      const readDir = handlers.get("fs:readDir");
      const dirDenied = await readDir(null, path.dirname(secret));
      assert.equal(dirDenied.ok, false);
      assert.match(dirDenied.error, /not allowed/);
    } finally {
      try { fs.rmSync(root, { recursive: true, force: true }); } catch { /* */ }
      try { fs.unlinkSync(secret); } catch { /* */ }
    }
  });
});

describe("git:applyHunk binary write", () => {

  it("guards git handlers against foreign repo paths", async () => {
    const { registerGitBridge } = require("./git-bridge.cjs");
    const handlers = new Map();
    const ipcMain = {
      handle(channel, fn) {
        handlers.set(channel, fn);
      },
    };
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "pmh-git-ok-"));
    try {
      registerGitBridge(ipcMain, { getAllowedRoots: () => [root] });
      const status = handlers.get("git:status");
      const denied = await status(null, path.join(os.homedir(), ".ssh"));
      assert.equal(denied.ok, false);
      assert.match(denied.error, /not allowed/);
    } finally {
      try { fs.rmSync(root, { recursive: true, force: true }); } catch { /* */ }
    }
  });
});
