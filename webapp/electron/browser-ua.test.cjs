"use strict";

const { describe, it } = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const vm = require("node:vm");

const MAIN = fs.readFileSync(path.join(__dirname, "main.cjs"), "utf8");
const CHROME = "130.0.6723.191";
const WIN_UA =
  `Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 ` +
  `(KHTML, like Gecko) Chrome/${CHROME} Safari/537.36`;

// Objects from a vm context have a foreign prototype. Copy them before deepEqual.
const plain = (value) => JSON.parse(JSON.stringify(value));

function between(start, end) {
  const from = MAIN.indexOf(start);
  const to = MAIN.indexOf(end, from);
  assert.ok(from >= 0 && to > from, `main.cjs slice ${start} .. ${end}`);
  return MAIN.slice(from, to);
}

// Load the UA, Client Hints and persist:browser session code from main.cjs.
function loadBrowserSession({ chrome = CHROME, platform = "win32" } = {}) {
  const partitions = [];
  const userAgents = [];
  let beforeSendHeaders = null;
  const ses = {
    setUserAgent: (...args) => userAgents.push(args),
    webRequest: { onBeforeSendHeaders: (fn) => { beforeSendHeaders = fn; } },
  };
  const ctx = vm.createContext({
    process: { versions: { chrome, electron: "33.0.0" }, platform },
    path,
    __dirname,
    session: { fromPartition: (name) => { partitions.push(name); return ses; } },
    logMain: () => {},
  });
  vm.runInContext(between("function browserUserAgent()", "function applyChromeFingerprint("), ctx);
  vm.runInContext(between("function configureBrowserSession()", "function _dbg2("), ctx);
  return {
    ctx,
    partitions,
    userAgents,
    send(requestHeaders) {
      let result = null;
      beforeSendHeaders({ requestHeaders }, (r) => { result = r; });
      return plain(result);
    },
  };
}

describe("browserUserAgent", () => {

  it("main.cjs aligns Sec-CH-UA Client Hints on persist:browser", () => {
    const session = loadBrowserSession();
    session.ctx.configureBrowserSession();
    assert.deepEqual(session.partitions, ["persist:browser"]);
    assert.deepEqual(plain(session.userAgents), [[WIN_UA, "en-US,en"]]);
    assert.deepEqual(
      session.send({ "user-agent": "Electron/33", "sec-ch-ua": `"Chromium";v="130"`, Accept: "*/*" }),
      {
        cancel: false,
        requestHeaders: {
          "user-agent": WIN_UA,
          "sec-ch-ua": `"Not_A Brand";v="8", "Chromium";v="130", "Google Chrome";v="130"`,
          Accept: "*/*",
          "Sec-CH-UA-Mobile": "?0",
          "Sec-CH-UA-Platform": `"Windows"`,
        },
      },
    );
  });

  it("main.cjs keeps trusted preload on will-attach-webview and OAuth popups", () => {
    const handlerStart = MAIN.indexOf('win.webContents.on("will-attach-webview", ') +
      'win.webContents.on("will-attach-webview", '.length;
    const handler = MAIN.slice(handlerStart, MAIN.indexOf("\n  });", handlerStart) + 4);
    const { ctx } = loadBrowserSession();
    const attach = vm.runInContext(`(${handler})`, ctx);
    const prefs = { preload: "/attacker/preload.js", nodeIntegration: true, contextIsolation: false };
    attach({}, prefs);
    assert.deepEqual(prefs, {
      preload: path.join(__dirname, "browser-preload.cjs"),
      nodeIntegration: false,
      contextIsolation: true,
      partition: "persist:browser",
    });
    const kept = { partition: "persist:other" };
    attach({}, kept);
    assert.equal(kept.partition, "persist:other");
    // Popup options live inside a large handler with no seam. Check the source.
    assert.match(MAIN, /overrideBrowserWindowOptions[\s\S]*preload:\s*browserPreloadPath\(\)/);
    assert.match(MAIN, /function openPopoutWindow[\s\S]*preload:\s*browserPreloadPath\(\)/);
    assert.match(MAIN, /sandbox:\s*true/);
    assert.match(MAIN, /hardenWebPreferences/);
    assert.match(MAIN, /webviewTag:\s*true/);
    assert.match(MAIN, /preload:\s*path\.join\(__dirname,\s*"preload\.cjs"\)/);
    assert.match(
      MAIN,
      /contents\.on\("did-create-window"[\s\S]*?wireBrowserContentsAutomation\(childWindow\.webContents\)/,
    );
  });
});
