const { describe, it } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { isAllowedExternalUrl } = require("./browser-url.cjs");

// Objects from a vm context have a foreign prototype. Copy them before deepEqual.
const plain = (value) => JSON.parse(JSON.stringify(value));

function fakeContents() {
  const listeners = new Map();
  const sent = [];
  return {
    sent,
    on: (name, fn) => listeners.set(name, fn),
    emit: (name, ...args) => listeners.get(name)(...args),
    isDestroyed: () => false,
    send: (...args) => sent.push(args),
    replaceMisspelling: (word) => sent.push(["replaceMisspelling", word]),
    session: { addWordToSpellCheckerDictionary: (word) => sent.push(["addWord", word]) },
  };
}

// Load the context-menu and close-tab wiring from main.cjs with fake Electron parts.
function loadMenuWiring({ platform = "darwin" } = {}) {
  const source = fs.readFileSync(path.join(__dirname, "main.cjs"), "utf8");
  const mainContents = fakeContents();
  const menus = [];
  const calls = [];
  const handlers = new Map();
  const ctx = vm.createContext({
    process: { platform },
    win: { isDestroyed: () => false, webContents: mainContents, close: () => calls.push(["win.close"]) },
    ipcMain: { handle: (channel, fn) => handlers.set(channel, fn) },
    isAllowedSender: (event) => Boolean(event && event.allowed),
    BrowserWindow: { fromWebContents: () => null },
    Menu: {
      buildFromTemplate: (template) => {
        menus.push(template);
        return { popup: () => calls.push(["popup"]) };
      },
    },
    shell: { openExternal: (url) => { calls.push(["openExternal", url]); return Promise.resolve(); } },
    clipboard: { writeText: (text) => calls.push(["writeText", text]) },
    isAllowedExternalUrl,
    logMain: (msg) => calls.push(["log", msg]),
  });
  vm.runInContext(
    source.slice(source.indexOf("const MAX_SPELLCHECK_WORD = 128;"), source.indexOf("function createWindow()")),
    ctx,
  );
  // The IPC handlers for openExternal, context menus and window close sit together.
  vm.runInContext(
    source.slice(source.indexOf('ipcMain.handle("browser:openExternal"'), source.indexOf("\n\napp.whenReady()")),
    ctx,
  );
  return { ctx, mainContents, menus, calls, handlers };
}

describe("link context menu and Cmd+W intercept", () => {

  it("browser:openExternal opens only http(s) or mailto URLs from the trusted sender", async () => {
    const { handlers, calls } = loadMenuWiring();
    const open = handlers.get("browser:openExternal");
    assert.deepEqual(plain(await open({}, "https://example.com/")), { ok: false, error: "untrusted sender" });
    assert.deepEqual(plain(await open({ allowed: true }, "file:///etc/passwd")),
      { ok: false, error: "only http(s) or mailto URLs allowed" });
    assert.deepEqual(plain(await open({ allowed: true }, "javascript:alert(1)")),
      { ok: false, error: "only http(s) or mailto URLs allowed" });
    assert.deepEqual(plain(await open({ allowed: true }, " https://example.com/a ")), { ok: true });
    assert.deepEqual(plain(calls.filter((c) => c[0] === "openExternal")), [["openExternal", "https://example.com/a"]]);
  });

  it("Cmd+W on macOS and Ctrl+W elsewhere close the tab, not the window", () => {
    for (const [platform, mod] of [["darwin", "meta"], ["win32", "control"]]) {
      const { ctx, mainContents } = loadMenuWiring({ platform });
      const guest = fakeContents();
      ctx.wireCloseTabShortcut(guest);
      const press = (input) => {
        let prevented = 0;
        guest.emit("before-input-event", { preventDefault: () => { prevented += 1; } }, input);
        return prevented;
      };

      assert.equal(press({ type: "keyDown", [mod]: true, key: "W" }), 1, platform);
      assert.equal(press({ type: "keyUp", [mod]: true, key: "w" }), 0, platform);
      assert.equal(press({ type: "keyDown", [mod]: true, shift: true, key: "w" }), 0, platform);
      assert.equal(press({ type: "keyDown", [mod]: true, key: "q" }), 0, platform);
      assert.equal(press({ type: "keyDown", key: "w" }), 0, platform);
      assert.deepEqual(plain(mainContents.sent), [["app:closeTab"]], platform);
    }
  });
});
