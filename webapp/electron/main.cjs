// Electron main process for pm-harness.
// Responsibilities:
//  1. Spawn the Python harness backend (harness.cli gui) on a loopback port.
//  2. Create the BrowserWindow loading the Vite build (or dev server).
//  3. Register IPC handlers that back the renderer's transport seam
//     (window.harnessIPC.getJSON/postJSON/stream) + native fs/git bridges.
// The renderer is the SAME React app as the web build; only the transport
// implementation differs (IPC here vs fetch/SSE on the web).

const { app, BrowserWindow, ipcMain, dialog, shell, session, nativeTheme, Menu, clipboard } = require("electron");
const { createBrowserBridge } = require("./browser-bridge.cjs");
app.name = "Marionette";
const { spawn } = require("node:child_process");
const http = require("node:http");
const path = require("node:path");
const net = require("node:net");
const fs = require("node:fs");
const os = require("node:os");
const crypto = require("node:crypto");
const { readLiveUpdateMarker } = require("./update-marker.cjs");
const { isInstallComplete, runBootstrap, reinjectPortableTools, selectPackagedCheckout, usesDevelopmentCheckout } = require("./bootstrap.cjs");
const { buildUpdaterEnv, windowsShellEnv } = require("./update-env.cjs");
const {
  ensurePuppetmasterRuntime,
  describeRuntimeParity,
} = require("./puppetmaster-runtime.cjs");
const {
  isExactOriginAuthenticatedApiRequest,
  probeActiveLoopbackAliasesForPort,
} = require("./resource-auth.cjs");
const { wireStreamResponse, sanitizedStreamConnError } = require("./stream-bridge.cjs");
const { attachBackend } = require("./backend-attach.cjs");
const { waitForAuthenticatedBackend, requestAuthenticatedBackendStop } = require("./backend-probe.cjs");
const {
  currentBackendIdentity,
  decideBackendReuse,
  buildBackendMarkerPayload,
  isSameCheckoutSuccessor,
} = require("./backend-identity.cjs");
const {
  createDevServerFallbackLatch,
  shouldRetryFailedRendererLoad,
  resolveClassicDevRendererSource,
} = require("./renderer-fallback.cjs");
const { createTranslucencyController } = require("./translucency.cjs");
const { isAllowedBrowserUrl, isAllowedExternalUrl, hardenWebPreferences } = require("./browser-url.cjs");
const secretVault = require("./secret-vault.cjs");
const sealKeys = require("./seal-keys.cjs");
const {
  buildPuppetmasterBackendEnv,
  isInspectMode,
  pmharnessHome,
  resolveHarnessStateDir,
  resolveInspectUserDataDir,
  stateFileSearchDirs,
} = require("./inspect-isolation.cjs");

const inspectUserDataDir = resolveInspectUserDataDir();
if (inspectUserDataDir) {
  app.setPath("userData", inspectUserDataDir);
}

// Must run before any git/npm/uv child spawns: on Windows the portable tools
// installed by first-run bootstrap are only on PATH in-memory, per process.
reinjectPortableTools();

const isDev = !!process.env.PMHARNESS_DEV_SERVER;
const configuredDevServerLatch = createDevServerFallbackLatch();
const isPackaged = app.isPackaged;

// Keep the renderer at full speed while the window is blurred or occluded
// (pattern lifted from Hermes desktop). The transcript streams through a
// 33ms paint timer (Hermes STREAM_DELTA_FLUSH_MS; not rAF). Chromium still
// parks rAF and clamps timers for backgrounded/occluded renderers -- without
// these, a live answer freezes the moment focus moves to another window and
// only paints on refocus. `backgroundThrottling: false` on the BrowserWindow
// covers the blurred case; these process-level switches additionally stop
// Chromium from backgrounding or occlusion-throttling the renderer. Must run
// before app `ready`.
app.commandLine.appendSwitch("disable-renderer-backgrounding");
app.commandLine.appendSwitch("disable-backgrounding-occluded-windows");
app.commandLine.appendSwitch("disable-background-timer-throttling");
// Google OAuth ("This browser or app may not be secure") keys off Chromium's
// AutomationControlled blink feature, which sets navigator.webdriver=true in
// Electron. Disable it process-wide before any BrowserWindow/webview is born.
// Must run before app `ready`.
app.commandLine.appendSwitch("disable-blink-features", "AutomationControlled");

// server.py anchors HARNESS_STATE_DIR to ~/.pmharness/state when unset and writes
// token, backend.json, workspace.json, etc. there. Older installs used flat
// ~/.pmharness/*. Prefer state/ on read (state first, then legacy) so a second
// window reusing a live backend adopts the same files the server wrote.
// Inspect mode is fail-closed: never adopt production backend.json / token.
function pmharnessStateDir() {
  return resolveHarnessStateDir();
}

function readPmHarnessStateFile(name) {
  for (const dir of stateFileSearchDirs()) {
    try {
      return fs.readFileSync(path.join(dir, name), "utf8");
    } catch {}
  }
  return null;
}

const { decideBackendPortRefresh } = require("./backend-marker.cjs");
const {
  INTENTIONAL_RESTART_SIGNAL,
  shouldUnlinkBackendMarker,
  classifyBackendExit,
  actionAfterBackendExit,
  isFreshIntentionalRestartSignal,
  shouldCountTowardCrashLoop,
  shouldKeepOwnedLiveBackend,
  shutdownOwnedBackendTree,
  WINDOWS_SHUTDOWN_GRACE_MS,
} = require("./backend-lifecycle.cjs");
const { reapMarionetteBrowsers } = require("./reap-marionette-browsers.cjs");

/** Re-point renderer globals + notify panels after backendPort/token change. */
function reinjectBackendIntoRenderer() {
  try {
    if (win && win.webContents && !win.webContents.isDestroyed()) {
      // Port only — auth stays in main (IPC + onBeforeSendHeaders). Do not
      // expose the loopback token to renderer page scripts (XSS blast radius).
      win.webContents.executeJavaScript(
        `window.__HARNESS_PORT__=${backendPort};window.__HARNESS_INSPECT__=${isInspectMode() ? "true" : "false"};`
      ).catch(() => {});
      win.webContents.send("backend:respawned", backendPort);
    }
  } catch { /* window gone */ }
}

/**
 * If backend.json already points at a different port than our in-memory
 * backendPort (typical after an unexpected respawn or second-window reuse),
 * adopt it so IPC retries stop hammering the dead port.
 */
function tryRefreshBackendPortFromMarker() {
  if (process.env.MARIONETTE_BACKEND_RECEIPT) return false;
  const decision = decideBackendPortRefresh(
    readPmHarnessStateFile("backend.json"),
    backendPort,
  );
  if (!decision.adopt) return false;
  backendPort = decision.port;
  const t = readPmHarnessStateFile("token");
  if (t && t.trim()) harnessToken = t.trim();
  // If the backend moved ports, re-probe which loopback aliases resolve to
  // the same active endpoint for this runtime session.
  void refreshAllowedLoopbackAliases();
  reinjectBackendIntoRenderer();
  return true;
}

// Writes stay synchronous so a crash never loses its last lines; instead the
// file rotates once per launch past a cap (it grew without bound, and the
// diagnostics bundle includes it).
const ELECTRON_LOG_MAX_BYTES = 5 * 1024 * 1024;
function rotateElectronLog(file = path.join(os.homedir(), ".pmharness", "electron.log"), maxBytes = ELECTRON_LOG_MAX_BYTES) {
  try {
    if (fs.statSync(file).size > maxBytes) fs.renameSync(file, `${file}.1`);
  } catch { /* missing log or rename race: keep logging */ }
}
rotateElectronLog();

// Persistent main-process log, shared with the backend [out]/[err] lines under
// ~/.pmharness/electron.log so a death is always diagnosable after the fact.
function logMain(msg) {
  try {
    const safe = secretVault.redactText(String(msg == null ? "" : msg));
    fs.appendFileSync(
      path.join(os.homedir(), ".pmharness", "electron.log"),
      `${new Date().toISOString()} ${safe}\n`
    );
  } catch { /* logging must never throw */ }
}

// Safety net. A stray async throw (or a send() on a renderer torn down mid-stream)
// must NOT take down the whole app: previously an uncaught exception in main
// exited the process, orphaned the backend, and the renderer then reconnected to
// a dead port -- so the LLM stream, CodeGraph, wiki, and terminal all went dark at
// once. Log loudly and stay alive instead of crashing.
process.on("uncaughtException", (err) => {
  logMain(`[uncaughtException] ${err && err.stack ? err.stack : err}`);
});
process.on("unhandledRejection", (reason) => {
  logMain(`[unhandledRejection] ${reason && reason.stack ? reason.stack : reason}`);
});

// One running instance per machine. A second launch (double-click, Dock, or a
// checkout's start.sh on top of the installed app) otherwise spawns a SECOND
// backend on a different port; the two fight over the marker and the live
// renderer's connections get pulled out from under it -- observed as a mid-session
// respawn that kills graph/wiki/terminal at once. Hand focus to the first instance.
const gotSingleInstanceLock = isDev || app.requestSingleInstanceLock();
if (!gotSingleInstanceLock) {
  app.quit();
} else {
  app.on("second-instance", (_event, argv) => {
    const link = (argv || []).find((a) => typeof a === "string" && a.startsWith("marionette://"));
    if (link) {
      try { applyWikiConnectDeepLink(link); } catch (err) {
        logMain(`wiki-connect second-instance failed: ${err && err.message ? err.message : err}`);
      }
    }
    const w = BrowserWindow.getAllWindows()[0];
    if (w) { try { if (w.isMinimized()) w.restore(); w.show(); w.focus(); } catch { /* ignore */ } }
  });
}

// Custom protocol so portablellm.wiki can hand credentials back after signup:
//   marionette://wiki-connect?url=<personal LLM URL>
// Registered for packaged + unpackaged (dev) launches.
function registerMarionetteProtocol() {
  try {
    if (process.defaultApp) {
      if (process.argv.length >= 2) {
        app.setAsDefaultProtocolClient("marionette", process.execPath, [
          path.resolve(process.argv[1]),
        ]);
      }
    } else {
      app.setAsDefaultProtocolClient("marionette");
    }
  } catch (err) {
    logMain(`setAsDefaultProtocolClient failed: ${err && err.message ? err.message : err}`);
  }
}

const {
  parseWikiConnectDeepLink,
  isLoopbackWikiConnectUrl,
  isTrustedWikiConnectApiBase,
} = require("./wiki-connect.cjs");

let wikiConnectQueue = [];
// Debounce loopback "wiki linked" notifies: did-navigate + did-finish-load can
// both fire for one handoff, and we must never target a popout BrowserWindow.
let _wikiConnectedNotifyAt = 0;

/** Always notify the MAIN Marionette window — never the Connect popout. */
function notifyMainWikiConnected(payload) {
  const now = Date.now();
  if (now - _wikiConnectedNotifyAt < 750) return false;
  _wikiConnectedNotifyAt = now;
  try {
    if (!win || win.isDestroyed()) return false;
    try {
      if (win.isMinimized()) win.restore();
      win.show();
      win.focus();
    } catch { /* ignore */ }
    try {
      win.webContents.send("wiki:connected", payload || { ok: true });
    } catch { /* ignore */ }
    return true;
  } catch (err) {
    logMain(`wiki-connect notify failed: ${err && err.message ? err.message : err}`);
    return false;
  }
}

async function applyWikiConnectDeepLink(raw) {
  const parsed = parseWikiConnectDeepLink(raw);
  if (!parsed || !parsed.api_base) {
    logMain(`wiki-connect ignored (unparseable): ${String(raw).slice(0, 120)}`);
    return { ok: false, error: "unparseable" };
  }
  // Custom protocols can be opened by other apps/pages. Fail closed on hosts
  // outside loopback + portablellm.wiki (backend still normalizes personal URLs).
  if (!isTrustedWikiConnectApiBase(parsed.api_base)) {
    logMain("wiki-connect rejected untrusted api_base host");
    try {
      dialog.showErrorBox(
        "Wiki connect blocked",
        "That wiki-connect link points at an untrusted host. Use Connect from State → Wiki, or a portablellm.wiki / local handoff link.",
      );
    } catch { /* headless / early boot */ }
    return { ok: false, error: "untrusted_api_base" };
  }
  // Backend may not be up yet on cold-start protocol launch — queue and flush
  // after waitForBackend.
  if (!backendPort) {
    wikiConnectQueue.push(raw);
    return { ok: false, error: "queued" };
  }
  try {
    // Confirm before writing credentials — deep links have no nonce (unlike
    // the loopback /api/wiki/connect handoff).
    const confirm = dialog.showMessageBoxSync({
      type: "question",
      buttons: ["Connect", "Cancel"],
      defaultId: 0,
      cancelId: 1,
      title: "Connect wiki?",
      message: "Link this Marionette install to a portable LLM wiki?",
      detail: String(parsed.api_base).slice(0, 280),
    });
    if (confirm !== 0) {
      logMain("wiki-connect cancelled by user");
      return { ok: false, error: "cancelled" };
    }
    const body = { api_base: parsed.api_base };
    if (parsed.owner_token) body.owner_token = parsed.owner_token;
    const res = await backendRequest("POST", "/api/wiki/config", body);
    logMain(`[wiki-connect] saved api_base=${(res && res.api_base) || parsed.api_base}`);
    notifyMainWikiConnected(res || { ok: true });
    return { ok: true, result: res };
  } catch (err) {
    logMain(`wiki-connect apply failed: ${err && err.message ? err.message : err}`);
    return { ok: false, error: String(err && err.message ? err.message : err) };
  }
}

function flushWikiConnectQueue() {
  const q = wikiConnectQueue.splice(0, wikiConnectQueue.length);
  for (const raw of q) {
    applyWikiConnectDeepLink(raw).catch(() => {});
  }
}

function wireWikiConnectNavigation(contents) {
  if (!contents || contents.__wikiConnectWired) return;
  contents.__wikiConnectWired = true;
  const intercept = (url) => {
    if (typeof url === "string" && url.toLowerCase().startsWith("marionette://wiki-connect")) {
      try { applyWikiConnectDeepLink(url); } catch (err) {
        logMain(`wiki-connect navigate failed: ${err && err.message ? err.message : err}`);
      }
      return true;
    }
    return false;
  };
  contents.on("will-navigate", (e, url) => {
    if (intercept(url)) e.preventDefault();
  });
  contents.on("will-redirect", (e, url) => {
    if (intercept(url)) e.preventDefault();
  });
  // Loopback handoff: popout lands on http://127.0.0.1:PORT/api/wiki/connect
  // after mint. Notify the MAIN window (not the popout) so State → Wiki refreshes.
  // Prefer did-finish-load so wiki.json is fully written before status revalidate.
  contents.on("did-finish-load", () => {
    try {
      const url = contents.getURL();
      if (!isLoopbackWikiConnectUrl(url)) return;
      notifyMainWikiConnected({ ok: true, via: "loopback" });
    } catch { /* ignore */ }
  });
}

// ---- login-shell environment capture (macOS Finder/Dock launch fix) --------
// When a packaged app is launched from Finder/Dock (not a terminal), macOS gives
// it a MINIMAL launchd environment: it is missing the user's real PATH, their
// ssh-agent socket (SSH_AUTH_SOCK), and anything set in ~/.zprofile/.zshrc/etc.
// That is exactly why `ssh <host>` (and tools resolved off PATH) behave
// differently inside the app than in a real terminal -- the agent keys and
// ~/.ssh host aliases resolve against a stripped env. We fix this the same way
// VS Code / Hyper do: run the user's LOGIN+INTERACTIVE shell once, dump its
// environment, and merge the missing vars in. Cached for the process lifetime.
let _shellEnvCache = null;
function loginShellEnv() {
  if (_shellEnvCache !== null) return _shellEnvCache;
  // Windows GUI launches inherit a stripped PATH; recover registry + profile dirs.
  if (process.platform === "win32") {
    _shellEnvCache = windowsShellEnv();
    return _shellEnvCache;
  }
  _shellEnvCache = {};
  try {
    const { execFileSync } = require("node:child_process");
    const shellPath = process.env.SHELL || "/bin/zsh";
    // A unique marker brackets the `env` dump so we can parse it cleanly even if
    // the user's rc files print banners. -l (login) + -i (interactive) so
    // ~/.zprofile AND ~/.zshrc both run, matching a real terminal.
    const marker = "__PMH_ENV_" + Date.now() + "__";
    const script = `printf '%s\n' '${marker}'; /usr/bin/env; printf '%s\n' '${marker}'`;
    const out = execFileSync(shellPath, ["-l", "-i", "-c", script], {
      encoding: "utf8",
      timeout: 5000,
      stdio: ["ignore", "pipe", "ignore"],
    });
    const parts = out.split(marker);
    if (parts.length >= 3) {
      const body = parts[1];
      for (const line of body.split("\n")) {
        const eq = line.indexOf("=");
        if (eq <= 0) continue;
        const key = line.slice(0, eq);
        const val = line.slice(eq + 1);
        if (key) _shellEnvCache[key] = val;
      }
    }
  } catch (e) {
    // Any failure -> empty merge; the app still works with the launchd env.
    _shellEnvCache = {};
  }
  return _shellEnvCache;
}

let backend = null;
let desktopBrowserBridge = null;
const computerController = require("./computer-controller.cjs").createComputerController({
  createNative: () => require("./native-computer.cjs").createNativeComputer({ app }),
  requestApproval: async target => {
    if (!win || win.isDestroyed()) return false;
    const answer = await dialog.showMessageBox(win, {
      type: "question", title: "Allow computer control?",
      message: `Allow this conversation to view and control ${target.name}?`,
      detail: "The pilot can read this app's accessibility content, capture its selected window, and send mouse and keyboard input. Content is sent to your selected model provider. Access ends when you switch sessions or choose Stop computer control. This does not approve purchases, messages, deletion, or other sensitive actions.",
      buttons: ["Deny", "Allow for this session"], defaultId: 0, cancelId: 0, noLink: true,
    });
    return answer.response === 1;
  },
  onState: state => { if (win && !win.isDestroyed()) win.webContents.send("computer:state", state); },
});
const browserController = require("./browser-controller.cjs").createBrowserController({
  resolveGuest: id => {
    const contents = require("electron").webContents.fromId(id);
    return contents && !contents.isDestroyed() && win && !win.isDestroyed()
      && contents.getType() === "webview" && contents.hostWebContents === win.webContents
      && contents.session === session.fromPartition("persist:browser") ? contents : null;
  },
  activateTab: payload => win?.webContents.send("browser:activateTab", payload),
  focus: contents => { win?.focus(); contents.focus(); },
  screenshotDir: path.join(app.getPath("temp"), "marionette-browser-shots"),
});

async function connectDesktopBrowser() {
  if (!desktopBrowserBridge) {
    desktopBrowserBridge = createBrowserBridge({ dispatch: async (payload, signal) => {
      if (payload.action === "computer") return computerController.dispatch(payload, signal);
      if (payload.session_id && computerController.getSession() !== payload.session_id) {
        computerController.setSession(payload.session_id);
      }
      if (!browserController.readyForSession(payload.session_id)) {
        win?.webContents.send("browser:openForSession", payload.session_id);
        while (!signal.aborted && computerController.getSession() === payload.session_id && !browserController.readyForSession(payload.session_id)) await new Promise(resolve => setTimeout(resolve, 20));
      }
      if (signal.aborted || computerController.getSession() !== payload.session_id) throw new Error("Browser opening cancelled.");
      return browserController.dispatch(payload, signal);
    } });
    await desktopBrowserBridge.listen();
  }
  const response = await _backendRequestOnce("POST", "/api/browser/controller", {
    port: desktopBrowserBridge.server.address().port,
    token: desktopBrowserBridge.token,
  }, "", undefined, { timeoutMs: 5000, maxBytes: 65536 });
  const result = require("./json-response.mjs").parseJSONResponse(response, "/api/browser/controller");
  if (result.ok !== true) throw new Error("Desktop browser registration failed.");
}
let backendPort = 8799;
/** True when this Electron process spawned the live backend (vs adopted via marker). */
let backendOwned = false;
let win = null;
// Marionette is dark-only. Pin the native appearance so macOS vibrancy does
// not flash a light NSVisualEffectView on a light-mode Mac before the page
// covers it.
try { nativeTheme.themeSource = "dark"; } catch { /* older Electron */ }
const translucency = createTranslucencyController({
  getWindow: () => win,
  log: (msg) => { try { logMain(msg); } catch { /* logging must never throw */ } },
});
let quitting = false;
// Self-dev Vite dev server: when Live Self-Editing is on, we serve the React UI
// from a Vite dev server (real HMR) instead of the prebuilt dist/, so edits to
// webapp/src/** are live with no rebuild/restart. Null until started.
let viteProc = null;
let viteUrl = null;
// Instance-local auth token, minted by main and handed to BOTH the backend (via
// HARNESS_TOKEN env) and the renderer. Previously each backend generated its own
// token and wrote it to a SHARED ~/.pmharness/token file (last-writer-wins). When
// an update relaunch (or a crash) left a stale backend alive on the old port, the
// shared file no longer matched the backend the renderer was actually talking to,
// so every request 403'd and the whole UI read as "disconnected". Owning the
// token here makes renderer<->backend agree by construction, independent of the
// shared file and any stale second instance. The reuse path (below) adopts the
// running backend's token instead of this freshly-minted one.
let harnessToken = crypto.randomBytes(16).toString("hex");
// Stable for this Electron process only. Backend restarts (self-edit apply,
// crash respawn) inherit it via env so boot cost/savings meters restore from
// disk; a full app quit+relaunch mints a new id and the status bar starts fresh.
const harnessAppRunId = process.env.HARNESS_APP_RUN_ID || crypto.randomBytes(16).toString("hex");
// Backends bind to the canonical 127.0.0.1 host; allow other loopback aliases
// (like `localhost` or `::1`) only if they resolve to the same active
// endpoint for this runtime.
let allowedLoopbackHostnames = new Set(["127.0.0.1"]);

async function refreshAllowedLoopbackAliases() {
  try {
    const next = await probeActiveLoopbackAliasesForPort(backendPort);
    // Ensure the canonical host is always allowed even if probing fails.
    next.add("127.0.0.1");
    allowedLoopbackHostnames = next;
  } catch {
    // Token injection correctness is more important than probing aliases.
    allowedLoopbackHostnames = new Set(["127.0.0.1"]);
  }
}
// Timestamps of recent unexpected respawns -- caps a crash loop (see backend.on exit).
let respawnTimes = [];
// Coalesces concurrent startBackend() calls. Two overlapping starts (app 'ready'
// racing 'activate', or a respawn racing a reopen) each spawned a backend on a
// fresh port before either marker was written -- two processes then hit the same
// Puppetmaster SQLite and one died with "database is locked", disconnecting the
// UI. A single in-flight promise guarantees at most one backend launch at a time.
let startInFlight = null;

// Freeze the choice before bootstrap yields. Every runtime consumer uses this root.
let selectedRepoRoot = null;
function resolveRepoRoot() {
  if (selectedRepoRoot) return selectedRepoRoot;
  selectedRepoRoot = isPackaged
    ? selectPackagedCheckout({ selfDev: selfDevEnabled(), selfDevCheckout: selfDevCheckout() })
    : (process.env.MARIONETTE_CHECKOUT || process.env.HARNESS_CHECKOUT || path.resolve(__dirname, "..", ".."));
  return selectedRepoRoot;
}

function venvPython(repoRoot) {
  return process.platform === "win32"
    ? path.join(repoRoot, ".venv", "Scripts", "python.exe")
    : path.join(repoRoot, ".venv", "bin", "python");
}

// Live-UI mode: serve the React renderer from a Vite HMR dev server instead of
// the prebuilt dist/, so edits to webapp/src/** are live with no rebuild. The
// backend already always runs from the editable source checkout (Marionette is
// source-run), so this toggle governs the UI only. Sourced from MARIONETTE_SELF_DEV
// env or ~/.pmharness/self-dev.json so the UI can toggle it durably. Persisted in
// userData-adjacent state, not the repo.
function selfDevConfigPath() {
  return path.join(os.homedir(), ".pmharness", "self-dev.json");
}
function selfDevCheckout() {
  try {
    const config = JSON.parse(fs.readFileSync(selfDevConfigPath(), "utf8"));
    return typeof config.checkout === "string" && path.isAbsolute(config.checkout) ? config.checkout : null;
  } catch { return null; }
}
function selfDevEnabled() {
  const env = String(process.env.MARIONETTE_SELF_DEV || "").toLowerCase();
  if (env === "1" || env === "true" || env === "yes") return true;
  if (env === "0" || env === "false" || env === "no") return false;
  try {
    const j = JSON.parse(fs.readFileSync(selfDevConfigPath(), "utf8"));
    return !!(j && j.enabled);
  } catch { return false; }
}
function setSelfDevEnabled(enabled) {
  try {
    fs.mkdirSync(path.dirname(selfDevConfigPath()), { recursive: true });
    fs.writeFileSync(selfDevConfigPath(), JSON.stringify({ enabled: !!enabled, checkout: resolveRepoRoot() }, null, 2));
    return true;
  } catch { return false; }
}

// Live React needs the checkout's webapp with installed deps (the Vite binary).
function viteDevViable(repoRoot) {
  try {
    return fs.existsSync(path.join(repoRoot, "webapp", "node_modules", ".bin", "vite")) &&
           fs.existsSync(path.join(repoRoot, "webapp", "src"));
  } catch { return false; }
}

// Whether the renderer should be served from the Vite HMR dev server (live React)
// rather than the prebuilt dist/. Only when Live UI is toggled on and the webapp
// checkout is usable; never in the classic dev flow (PMHARNESS_DEV_SERVER already
// owns it).
function shouldUseViteDev(repoRoot) {
  return !isDev && selfDevEnabled() && viteDevViable(repoRoot);
}

// Start (or reuse) a Vite dev server for the editable webapp. Returns its URL, or
// null if it can't start -- callers fall back to loadFile(dist). The renderer
// talks to the backend over IPC (window.harnessIPC), so Vite's /api proxy is
// irrelevant here; we only need the HMR-served page.
async function ensureViteDevServer(repoRoot) {
  if (viteUrl && viteProc && viteProc.exitCode === null) return viteUrl;
  if (!viteDevViable(repoRoot)) return null;
  const webappDir = path.join(repoRoot, "webapp");
  const viteBin = path.join(webappDir, "node_modules", ".bin",
    process.platform === "win32" ? "vite.cmd" : "vite");
  const port = await freePort();
  const url = `http://127.0.0.1:${port}`;
  try {
    viteProc = spawn(viteBin, ["--host", "127.0.0.1", "--port", String(port), "--strictPort", "--clearScreen", "false"], {
      cwd: webappDir,
      env: { ...process.env },
      stdio: ["ignore", "pipe", "pipe"],
      windowsHide: true,
      // .cmd shims on Windows only spawn through a shell (Node CVE-2024-27980 guard)
      shell: process.platform === "win32",
    });
    viteProc.stdout.on("data", (d) => _dbg2(`[vite] ${d}`));
    viteProc.stderr.on("data", (d) => _dbg2(`[vite:err] ${d}`));
    viteProc.on("exit", (code) => { _dbg2(`[vite] exited code=${code}`); viteProc = null; viteUrl = null; });
  } catch (e) {
    _dbg2(`[vite] spawn failed: ${e && e.message}`);
    viteProc = null;
    return null;
  }
  // Wait for the dev server to answer before we point the window at it.
  const ready = await new Promise((resolve) => {
    const start = Date.now();
    const probe = () => {
      const req = http.get({ host: "127.0.0.1", port, path: "/", timeout: 1500 }, (res) => {
        res.destroy();
        resolve(true);
      });
      req.on("error", () => {
        if (Date.now() - start > 20000) return resolve(false);
        setTimeout(probe, 300);
      });
      req.on("timeout", () => { req.destroy(); });
    };
    probe();
  });
  if (!ready) {
    _dbg2("[vite] dev server did not become ready; falling back to dist");
    cleanupVite();
    return null;
  }
  viteUrl = url;
  _dbg2(`[vite] dev server ready at ${url} (live React HMR)`);
  return viteUrl;
}

function cleanupVite() {
  if (viteProc) {
    try { viteProc.kill(); } catch { /* already gone */ }
    viteProc = null;
  }
  viteUrl = null;
}

// Point the window at the right renderer source: the classic dev server, the
// self-dev Vite HMR server (live React), or the prebuilt dist/ bundle.
// After a matching classic-dev fail-load, the process-local latch stays on
// dist for this process (including later loadRenderer calls).
async function loadRenderer() {
  if (!win) return;
  if (isDev) {
    if (resolveClassicDevRendererSource({
      configuredDevServerUrl: process.env.PMHARNESS_DEV_SERVER,
      abandoned: configuredDevServerLatch.isAbandoned(),
    }) === "dev") {
      win.loadURL(process.env.PMHARNESS_DEV_SERVER);
      return;
    }
    win.loadFile(resolveDistIndex());
    return;
  }
  if (shouldUseViteDev(resolveRepoRoot())) {
    const url = await ensureViteDevServer(resolveRepoRoot());
    if (url) { win.loadURL(url); return; }
  } else {
    cleanupVite();  // self-dev turned off -> stop the dev server
  }
  win.loadFile(resolveDistIndex());
}

// Resolve which built renderer to load. The packaged app normally serves the
// dist baked into app.asar (path.join(__dirname, "..", "dist")), which is FROZEN
// at build time -- so a `npm run build` in the editable checkout (where the
// backend runs from) never shows up, and UI edits appear stale until an
// Update & Relaunch or a manual asar repack. Marionette is source-run, so prefer
// the checkout's freshly-built webapp/dist/index.html when it exists; fall back
// to the bundled dist otherwise. This makes `npm run build` the source of truth
// for the UI on the next relaunch, matching how backend edits already go live.
function resolveDistIndex() {
  const bundled = path.join(__dirname, "..", "dist", "index.html");
  try {
    const checkoutDist = path.join(resolveRepoRoot(), "webapp", "dist", "index.html");
    // Prefer the checkout build WHENEVER it exists and is non-empty. Its mere
    // existence means the user ran `npm run build` in the source checkout (where
    // the backend runs from), which is the explicit signal that the checkout is
    // the UI source of truth. We deliberately do NOT compare mtimes: an asar
    // repack stamps the bundled index.html with "now", which would spuriously
    // out-date a valid fresh checkout build and pin the UI to the stale bundled
    // dist -- the exact bug that made rebuilt Steer/Queue UI never appear.
    if (fs.existsSync(checkoutDist) && checkoutDist !== bundled) {
      let ok = false;
      try { ok = fs.statSync(checkoutDist).size > 0; } catch { ok = false; }
      if (ok) {
        _dbg2(`loadRenderer: using checkout dist (${checkoutDist})`);
        return checkoutDist;
      }
    }
  } catch (e) {
    try { _dbg2(`resolveDistIndex fallback: ${e && e.message ? e.message : e}`); } catch {}
  }
  return bundled;
}

function freePort() {
  return new Promise((resolve) => {
    const srv = net.createServer();
    srv.listen(0, "127.0.0.1", () => {
      const p = srv.address().port;
      srv.close(() => resolve(p));
    });
  });
}

function waitForBackend(port, timeoutMs = 20000) {
  const start = Date.now();
  return new Promise((resolve, reject) => {
    const probe = () => {
      const req = http.get({ host: "127.0.0.1", port, path: "/api/config", timeout: 2000 }, (res) => {
        res.destroy();
        resolve(true);
      });
      req.on("error", () => {
        if (Date.now() - start > timeoutMs) return reject(new Error("backend did not start"));
        setTimeout(probe, 300);
      });
      req.on("timeout", () => { req.destroy(); });
    };
    probe();
  });
}

// Single-backend-per-machine: a marker file records the live backend port so a
// second window REUSES it instead of spawning another process on the same SQLite
// state (which causes "database is locked"). The marker is validated by a health
// probe before reuse; stale markers are ignored.
function markerPath() {
  const dir = pmharnessStateDir();
  try { fs.mkdirSync(dir, { recursive: true }); } catch {}
  return path.join(dir, "backend.json");
}

function unlinkMarkerIfOwned(childPid, owned) {
  if (!shouldUnlinkBackendMarker(owned) || !Number.isSafeInteger(childPid) || childPid <= 0) return;
  const paths = [markerPath()];
  if (!isInspectMode()) {
    paths.push(path.join(pmharnessHome(), "backend.json"));
  }
  for (const p of paths) {
    try {
      const marker = JSON.parse(fs.readFileSync(p, "utf8"));
      if (marker && marker.pid === childPid) fs.unlinkSync(p);
    } catch {}
  }
}

function consumeIntentionalRestartSignal() {
  const raw = readPmHarnessStateFile(INTENTIONAL_RESTART_SIGNAL);
  const intentional = isFreshIntentionalRestartSignal(raw);
  if (!raw) return false;
  for (const dir of stateFileSearchDirs()) {
    try { fs.unlinkSync(path.join(dir, INTENTIONAL_RESTART_SIGNAL)); } catch {}
  }
  return intentional;
}

function startBackend() {
  // Coalesce overlapping starts onto one in-flight promise so we never launch a
  // second backend against the same SQLite while the first is still starting up.
  if (startInFlight) return startInFlight;
  // Browser-controller registration is a side registration, not backend
  // readiness: a slow or failed POST used to reject the whole start, so a crash
  // respawn skipped re-pointing the renderer at the new port.
  startInFlight = _startBackendOnce()
    .then(() => connectDesktopBrowser().catch((e) => {
      logMain(`[backend] desktop browser registration failed: ${e && e.message ? e.message : e}`);
    }))
    .finally(() => { startInFlight = null; });
  return startInFlight;
}

async function _startBackendOnce() {
  if (backendOwned && shouldKeepOwnedLiveBackend({ child: backend, backendOwned, quitting })) {
    logMain(`[backend] keeping the live backend this app started on ${backendPort}`);
    return;
  }
  if (process.env.MARIONETTE_BACKEND_RECEIPT) {
    const attached = await attachBackend(process.env.MARIONETTE_BACKEND_RECEIPT, resolveRepoRoot());
    backendPort = attached.receipt.port;
    harnessToken = attached.token;
    backend = null;
    backendOwned = false;
    void refreshAllowedLoopbackAliases();
    void unlockAdoptedBackend();
    return;
  }
  // Reuse requires authentication and matching source identity. A marker is
  // discovery metadata, never authority to terminate the referenced process.
  const expectedIdentity = currentBackendIdentity({
    repoRoot: resolveRepoRoot(),
    appVersion: app.getVersion(),
  });
  try {
    const raw = readPmHarnessStateFile("backend.json");
    const candidateToken = (readPmHarnessStateFile("token") || "").trim();
    let authenticated = false;
    let probeErr = null;
    const preview = (() => {
      try { return raw ? JSON.parse(raw) : null; } catch { return null; }
    })();
    if (preview && preview.port) {
      try {
        await waitForAuthenticatedBackend({
          port: preview.port,
          token: candidateToken,
          timeoutMs: 2000,
        });
        authenticated = true;
      } catch (err) {
        probeErr = err;
      }
    }
    const verdict = decideBackendReuse({
      markerRaw: raw,
      expectedIdentity,
      authenticated,
    });
    if (verdict.action === "reuse" && verdict.marker) {
      backendPort = verdict.marker.port;
      backend = null; // not ours to kill
      backendOwned = false;
      if (candidateToken) harnessToken = candidateToken;
      console.log(`[backend] reusing existing backend on ${backendPort} (identity match)`);
      void refreshAllowedLoopbackAliases();
      void unlockAdoptedBackend();
      return;
    }
    if (verdict.action === "replace" && verdict.marker) {
      const successorLeftover = authenticated
        && verdict.reason === "identity_mismatch"
        && isSameCheckoutSuccessor(verdict.marker, expectedIdentity);
      if (successorLeftover) {
        // SAFETY: HTTP stop of our leftover after update. Never process.kill(marker.pid).
        try {
          await requestAuthenticatedBackendStop({
            port: verdict.marker.port,
            token: candidateToken,
          });
        } catch (stopErr) {
          throw Object.assign(new Error(
            `Backend marker cannot be reused (${verdict.reason}); authenticated stop failed. Stop it through its owner before relaunching.`
          ), { code: "BACKEND_NOT_OWNED", cause: stopErr });
        }
        consumeIntentionalRestartSignal();
        logMain("[backend] same-checkout leftover stopped after update; spawning replacement");
      } else {
        let ownerAbsent = false;
        if (Number.isSafeInteger(verdict.marker.pid) && verdict.marker.pid > 0) {
          try { process.kill(verdict.marker.pid, 0); }
          catch (err) { ownerAbsent = err.code === "ESRCH"; }
        }
        if (ownerAbsent && !authenticated && probeErr && probeErr.code === "ECONNREFUSED") {
          // The CLI repeats these checks under its state lease before token initialization.
          logMain("[backend] absent owner and refused endpoint; attempting same-state restart under launch lease");
        } else {
          throw Object.assign(new Error(
            `Backend marker cannot be reused (${verdict.reason}); its process is not owned by this client. Stop it through its owner before relaunching.`
          ), { code: "BACKEND_NOT_OWNED" });
        }
      }
    } else if (raw) {
      throw Object.assign(new Error("Backend marker is invalid; resolve its state through the owner before relaunching."),
        { code: "BACKEND_NOT_OWNED" });
    }

  } catch (probeErr) {
    if (probeErr && probeErr.code === "BACKEND_NOT_OWNED") throw probeErr;
    throw Object.assign(probeErr, { code: "BACKEND_NOT_OWNED" });
  }

  // 1b. If a self-update is applying (git pull + rebuild), do NOT spawn a fresh
  // backend against the same state -- park until the update finishes or its
  // marker goes stale, so a mid-update relaunch can't race the rebuild.
  for (let i = 0; i < 40; i++) {
    const live = readLiveUpdateMarker(path.join(os.homedir(), ".pmharness"));
    if (!live) break;
    console.log(`[backend] update in progress (pid ${live.pid}); parking...`);
    await new Promise((r) => setTimeout(r, 500));
  }

  // 2. Spawn a fresh backend on a free port and record the marker.
  backendPort = await freePort();
  // Backend resolution: the source checkout the app runs from (see
  // resolveRepoRoot). Marionette always runs the backend from the repo's venv --
  // `python -m harness.cli` -- so self-edits go live on the next restart.
  const repoRoot = resolveRepoRoot();

  const _dbg = (msg) => { try { fs.appendFileSync(path.join(os.homedir(), ".pmharness", "electron.log"), `${new Date().toISOString()} ${msg}\n`); } catch {} };

  // Merge the user's real login-shell environment UNDER process.env so the
  // backend (and every run_command it spawns -- ssh, git, etc.) sees the same
  // PATH, ssh-agent socket, and profile vars it would in a terminal. process.env
  // still wins for anything the app set deliberately. A GUI launch (Dock/Finder
  // or the `marionette` launcher) gets a stripped launchd env, so we fill it in
  // for every non-dev run; classic terminal dev (PMHARNESS_DEV_SERVER) already
  // has a full env, so we skip the extra login-shell spawn there.
  const _shellEnv = isDev ? {} : loginShellEnv();
  // PYTHONUNBUFFERED: stream backend stdout/stderr to the log immediately instead
  // of sitting in a pipe buffer (that buffering hid the real startup/crash lines
  // and left a ~20-min gap between "spawning" and "GUI on" in the log).
  // Do NOT default HARNESS_REPO to repoRoot (the Marionette checkout). That env
  // is the user's open project: when unset, the backend restores the last
  // project from workspace.json, or opens nothing on first launch. Forcing the
  // checkout here made every launch look like "Marionette" was the project.
  // Marionette-only model registry — never rewrite ~/.puppetmaster/models.json
  // while Cursor MCP also uses that shared file.
  // Do not redeclare `const path` in this function: it TDZ-shadows the module
  // import and crashes startBackend before spawn (blank UI / ECONNREFUSED :8799).
  const marionetteModels = path.join(
    process.env.USERPROFILE || process.env.HOME || "",
    ".pmharness",
    "marionette-models.json",
  );
  const harnessStateDir = process.env.HARNESS_STATE_DIR || resolveHarnessStateDir();
  const customEnv = buildPuppetmasterBackendEnv({
    ..._shellEnv,
    ...process.env,
    PYTHONUNBUFFERED: "1",
    HARNESS_TOKEN: harnessToken,
    HARNESS_APP_RUN_ID: harnessAppRunId,
    HARNESS_STATE_DIR: harnessStateDir,
    // App source root (not the user's project). Backend excludes this path
    // from boot restore + PROJECTS recents so Marionette never auto-opens itself.
    MARIONETTE_APP_ROOT: repoRoot,
    // harness/parent_watch.py: a crash or force-quit sends the detached
    // backend no signal, so it shuts itself down when this pid is gone.
    HARNESS_PARENT_PID: String(process.pid),
  }, {
    modelsPath: marionetteModels,
    ...(isInspectMode(process.env) ? { stateDir: harnessStateDir } : {}),
  });
  try {
    const { safeStorage } = require("electron");
    secretVault.injectEnv({
      stateDir: customEnv.HARNESS_STATE_DIR,
      safeStorage,
      agentId: "default",
      target: customEnv,
    });
  } catch (_) {
    /* vault optional at spawn */
  }
  // Packaged: never pass HARNESS_REPO — a process-level value (often the app
  // checkout on Windows) would skip workspace.json restore in the backend.
  // Dev: only omit when unset so an explicit dev-shell override still works.
  if (isPackaged) {
    delete customEnv.HARNESS_REPO;
  } else if (!process.env.HARNESS_REPO) {
    delete customEnv.HARNESS_REPO;
  }

  // Point PMHARNESS_PYTHON at the checkout's venv interpreter for dispatching
  // Puppetmaster / implement workers. The venv has editable harness + puppetmaster
  // (the live source); the backend's resolver validates puppetmaster-importability
  // before trusting it.
  if (!customEnv.PMHARNESS_PYTHON) {
    const venvPy = venvPython(repoRoot);
    if (fs.existsSync(venvPy)) customEnv.PMHARNESS_PYTHON = venvPy;
  }

  // CodeGraph runs off the system `node` + the `codegraph` binary from the
  // installed Puppetmaster (the installer ensures both). No bundled-node shim is
  // needed in the source-run model.

  // The master key of the saved API keys and of encrypted sessions goes to the
  // backend on stdin, never in env or argv. "{}" tells it encryption is set up
  // but the key is not here.
  let sealLine = null;
  try {
    const { safeStorage } = require("electron");
    sealLine = sealKeys.spawnLine({
      stateDir: customEnv.HARNESS_STATE_DIR, safeStorage, installed: isPackaged,
    });
  } catch (e) {
    logMain(`[seal] key read failed: ${e && e.message ? e.message : e}`);
  }
  if (sealLine) customEnv.HARNESS_SEAL_STDIN = "1";

  const py = process.env.PMHARNESS_PYTHON || venvPython(repoRoot);
  _dbg(`spawning python backend: ${py} cwd=${repoRoot} port=${backendPort}`);
  backend = spawn(py, ["-m", "harness.cli", "gui", "--port", String(backendPort)], {
    cwd: repoRoot,
    env: customEnv,
    stdio: [sealLine ? "pipe" : "ignore", "pipe", "pipe"],
    windowsHide: true,
    // POSIX: own process group so quit can signal the WHOLE tree (backend +
    // workers + codegraph node + wiki). Signalling just the backend pid orphans
    // those children; survivors hold the SQLite lock and ports, and the next
    // fast relaunch dies against them ("stuck until manual restart").
    detached: process.platform !== "win32",
  });
  backendOwned = true;
  const spawnedBackend = backend;
  const spawnedPid = backend.pid;
  if (sealLine && backend.stdin) {
    backend.stdin.on("error", (e) => logMain(`[seal] stdin write failed: ${e.message}`));
    backend.stdin.end(sealLine);
  }

  backend.on("error", (e) => _dbg(`spawn error: ${e.message}`));
  // Unexpected death keeps the window and respawns Python. POST /api/restart
  // relaunches the whole app so backend + renderer boot together. cleanupBackend()
  // nulls `backend` on Electron-driven teardown, so a non-null ref here means
  // the exit was NOT us. Capture ownership BEFORE clearing the global so we can
  // still unlink our marker (adopted markers stay untouched).
  backend.on("exit", (code, signal) => {
    if (backend !== spawnedBackend) return;
    const wasOurs = spawnedBackend;
    const owned = backendOwned;
    const intentionalRestart = consumeIntentionalRestartSignal();
    backend = null;
    backendOwned = false;
    const exitKind = classifyBackendExit({
      backendRef: wasOurs,
      backendOwned: owned,
      quitting,
      restarting,
      intentionalRestart,
    });
    const next = actionAfterBackendExit(exitKind);
    if (next === "none") {
      return;
    }
    // Unlink using the captured ownership snapshot — the global is already false.
    unlinkMarkerIfOwned(spawnedPid, owned);
    if (next === "relaunch_app") {
      _dbg(`[backend] intentional restart (api/restart) code=${code} signal=${signal} -- relaunching app`);
      relaunchMarionette();
      return;
    }
    _dbg(`[backend EXITED unexpectedly] code=${code} signal=${signal} -- respawning`);
    const now = Date.now();
    respawnTimes = respawnTimes.filter((t) => now - t < 60000);
    if (shouldCountTowardCrashLoop(exitKind)) {
      respawnTimes.push(now);
    }
    if (respawnTimes.length > 5) {
      _dbg("[backend] too many respawns in 60s -- pausing auto-respawn until next activate");
      return;
    }
    startBackend()
      .then(() => {
        _dbg(`[backend] respawned on ${backendPort}`);
        // Re-point the renderer at the new port and signal panels to re-fetch.
        reinjectBackendIntoRenderer();
      })
      .catch((e) => _dbg(`[backend] respawn failed: ${e && e.message}`));
  });
  backend.stdout.on("data", (d) => { _dbg(`[out] ${d}`); process.stdout.write(`[backend] ${d}`); });
  backend.stderr.on("data", (d) => { _dbg(`[err] ${d}`); process.stderr.write(`[backend] ${d}`); });
  await waitForBackend(backendPort);
  try {
    const identity = currentBackendIdentity({
      repoRoot,
      appVersion: app.getVersion(),
    });
    // A reader sees the old file or the whole new one, never a part of it.
    const partial = `${markerPath()}.${process.pid}.tmp`;
    fs.writeFileSync(partial, JSON.stringify(buildBackendMarkerPayload({
      port: backendPort,
      pid: backend.pid,
      identity,
    })));
    fs.renameSync(partial, markerPath());
  } catch {}
  void refreshAllowedLoopbackAliases();
}

// ---- transport seam over IPC: proxy to the local backend ----
function authToken() {
  // Main owns the token (handed to the backend via HARNESS_TOKEN and to the
  // renderer at injection time). Return it directly rather than reading the
  // shared file, which a stale second backend could have overwritten.
  return harnessToken || "";
}

function endpointRequestHeaders(value) {
  const headers = {};
  for (const name of ["X-Harness-Protocol", "X-Harness-Endpoint", "X-Harness-Boot"]) {
    if (value && typeof value[name] === "string") headers[name] = value[name];
  }
  return headers;
}

function _backendRequestOnce(method, apiPath, body, correlationId = "", identityHeaders, policy) {
  return require("./json-request.cjs").requestJSONOnce({
    host: "127.0.0.1", port: backendPort, path: apiPath, method,
    headers: { ...endpointRequestHeaders(identityHeaders), "Content-Type": "application/json", "X-Harness-Token": authToken(), ...(correlationId ? { "X-Correlation-Id": correlationId } : {}) },
  }, body, { request: http.request, ...policy });
}

function _isTransientBackendConnError(err) {
  const code = err && (err.code || err.errno);
  if (code === "ECONNREFUSED" || code === "ECONNRESET" || code === "EPIPE" || code === "ETIMEDOUT") {
    return true;
  }
  const msg = String((err && err.message) || err || "");
  return /ECONNREFUSED|ECONNRESET|socket hang up/i.test(msg);
}

// Retry transient loopback failures only for reads. Writes may already have executed.
// History/wiki/etc. often fetch while the
// backend is mid-respawn on a new port (exit handler -> startBackend); without
// this the renderer paints a raw "harness:getJSON ECONNREFUSED" that clears on
// the next manual refresh. A few short retries cover the usual gap.
async function backendRequest(method, apiPath, body, { retries = 5, delayMs = 200, responseEnvelope = false, correlationId = "", identityHeaders } = {}) {
  const policy = require("./job-metadata-policy.cjs").jobMetadataPolicy(method, apiPath);
  // Metadata must settle within one absolute deadline, including during a
  // backend restart. Legacy read recovery may wait on startInFlight indefinitely.
  const maxRetries = policy ? 0 : retries;
  let lastErr;
  for (let attempt = 0; attempt <= maxRetries; attempt++) {
    try {
      const response = await _backendRequestOnce(method, apiPath, body, correlationId, identityHeaders, policy);
      return responseEnvelope ? response : require("./json-response.mjs").parseJSONResponse(response, apiPath);
    } catch (err) {
      lastErr = err;
      if ((method !== "GET" && method !== "HEAD") || err.status || !_isTransientBackendConnError(err) || attempt === maxRetries) break;
      // Marker may already list a new port (respawn / other window) while our
      // in-memory backendPort is still the dead one -- adopt before retrying.
      tryRefreshBackendPortFromMarker();
      // If a start is already in flight, wait for it before the next try so we
      // hit the new port instead of spinning on the dead one.
      if (startInFlight) {
        try { await startInFlight; } catch { /* start failed; still retry once */ }
        tryRefreshBackendPortFromMarker();
      } else {
        await new Promise((r) => setTimeout(r, delayMs * (attempt + 1)));
      }
    }
  }
  throw lastErr;
}

async function ipcBackendRequest(method, apiPath, body, options) {
  try {
    return await backendRequest(method, apiPath, body, options);
  } catch (err) {
    if (!options?.responseEnvelope) throw err;
    return { kind: "connection-error", message: String(err?.message || err), code: String(err?.code || "") };
  }
}

ipcMain.on("harness:rendererError", (_e, payload) => {
  const p = payload || {};
  logMain(`[rendererError:${p.scope || "app"}] ${p.message || ""}\n${p.stack || ""}${p.componentStack ? `\ncomponentStack:${p.componentStack}` : ""}`);
});
ipcMain.handle("harness:getJSON", (_e, p, options) => ipcBackendRequest("GET", p, undefined, options));
ipcMain.handle("harness:postJSON", (_e, p, body, options) => {
  if (p === "/api/secrets/submit" && body && typeof body === "object") {
    try {
      const { safeStorage } = require("electron");
      secretVault.putSecret({
        stateDir: resolveHarnessStateDir(),
        safeStorage,
        agentId: body.session_id || body.agent_id || "default",
        connector: body.connector,
        field: body.field,
        value: body.value,
      });
    } catch (_) {
      /* Python vault is still authoritative for workers */
    }
  }
  return ipcBackendRequest("POST", p, body, options);
});
ipcMain.handle("secrets:save", (_e, payload) => {
  const { safeStorage } = require("electron");
  return secretVault.putSecret({
    stateDir: resolveHarnessStateDir(),
    safeStorage,
    agentId: payload && payload.agentId,
    connector: payload && payload.connector,
    field: payload && payload.field,
    value: payload && payload.value,
  });
});
ipcMain.handle("secrets:presence", (_e, payload) => {
  return secretVault.presenceOf({
    stateDir: resolveHarnessStateDir(),
    agentId: payload && payload.agentId,
    connector: payload && payload.connector,
    field: payload && payload.field,
  });
});

function sealStateDir() {
  return process.env.HARNESS_STATE_DIR || resolveHarnessStateDir();
}

/** A backend this app did not spawn got no key on stdin: send it now. */
async function unlockAdoptedBackend() {
  try {
    const { safeStorage } = require("electron");
    const masterKey = sealKeys.loadMasterKey({ stateDir: sealStateDir(), safeStorage });
    if (masterKey) await sendSealKey(masterKey);
  } catch (e) {
    logMain(`[seal] unlock of adopted backend failed: ${e && e.message ? e.message : e}`);
  }
}

function sendSealKey(masterKey) {
  return backendRequest("POST", "/api/seal/unlock", { master_key: masterKey.toString("base64") });
}

function sealReply(fn) {
  return async (_e, payload) => {
    try {
      return { ok: true, ...(await fn(payload || {})) };
    } catch (e) {
      return { ok: false, code: String((e && e.code) || "SEAL_FAILED"), error: String((e && e.message) || e) };
    }
  };
}

ipcMain.handle("seal:status", sealReply(() => {
  const { safeStorage } = require("electron");
  return sealKeys.status({ stateDir: sealStateDir(), safeStorage });
}));
ipcMain.handle("seal:enable", sealReply(async () => {
  const { safeStorage } = require("electron");
  const stateDir = sealStateDir();
  const { masterKey, recoveryCode } = sealKeys.enable({ stateDir, safeStorage });
  try {
    await sendSealKey(masterKey);
  } catch (e) {
    // A switch that is on while the backend has no key blocks every new
    // session. Undo it.
    sealKeys.undoEnable({ stateDir, recoveryCode });
    throw e;
  }
  return { recoveryCode };
}));
ipcMain.handle("seal:disable", sealReply(() => {
  sealKeys.disable({ stateDir: sealStateDir() });
  return {};
}));
ipcMain.handle("seal:strict", sealReply((payload) => {
  sealKeys.setStrict({ stateDir: sealStateDir(), strict: payload.strict });
  return {};
}));
ipcMain.handle("seal:recover", sealReply(async (payload) => {
  const { safeStorage } = require("electron");
  const masterKey = sealKeys.recover({ stateDir: sealStateDir(), safeStorage, code: payload.code });
  await sendSealKey(masterKey);
  return {};
}));

// Guards against overlapping relaunches (double-click / rapid toggle).
let restarting = false;

// Quit and reopen the whole app. Hermes CLI uses process replace (os.execvp);
// Electron's equivalent is app.relaunch + exit. Shared by Settings, diagnostic
// "Relaunch Marionette", POST /api/restart, and source-update apply.
function relaunchMarionette() {
  Promise.resolve(cleanupBackend())
    .catch(() => {})
    .finally(() => {
      app.relaunch();
      app.exit(0);
    });
}

// Persist, then quit and reopen so harness/** and the renderer boot together.
// The conversation comes back from the persisted transcript on the next launch.
async function persistAndRelaunch() {
  if (restarting) return { ok: false, error: "relaunch already in progress" };
  restarting = true;
  try {
    try { await backendRequest("POST", "/api/session/persist", {}); } catch { /* older backend: relies on per-turn saves */ }
    relaunchMarionette();
    return { ok: true, relaunching: true };
  } catch (e) {
    restarting = false;
    return { ok: false, error: (e && e.message) || String(e) };
  }
}
ipcMain.handle("harness:restart", () => persistAndRelaunch());
ipcMain.handle("harness:selfDev:get", () => ({ enabled: selfDevEnabled(), viable: viteDevViable(resolveRepoRoot()) }));
ipcMain.handle("harness:selfDev:set", (_e, enabled) => ({ ok: setSelfDevEnabled(!!enabled), enabled: selfDevEnabled() }));
ipcMain.handle("translucency:get", () => ({
  state: translucency.getState(),
  capabilities: translucency.capabilities(),
}));
ipcMain.handle("translucency:set", (_e, payload) => translucency.setState(payload));
ipcMain.handle("translucency:capabilities", () => translucency.capabilities());
const speechBridge = require("./speech-bridge.cjs").createSpeechBridge({
  app, shell, systemPreferences: require("electron").systemPreferences,
  fakeCaptureDevice: app.commandLine.hasSwitch("use-fake-device-for-media-stream"),
});
require("./speech-bridge.cjs").registerSpeechIpc({ ipcMain, bridge: speechBridge });

// Image upload bridge: the renderer hands us raw bytes (File over IPC can't carry
// a browser File object), we POST a multipart body to the backend's /api/upload on
// the loopback port so the saved path matches what the chat/view_image path reads.
// Without this, transport.uploadFile fell back to a bare fetch("/api/upload") which
// has no backend origin in the packaged app -> "Image upload failed".
ipcMain.handle("harness:uploadFile", async (_e, payload, identityHeaders) => {
  try {
    const { name, type, bytes } = payload || {};
    if (!bytes) return [];
    const buf = Buffer.from(bytes); // bytes arrives as an ArrayBuffer/Uint8Array
    const safeName = (name && String(name)) || `image-${Date.now()}.png`;
    const boundary = "----MarionetteUpload" + Math.random().toString(16).slice(2);
    const head = Buffer.from(
      `--${boundary}\r\n` +
      `Content-Disposition: form-data; name="file"; filename="${safeName.replace(/"/g, "")}"\r\n` +
      `Content-Type: ${type || "application/octet-stream"}\r\n\r\n`
    );
    const tail = Buffer.from(`\r\n--${boundary}--\r\n`);
    const body = Buffer.concat([head, buf, tail]);
    return await new Promise((resolve) => {
      const req = http.request({
        host: "127.0.0.1", port: backendPort, path: "/api/upload", method: "POST",
        headers: {
          ...endpointRequestHeaders(identityHeaders),
          "Content-Type": `multipart/form-data; boundary=${boundary}`,
          "Content-Length": body.length,
          "X-Harness-Token": authToken(),
        },
      }, (res) => {
        let b = "";
        res.on("data", (c) => (b += c));
        res.on("end", () => {
          try {
            const parsed = JSON.parse(b || "{}");
            if (res.statusCode >= 400) {
              resolve({
                error: parsed.error || `Upload failed (${res.statusCode})`,
                status: res.statusCode,
                saved: [],
              });
            } else {
              resolve({ saved: parsed.saved || [] });
            }
          } catch {
            resolve({ error: "Upload failed", saved: [] });
          }
        });
      });
      req.on("error", () => resolve({ error: "Upload failed", saved: [] }));
      req.write(body);
      req.end();
    });
  } catch {
    return [];
  }
});

function isAllowedSender(event) {
  if (!win || win.isDestroyed() || event.sender !== win.webContents
    || event.sender.isDestroyed() || event.senderFrame !== event.sender.mainFrame) return false;
  try {
    const url = new URL(event.senderFrame.url);
    url.hash = "";
    url.search = "";
    if (url.href === require("node:url").pathToFileURL(resolveDistIndex()).href) return true;
    return [isDev && process.env.PMHARNESS_DEV_SERVER, viteUrl].some(source =>
      source && url.origin === new URL(source).origin);
  } catch { return false; }
}

// Binary images bypass renderer CORS without widening the backend origin policy.
require("./image-bridge.cjs").registerImageBridge(ipcMain, {
  getBackend: () => ({port: backendPort, token: authToken()}),
  isAllowedSender,
});

// Native folder picker (Cursor-style "Open Folder"). Returns absolute path or null.
ipcMain.handle("harness:pickFolder", async () => {
  const res = await dialog.showOpenDialog({ properties: ["openDirectory", "createDirectory"] });
  if (res.canceled || !res.filePaths || !res.filePaths.length) return null;
  return res.filePaths[0];
});

// SSE stream: bridge backend EventSource-style stream to renderer via events.
//
// Robustness: every event.sender.send() is guarded. When the user stops + swaps
// the model + resends, the renderer tears down the old stream's webContents
// mid-flight; an unguarded send() on a destroyed sender throws "Object has been
// destroyed" -- an UNCAUGHT exception in the Electron main process, which exits
// the whole app (backend orphaned -> respawn on a new port -> ECONNREFUSED ->
// everything dead). We also always abort the upstream backend request and remove
// the one-shot cancel listener so connections + listeners never leak.
//
// Terminal contract (see stream-bridge.cjs): a non-2xx backend response (e.g. a
// 403 from the auth gate) is `:error` with a sanitized status/code payload --
// never `:done`, and never the response body or any token.
ipcMain.on("harness:stream", (event, channelId, apiPath, identityHeaders) => {
  const tok = authToken();
  const streamPath = apiPath;
  let req = null;
  let finished = false;

  // Safe send: never throw if the renderer (webContents) is gone.
  const safeSend = (channel, payload) => {
    try {
      if (event.sender && !event.sender.isDestroyed()) {
        event.sender.send(channel, payload);
      }
    } catch {
      // sender destroyed between the check and the send -- swallow.
    }
  };

  const owned = streamOwnerFor(event.sender);
  const cleanup = () => {
    if (finished) return;
    finished = true;
    if (owned) owned.delete(cleanup);
    try { ipcMain.removeListener(`${channelId}:cancel`, onCancel); } catch {}
    try { if (req) req.destroy(); } catch {}
  };
  if (owned) owned.add(cleanup);

  const onCancel = () => { cleanup(); };

  req = http.get({
    host: "127.0.0.1",
    port: backendPort,
    path: streamPath,
    headers: { ...endpointRequestHeaders(identityHeaders), ...(tok ? { "X-Harness-Token": tok } : {}) },
  }, (res) => {
    wireStreamResponse(res, {
      onEvent: (ev) => safeSend(`${channelId}:event`, ev),
      onDone: () => { safeSend(`${channelId}:done`); cleanup(); },
      onError: (payload) => {
        logMain(`[stream] ${channelId} errored: code=${payload && payload.code} status=${payload && payload.status}`);
        safeSend(`${channelId}:error`, payload);
        cleanup();
      },
    });
  });
  req.on("error", (e) => { safeSend(`${channelId}:error`, sanitizedStreamConnError(e)); cleanup(); });
  ipcMain.once(`${channelId}:cancel`, onCancel);
});

// Streams end with the page that opened them. A reload or renderer crash used
// to leave the backend SSE open until its turn finished, still sending to the
// same webContents. did-navigate is main-frame only, so an iframe preview does
// not end live streams.
const streamOwners = new WeakMap();
function streamOwnerFor(sender) {
  if (!sender || typeof sender.on !== "function") return null;
  let owned = streamOwners.get(sender);
  if (!owned) {
    owned = new Set();
    streamOwners.set(sender, owned);
    const endAll = () => { for (const end of [...owned]) end(); };
    sender.on("did-navigate", endAll);
    sender.on("render-process-gone", endAll);
    sender.once("destroyed", endAll);
  }
  return owned;
}

// ---- native bridges (file tree + git) ----
const { registerFsBridge } = require("./fs-bridge.cjs");
const { registerGitBridge } = require("./git-bridge.cjs");
const { registerUpdateBridge } = require("./update-bridge.cjs");
const { registerPackagedUpdater } = require("./packaged-updater.cjs");
registerFsBridge(ipcMain, { isAllowedSender });
registerGitBridge(ipcMain);
const packagedUpdater = registerPackagedUpdater(ipcMain, app, {
  broadcast: (channel, payload) => {
    try {
      for (const w of BrowserWindow.getAllWindows()) {
        if (!w.isDestroyed()) w.webContents.send(channel, payload);
      }
    } catch { /* window gone */ }
  },
  log: (line) => {
    try {
      fs.appendFileSync(
        path.join(os.homedir(), ".pmharness", "update.log"),
        `${new Date().toISOString()} [packaged] ${line}\n`,
      );
    } catch { /* ignore */ }
  },
});
// Source checkout: git pull + rebuild. Packaged shell: electron-updater against
// GitHub Releases (latest*.yml). Both share updates:* IPC so the banner/pill
// stay single-sourced. Packaged installs never claim completion via relaunch of
// a stale app.asar when the shell still needs the installer.
// Result of the startup Puppetmaster parity check (see ensurePackagedCheckout).
// A "stale" result rides along on updates:check so the banner can tell the user
// their runtime is behind instead of the app pretending everything is current.
let packagedRuntimeParity = null;

registerUpdateBridge(ipcMain, app, shell, {
  getRepoRoot: resolveRepoRoot,
  allowSourceUpdates: !isPackaged || usesDevelopmentCheckout() || selfDevEnabled(),
  getRuntimeParity: () => packagedRuntimeParity,
  // A Finder/Dock launch gets a stripped launchd PATH, so npm/uv are not found
  // and the rebuild spawns with ENOENT ("spawn npm ENOENT") -- the source pulls
  // but the app never rebuilds. Hand the updater the user's real login-shell env
  // (same recovery the backend uses) so its child tools resolve like a terminal.
  getEnv: () => (isDev ? process.env : buildUpdaterEnv({ processEnv: process.env, shellEnv: loginShellEnv() })),
  packagedUpdater,
  relaunch: () => { relaunchMarionette(); },
});

// Packaged thin shell: bootstrap a source checkout on first launch, streaming
// progress to a small window. Dev/source-tree runs skip this entirely.
let bootstrapWin = null;

function createBootstrapWindow() {
  bootstrapWin = new BrowserWindow({
    width: 520,
    height: 280,
    resizable: false,
    minimizable: false,
    maximizable: false,
    show: false,
    title: "Marionette Setup",
    backgroundColor: "#0f1113",
    webPreferences: { sandbox: true, contextIsolation: true, nodeIntegration: false },
  });
  const html = `<!DOCTYPE html><html><head><meta charset="utf-8"><style>
    body{font-family:system-ui,sans-serif;background:#0f1113;color:#e8eaed;margin:0;padding:24px}
    h1{font-size:16px;margin:0 0 8px}#msg{font-size:13px;color:#9aa0a6;margin-bottom:16px;min-height:40px}
    #bar{height:6px;background:#2a2f36;border-radius:3px;overflow:hidden}
    #fill{height:100%;width:0;background:#5b8def;transition:width .2s}
  </style></head><body>
    <h1>Setting up Marionette</h1>
    <div id="msg">Preparing...</div><div id="bar"><div id="fill"></div></div>
  </body></html>`;
  bootstrapWin.loadURL(`data:text/html;charset=utf-8,${encodeURIComponent(html)}`);
  return bootstrapWin;
}

// Wait until the setup UI can paint before any first-run work. Previously
// ensurePackagedCheckout called spawnSync immediately after createBootstrapWindow,
// so the window never appeared and macOS reported a hang.
function waitForBootstrapWindow(win) {
  return new Promise((resolve) => {
    let settled = false;
    const done = () => {
      if (settled) return;
      settled = true;
      try { if (win && !win.isDestroyed()) win.show(); } catch { /* ignore */ }
      resolve();
    };
    try {
      win.once("ready-to-show", done);
      win.webContents.once("did-finish-load", done);
    } catch {
      done();
      return;
    }
    setTimeout(done, 1500);
  });
}

function sendBootstrapProgress(win, msg, pct) {
  try {
    if (win && win.webContents && !win.webContents.isDestroyed()) {
      const js = `document.getElementById('msg').textContent=${JSON.stringify(msg || "")};` +
        `document.getElementById('fill').style.width=${JSON.stringify(String(pct || 0))}+'%';`;
      win.webContents.executeJavaScript(js).catch(() => {});
    }
  } catch { /* window gone */ }
}

// A complete checkout can still hold a Puppetmaster older than the pin its
// source tree now asks for -- a signed shell update moves the pin without
// touching the venv, and a git update whose deps step failed leaves the same
// skew. Reconcile before the backend spawns, and remember a stale outcome so
// the update UI can say so rather than silently running the old runtime.
async function ensurePuppetmasterParity(repoRoot) {
  const result = await ensurePuppetmasterRuntime({
    repoRoot,
    env: buildUpdaterEnv({ processEnv: process.env, shellEnv: loginShellEnv() }),
    onProgress: (msg) => sendBootstrapProgress(bootstrapWin, msg, 95),
  });
  packagedRuntimeParity = result;
  logMain(`[runtime] ${describeRuntimeParity(result)}`);
  return result;
}

async function ensurePackagedCheckout() {
  if (!isPackaged) return resolveRepoRoot();
  const repoRoot = resolveRepoRoot();
  // HARNESS_REPO remains the user's open project, independent of this runtime root.
  if (isInstallComplete(repoRoot)) {
    await ensurePuppetmasterParity(repoRoot);
    return repoRoot;
  }
  const win = createBootstrapWindow();
  await waitForBootstrapWindow(win);
  // One more tick so AppKit can composite the window before git/npm start.
  await new Promise((r) => setImmediate(r));
  const send = (msg, pct) => sendBootstrapProgress(win, msg, pct);
  await runBootstrap(repoRoot, send);
  await ensurePuppetmasterParity(repoRoot);
  send("Starting Marionette...", 100);
  return repoRoot;
}

// Call it after createWindow(). With no other window, Windows and Linux end the
// app when the setup window closes.
function closeBootstrapWindow() {
  try { if (bootstrapWin) bootstrapWin.close(); } catch { /* the user closed it */ }
  bootstrapWin = null;
}

// --- window bounds persistence -------------------------------------------
// Restore the main window's last size/position/maximized state across runs
// (like every other desktop app). State lives beside other pmharness state.
const MIN_WINDOW_WIDTH = 900;
const MIN_WINDOW_HEIGHT = 600;
function windowStatePath() {
  return path.join(os.homedir(), ".pmharness", "window-state.json");
}

function loadWindowState() {
  try {
    const j = JSON.parse(fs.readFileSync(windowStatePath(), "utf8"));
    if (!j || typeof j !== "object") return null;
    const { x, y, width, height, maximized } = j;
    if (!Number.isFinite(width) || !Number.isFinite(height)) return null;
    const state = {
      width: Math.max(MIN_WINDOW_WIDTH, Math.round(width)),
      height: Math.max(MIN_WINDOW_HEIGHT, Math.round(height)),
      maximized: !!maximized,
    };
    // Only restore a position that is still (mostly) on a connected display —
    // a saved spot on an unplugged monitor must not strand the window offscreen.
    if (Number.isFinite(x) && Number.isFinite(y)) {
      const { screen } = require("electron");
      const visible = screen.getAllDisplays().some((d) => {
        const a = d.workArea;
        return (
          x + state.width > a.x + 40 &&
          x < a.x + a.width - 40 &&
          y >= a.y - 8 &&
          y < a.y + a.height - 40
        );
      });
      if (visible) {
        state.x = Math.round(x);
        state.y = Math.round(y);
      }
    }
    return state;
  } catch {
    return null;
  }
}

function saveWindowState(w) {
  try {
    if (!w || w.isDestroyed()) return;
    const maximized = w.isMaximized();
    // getNormalBounds keeps the restored (unmaximized) rect so unmaximizing
    // after relaunch lands where the user expects.
    const b = typeof w.getNormalBounds === "function" ? w.getNormalBounds() : w.getBounds();
    const payload = { x: b.x, y: b.y, width: b.width, height: b.height, maximized };
    fs.mkdirSync(path.dirname(windowStatePath()), { recursive: true });
    fs.writeFileSync(windowStatePath(), JSON.stringify(payload));
  } catch {}
}

function trackWindowState(w) {
  let t = null;
  const debounced = () => {
    if (t) clearTimeout(t);
    t = setTimeout(() => saveWindowState(w), 400);
  };
  w.on("resize", debounced);
  w.on("move", debounced);
  w.on("maximize", debounced);
  w.on("unmaximize", debounced);
  w.on("close", () => saveWindowState(w));
}

/**
 * Set up request interception to inject X-Harness-Token header into loopback
 * requests. This allows <img>, <a>, and other subresources to authenticate
 * with the backend without using query-string tokens.
 *
 * Only injects headers for loopback URLs (127.0.0.1 or localhost or [::1]).
 * External URLs never receive the token.
 */
function setupRequestInterception() {
  const { session } = require("electron");
  const defaultSession = session.defaultSession;
  
  if (!defaultSession) return;
  
  // Inject X-Harness-Token header for authenticated subresource requests to
  // the active backend origin only.
  //
  // Important: the `urls` filter is broad (loopback ports) but the injection
  // predicate is strict: exact backend host+port, and pathname `/api/` only.
  defaultSession.webRequest.onBeforeSendHeaders(
    { urls: ["http://127.0.0.1:*/*", "http://localhost:*/*", "http://[::1]:*/*"] },
    (details, callback) => {
      try {
        const headers = details.requestHeaders || {};
        const shouldInject = isExactOriginAuthenticatedApiRequest(details.url, {
          activePort: backendPort,
          allowedLoopbackHostnames,
        });
        if (shouldInject) headers["X-Harness-Token"] = harnessToken;
        callback({ requestHeaders: headers });
      } catch {
        callback({ requestHeaders: details.requestHeaders || {} });
      }
    }
  );
}


const MAX_SPELLCHECK_WORD = 128;
const _editableContextByContents = new WeakMap();

function spellcheckWord(value) {
  if (typeof value !== "string") return "";
  const word = value.trim();
  if (!word || word.length > MAX_SPELLCHECK_WORD) return "";
  return word;
}

function popupMenuForContents(contents, template) {
  const owner = (win && !win.isDestroyed()) ? win : BrowserWindow.fromWebContents(contents);
  Menu.buildFromTemplate(template).popup({ window: owner || undefined });
}

function linkContextMenuTemplate(url) {
  return [
    {
      label: "Open in system browser",
      click: () => {
        if (!isAllowedExternalUrl(url)) return;
        Promise.resolve(shell.openExternal(url)).catch(() => {});
      },
    },
    {
      label: "Open in-app browser",
      click: () => {
        if (win && !win.isDestroyed() && win.webContents && !win.webContents.isDestroyed()) {
          win.webContents.send("browser:openInApp", url);
        }
      },
    },
    {
      label: "Copy link",
      click: () => {
        try { clipboard.writeText(url); } catch {}
      },
    },
  ];
}

function editableContextMenuTemplate(params, contents) {
  const items = [];
  const word = spellcheckWord(params && params.misspelledWord);
  const suggestions = Array.isArray(params && params.dictionarySuggestions)
    ? params.dictionarySuggestions
    : [];
  if (word) {
    for (const suggestion of suggestions.slice(0, 5)) {
      if (typeof suggestion !== "string" || !suggestion) continue;
      items.push({
        label: suggestion,
        click: () => {
          try { contents.replaceMisspelling(suggestion); } catch {}
        },
      });
    }
    items.push({
      label: "Add to dictionary",
      click: () => {
        try { contents.session.addWordToSpellCheckerDictionary(word); } catch {}
      },
    });
    items.push({ type: "separator" });
  }
  items.push(
    { role: "cut" },
    { role: "copy" },
    { role: "paste" },
    { type: "separator" },
    { role: "selectAll" },
  );
  return items;
}

function isMainWindowContents(contents) {
  return Boolean(win && !win.isDestroyed() && contents === win.webContents);
}

function wireContextMenu(contents) {
  if (!contents || contents.isDestroyed()) return;
  contents.on("context-menu", (_e, params) => {
    if (params && params.isEditable) {
      if (isMainWindowContents(contents)) {
        _editableContextByContents.set(contents, params);
        contents.send("context-menu:open", {
          x: params.x,
          y: params.y,
          misspelledWord: params.misspelledWord || "",
          suggestions: Array.isArray(params.dictionarySuggestions)
            ? params.dictionarySuggestions
            : [],
        });
        return;
      }
      try {
        popupMenuForContents(contents, editableContextMenuTemplate(params, contents));
      } catch (err) {
        logMain(`context-menu failed: ${err && err.message ? err.message : err}`);
      }
      return;
    }
    const url = params && params.linkURL;
    if (!url || !isAllowedExternalUrl(url)) return;
    try {
      popupMenuForContents(contents, linkContextMenuTemplate(url));
    } catch (err) {
      logMain(`context-menu failed: ${err && err.message ? err.message : err}`);
    }
  });
}

function wireCloseTabShortcut(contents) {
  if (!contents || contents.isDestroyed()) return;
  contents.on("before-input-event", (event, input) => {
    try {
      if (!input || input.type !== "keyDown") return;
      const mod = process.platform === "darwin" ? input.meta : input.control;
      if (!mod || input.shift || input.alt) return;
      if (String(input.key).toLowerCase() !== "w") return;
      event.preventDefault();
      if (win && !win.isDestroyed() && win.webContents && !win.webContents.isDestroyed()) {
        win.webContents.send("app:closeTab");
      }
    } catch {}
  });
}

function createWindow() {
  const saved = loadWindowState();
  win = new BrowserWindow({
    width: saved ? saved.width : 1440,
    height: saved ? saved.height : 900,
    minWidth: MIN_WINDOW_WIDTH,
    minHeight: MIN_WINDOW_HEIGHT,
    ...(saved && Number.isFinite(saved.x) ? { x: saved.x, y: saved.y } : {}),
    ...translucency.surfaceOptions(),
    titleBarStyle: "hiddenInset",
    // Windows/Linux render an in-window "File Edit View..." menu bar that
    // stacks a second ugly strip under the title bar (macOS puts the menu in
    // the system bar, so it never shows there). Hide it; Alt still reveals it.
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      sandbox: true,
      contextIsolation: true,
      webviewTag: true,   // enables the real in-app browser
      // rAF-gated streaming must keep painting while blurred (see the
      // process-level switches at the top of this file).
      backgroundThrottling: false,
    },
  });
  // Lock down dynamically created <webview> tags: a compromised renderer
  // could otherwise attach one with nodeIntegration:true / no isolation.
  // Force OUR browser-preload (strips any attacker-supplied preload path)
  // so Google/OAuth bot signals are cleared before page scripts run.
  win.webContents.on("will-attach-webview", (_e, webPreferences) => {
    const preloadPath = browserPreloadPath();
    webPreferences.preload = preloadPath;
    webPreferences.nodeIntegration = false;
    webPreferences.contextIsolation = true;
    // Keep guest out of the default session; React may omit partition briefly.
    if (!webPreferences.partition) webPreferences.partition = "persist:browser";
    logMain(
      `[browser] will-attach-webview preload=${preloadPath} ` +
      `partition=${webPreferences.partition || "(none)"}`
    );
  });
  // Expose the backend port for absolute URL builders. Auth token stays in
  // main (harnessIPC + webRequest header injection) — never a renderer global.
  win.webContents.on("did-finish-load", () => {
    win.webContents.executeJavaScript(
      `window.__HARNESS_PORT__=${backendPort};window.__HARNESS_INSPECT__=${isInspectMode() ? "true" : "false"};`
    ).catch(() => {});
  });
  if (saved && saved.maximized) {
    try { win.maximize(); } catch {}
  }
  trackWindowState(win);
  loadRenderer();
  wireContextMenu(win.webContents);
  wireCloseTabShortcut(win.webContents);

  // Drop the reference when the window is closed so a reopen builds a clean one
  // (and a failed renderer load doesn't leave a half-dead window bound to `win`).
  win.webContents.on("did-start-loading", () => computerController.setSession(""));
  win.webContents.on("render-process-gone", () => computerController.setSession(""));
  win.on("closed", () => { computerController.setSession(""); win = null; });
  // If the renderer fails to load (white screen / error), reload it so a
  // transient failure on reopen self-heals. A matching classic-dev origin
  // failure latches onto dist instead of retrying the dead Vite URL forever.
  win.webContents.on("did-fail-load", (_e, errorCode, errorDesc, validatedURL, isMainFrame) => {
    if (isMainFrame && errorCode !== -3) {  // -3 = aborted (navigation), ignore
      _dbg2(`renderer did-fail-load ${errorCode} ${errorDesc} ${validatedURL}`);
    }
    const details = {
      isMainFrame,
      errorCode,
      validatedURL,
      configuredDevServerUrl: process.env.PMHARNESS_DEV_SERVER,
    };
    if (configuredDevServerLatch.noteFailure(details)) {
      _dbg2(`renderer abandoning dead dev server; falling back to dist`);
      try { if (win) loadRenderer(); } catch {}
      return;
    }
    if (shouldRetryFailedRendererLoad({
      ...details,
      abandoned: configuredDevServerLatch.isAbandoned(),
    })) {
      setTimeout(() => {
        try { if (win) loadRenderer(); } catch {}
      }, 500);
    }
  });
}

// Build a desktop Chrome UA that MATCHES this Electron's Chromium build.
// Hardcoding a newer Chrome version (e.g. 132) while Electron 33 ships ~130
// makes Sec-CH-UA Client Hints disagree with the UA string -- Google's
// "This browser or app may not be secure" reject is much more common on
// Windows when those disagree. process.versions.chrome is the ground truth.
function browserUserAgent() {
  const chrome = (process.versions && process.versions.chrome) || "130.0.0.0";
  let platformBit;
  if (process.platform === "darwin") {
    platformBit = "Macintosh; Intel Mac OS X 10_15_7";
  } else if (process.platform === "linux") {
    platformBit = "X11; Linux x86_64";
  } else {
    platformBit = "Windows NT 10.0; Win64; x64";
  }
  return (
    `Mozilla/5.0 (${platformBit}) AppleWebKit/537.36 ` +
    `(KHTML, like Gecko) Chrome/${chrome} Safari/537.36`
  );
}

function browserPreloadPath() {
  return path.join(__dirname, "browser-preload.cjs");
}

// Client Hints (Sec-CH-UA*) that agree with browserUserAgent(). Electron 33's
// setUserAgent(string) updates the UA string but can leave metadata/brands
// out of sync -- Windows Google OAuth is especially picky. We force the
// low-entropy hints on every outbound request from persist:browser.
function browserClientHintHeaders() {
  const chrome = (process.versions && process.versions.chrome) || "130.0.0.0";
  const major = String(chrome).split(".")[0] || "130";
  let platform = "Windows";
  if (process.platform === "darwin") platform = "macOS";
  else if (process.platform === "linux") platform = "Linux";
  // Match Chrome's current low-entropy brand list shape (Grease brand + Chromium + Google Chrome).
  const secChUa =
    `"Not_A Brand";v="8", "Chromium";v="${major}", "Google Chrome";v="${major}"`;
  return {
    // LOW-ENTROPY hints + UA: real Chrome sends these on EVERY request, so we
    // may force them unconditionally.
    low: {
      "User-Agent": browserUserAgent(),
      "Sec-CH-UA": secChUa,
      "Sec-CH-UA-Mobile": "?0",
      "Sec-CH-UA-Platform": `"${platform}"`,
    },
    // HIGH-ENTROPY hints: real Chrome only sends these AFTER the server opts
    // in via Accept-CH. Injecting them unsolicited on the first request is
    // itself a bot signal (Windows Google OAuth rejects on it), so these are
    // only used to OVERWRITE a header Chromium already decided to send.
    // Grease version pairs with the low-entropy grease ("8" <-> "8.0.0.0");
    // a mismatched grease pair is another detectable inconsistency.
    high: {
      "Sec-CH-UA-Full-Version": `"${chrome}"`,
      "Sec-CH-UA-Full-Version-List":
        `"Not_A Brand";v="8.0.0.0", "Chromium";v="${chrome}", "Google Chrome";v="${chrome}"`,
      "Sec-CH-UA-Arch": `"x86"`,
      "Sec-CH-UA-Bitness": `"64"`,
      "Sec-CH-UA-Model": `""`,
      "Sec-CH-UA-Platform-Version":
        platform === "Windows" ? `"15.0.0"` : platform === "macOS" ? `"13.0.0"` : `"6.5.0"`,
      "Sec-CH-UA-WoW64": "?0",
    },
  };
}

function applyChromeFingerprint(contents) {
  if (!contents || contents.isDestroyed?.()) return;
  const ua = browserUserAgent();
  try { contents.setUserAgent(ua); } catch {}
}

// Late-path twin of browser-preload.cjs for guest contents that somehow miss
// the trusted preload (or for SPA navigations that re-probe navigator).
function hideAutomation(contents) {
  if (!contents || contents.isDestroyed?.()) return;
  try {
    contents.executeJavaScript(`(() => {
      try {
        if (window.__pmAutomationHidden) return;
        window.__pmAutomationHidden = true;
        Object.defineProperty(navigator, 'webdriver', {
          get: () => undefined,
          configurable: true,
        });
        try {
          if (!window.chrome) {
            window.chrome = { runtime: {}, loadTimes: function(){return{};}, csi: function(){return{};}, app: {} };
          } else {
            if (!window.chrome.runtime) window.chrome.runtime = {};
            if (typeof window.chrome.loadTimes !== 'function') window.chrome.loadTimes = function(){return{};};
            if (typeof window.chrome.csi !== 'function') window.chrome.csi = function(){return{};};
            if (!window.chrome.app) window.chrome.app = {};
          }
        } catch (_) {}
        const opl = navigator.plugins;
        Object.defineProperty(navigator, 'plugins', {
          get: () => opl && opl.length > 0 ? opl : [
            { name: 'Chrome PDF Plugin', filename: 'internal-pdf-viewer', description: 'Portable Document Format' },
            { name: 'Chrome PDF Viewer', filename: 'mhjfbmdgcfjbbpaeojofohoefgiehjai', description: '' },
            { name: 'Native Client', filename: 'internal-nacl-plugin', description: '' }
          ],
          configurable: true,
        });
        if (!navigator.languages || navigator.languages.length === 0) {
          Object.defineProperty(navigator, 'languages', {
            get: () => Object.freeze(['en-US', 'en']),
            configurable: true,
          });
        }
        const omt = navigator.mimeTypes;
        Object.defineProperty(navigator, 'mimeTypes', {
          get: () => omt && omt.length > 0 ? omt : [
            { type: 'application/pdf', suffixes: 'pdf', description: 'Portable Document Format' },
            { type: 'application/x-google-chrome-pdf', suffixes: 'pdf', description: 'Portable Document Format' }
          ],
          configurable: true,
        });
      } catch (_) {}
    })();`).catch(() => {});
  } catch (_) {}
}

function wireBrowserContentsAutomation(contents) {
  if (!contents || contents.__pmBrowserStealthWired) return;
  contents.__pmBrowserStealthWired = true;
  applyChromeFingerprint(contents);
  // dom-ready is earlier than did-finish-load -- Google's reject page often
  // decides before full load completes. Preload still fires first.
  contents.on("dom-ready", () => hideAutomation(contents));
  contents.on("did-finish-load", () => hideAutomation(contents));
}

// Configure the in-app browser's PERSISTENT session partition. The <webview>
// uses partition="persist:browser"; here we give that session a realistic
// desktop user-agent (some sites -- X/Twitter included -- refuse to keep a
// session alive for the default Electron UA and bounce you back to login) and
// route webview popups (OAuth/login windows) to a real child window in the SAME
// partition so the auth cookie is written to the session the webview reads from.
function configureBrowserSession() {
  const chromeUA = browserUserAgent();
  const chromeVer = (process.versions && process.versions.chrome) || "(unknown)";
  logMain(
    `[browser] fingerprint electron=${process.versions.electron || "(unknown)"} ` +
    `chrome=${chromeVer} platform=${process.platform} ` +
    `AutomationControlled=disabled ua=${chromeUA}`
  );
  try {
    const ses = session.fromPartition("persist:browser");
    // acceptLanguages keeps Accept-Language / language Client Hints consistent
    // with a normal Chrome en-US install (Windows Google is picky here too).
    try { ses.setUserAgent(chromeUA, "en-US,en"); } catch {
      try { ses.setUserAgent(chromeUA); } catch {}
    }

    // Force Sec-CH-UA* to agree with the UA string on every request from this
    // partition (webview + OAuth popups share it). Electron does not expose a
    // first-class userAgentMetadata setter in 33.x, so headers are the reliable fix.
    const hints = browserClientHintHeaders();
    try {
      ses.webRequest.onBeforeSendHeaders((details, callback) => {
        const headers = { ...(details.requestHeaders || {}) };
        const findKey = (k) =>
          Object.keys(headers).find((hk) => hk.toLowerCase() === k.toLowerCase());
        // Low-entropy hints + UA: force on every request (real Chrome always sends them).
        for (const [k, v] of Object.entries(hints.low)) {
          headers[findKey(k) || k] = v;
        }
        // High-entropy hints: only align a header Chromium ALREADY chose to send
        // (i.e. after the server's Accept-CH opt-in). Adding them unsolicited is
        // a bot signal Google's Windows OAuth checks catch.
        for (const [k, v] of Object.entries(hints.high)) {
          const existing = findKey(k);
          if (existing) headers[existing] = v;
        }
        callback({ cancel: false, requestHeaders: headers });
      });
      logMain(
        `[browser] client-hints aligned Sec-CH-UA=${hints.low["Sec-CH-UA"]} ` +
        `platform=${hints.low["Sec-CH-UA-Platform"]}`
      );
    } catch (hintErr) {
      logMain(
        `[browser] client-hints wire failed: ` +
        `${hintErr && hintErr.message ? hintErr.message : hintErr}`
      );
    }
    logMain(`[browser] session UA set: ${chromeUA}`);
  } catch (e) {
    logMain(`[browser] session config failed: ${e && e.message ? e.message : e}`);
  }
}

function _dbg2(msg) {
  logMain(msg);
}

// Live pop-out windows. Holding strong references here is what makes a pop-out
// PERSIST when the user switches the panel away from the Browser tab: the pane
// (and its <webview>) unmounts, but these are independent top-level windows the
// main process owns, so nothing tears them down. They only close when the user
// closes them, or when the whole app quits.
const popoutWindows = new Set();

// A small always-on-top PIN toggle injected into every pop-out, so the toggle is
// DISCOVERABLE (no menu hunting) and reflects the current pinned state. It calls
// back into main via a tiny synchronous console.* channel we listen for below.
function injectPopoutPinButton(contents, pinned) {
  const js = `(() => {
    try {
      if (window.__mePinInit) { window.__mePinSet && window.__mePinSet(${pinned ? "true" : "false"}); return; }
      window.__mePinInit = true;
      const btn = document.createElement('button');
      btn.id = '__me_pin_btn';
      btn.title = 'Keep this window on top (Cmd/Ctrl+Shift+T)';
      Object.assign(btn.style, {
        position: 'fixed', top: '8px', right: '8px', zIndex: '2147483647',
        width: '34px', height: '24px', borderRadius: '8px', border: 'none',
        cursor: 'pointer', fontSize: '10px', fontWeight: '700', lineHeight: '24px', padding: '0',
        boxShadow: '0 2px 8px rgba(0,0,0,0.4)', userSelect: 'none',
      });
      window.__mePinSet = (on) => {
        btn.textContent = on ? 'PIN' : 'pin';
        btn.style.background = on ? '#2563eb' : 'rgba(30,30,30,0.85)';
        btn.style.color = '#fff';
        btn.style.opacity = on ? '1' : '0.75';
      };
      window.__mePinSet(${pinned ? "true" : "false"});
      btn.addEventListener('click', (e) => {
        e.preventDefault(); e.stopPropagation();
        console.log('__ME_TOGGLE_PIN__');
      });
      const mount = () => { if (document.body) document.body.appendChild(btn); };
      if (document.body) mount(); else document.addEventListener('DOMContentLoaded', mount);
    } catch (_) {}
  })();`;
  try { contents.executeJavaScript(js, true).catch(() => {}); } catch {}
}

// Wire always-on-top toggling (keyboard + injected pin) and persistence onto a
// pop-out window's webContents. Shared by webview-spawned popups and the
// explicit "Open externally" IPC path so both behave identically.
function wirePopoutWindow(win) {
  if (!win || win.isDestroyed()) return;
  popoutWindows.add(win);
  win.on("closed", () => popoutWindows.delete(win));

  const contents = win.webContents;
  const reflectPin = () => injectPopoutPinButton(contents, win.isAlwaysOnTop());
  const togglePin = () => {
    try {
      const next = !win.isAlwaysOnTop();
      win.setAlwaysOnTop(next, "floating");
      reflectPin();
    } catch {}
  };

  // Keyboard toggle: Cmd/Ctrl+Shift+T.
  contents.on("before-input-event", (evt, input) => {
    try {
      const mod = process.platform === "darwin" ? input.meta : input.control;
      if (mod && input.shift && String(input.key).toLowerCase() === "t") {
        togglePin();
        evt.preventDefault();
      }
    } catch {}
  });
  // Injected pin button posts this sentinel through console-message.
  contents.on("console-message", (_evt, _level, message) => {
    if (message === "__ME_TOGGLE_PIN__") togglePin();
  });
  // (Re)inject the pin after every load so SPA navigations keep the toggle.
  contents.on("did-finish-load", reflectPin);
  reflectPin();
}

// When the in-app browser opens a popup (window.open from an OAuth/login page,
// OR a Cmd/Ctrl+click on a link inside the webview), give it a real independent
// BrowserWindow bound to the SAME persistent partition so the login completes
// and its cookie lands in the shared session -- and so the window PERSISTS when
// the Browser panel is swapped away.
// Capture-phase click catcher injected into every in-panel webview: a plain
// <a href> Cmd/Ctrl+click does NOT reliably reach setWindowOpenHandler in an
// Electron webview, so we intercept modified clicks on links ourselves and post
// the resolved URL back through the console-message sentinel channel. This makes
// "Cmd/Ctrl+click a link -> pop it out (always-on-top, persistent)" work on any
// site, matching the pop-out BUTTON behavior.
const POPOUT_CLICK_SENTINEL = "__ME_POPOUT__:";
function injectPopoutClickCatcher(contents) {
  const js = `(() => {
    try {
      if (window.__mePopoutClickInit) return;
      window.__mePopoutClickInit = true;
      document.addEventListener('click', (e) => {
        try {
          const mod = e.metaKey || e.ctrlKey;
          if (!mod || e.button !== 0) return;
          let a = e.target;
          while (a && a.tagName !== 'A') a = a.parentElement;
          if (!a || !a.href) return;
          e.preventDefault(); e.stopPropagation();
          console.log(${JSON.stringify(POPOUT_CLICK_SENTINEL)} + a.href);
        } catch (_) {}
      }, true);
    } catch (_) {}
  })();`;
  try { contents.executeJavaScript(js, true).catch(() => {}); } catch {}
}

app.on("web-contents-created", (_e, contents) => {
  const type = contents.getType();
  if (type === "window") {
    contents.setWindowOpenHandler(() => ({
      action: "allow",
      overrideBrowserWindowOptions: {
        webPreferences: hardenWebPreferences({
          contextIsolation: true,
          nodeIntegration: false,
        }),
      },
    }));
  }
  // Webview guests + OAuth popup BrowserWindows (type "window") that land on
  // persist:browser all need the same Chrome UA + hideAutomation belt.
  if (type === "webview") {
    applyChromeFingerprint(contents);
    wireWikiConnectNavigation(contents);
    wireContextMenu(contents);
    wireCloseTabShortcut(contents);
    logMain(`[browser] webview contents created; UA applied`);
    contents.setWindowOpenHandler(() => {
      return {
        action: "allow",
        overrideBrowserWindowOptions: {
          webPreferences: {
            partition: "persist:browser",
            sandbox: true,
            contextIsolation: true,
            nodeIntegration: false,
            // Same trusted preload as will-attach-webview / openPopoutWindow.
            preload: browserPreloadPath(),
          },
          width: 600,
          height: 750,
          // Default pinned: pop a video/meeting out, then go back to the
          // editor/terminal pane without it vanishing behind the app.
          alwaysOnTop: true,
        },
      };
    });
    // Attach persistence + pin toggle to the freshly created pop-out window.
    contents.on("did-create-window", (childWindow) => {
      try { childWindow.setAlwaysOnTop(true, "floating"); } catch {}
      try {
        applyChromeFingerprint(childWindow.webContents);
        wireBrowserContentsAutomation(childWindow.webContents);
        logMain(`[browser] OAuth/popup did-create-window; UA+preload parity applied`);
      } catch (err) {
        logMain(`did-create-window stealth failed: ${err && err.message ? err.message : err}`);
      }
      wirePopoutWindow(childWindow);
    });
    // Hide residual automation signals. Primary fix is the process-level
    // AutomationControlled blink disable + matching Chrome UA + Client Hints;
    // this is the late-path belt (preload is the early path).
    wireBrowserContentsAutomation(contents);
    contents.on("did-finish-load", () => { injectPopoutClickCatcher(contents); });
    contents.on("console-message", (_evt, _level, message) => {
      if (typeof message === "string" && message.startsWith(POPOUT_CLICK_SENTINEL)) {
        const url = message.slice(POPOUT_CLICK_SENTINEL.length);
        try { openPopoutWindow(url); } catch (err) { logMain(`popout click failed: ${err && err.message ? err.message : err}`); }
      }
    });
  } else if (type === "window") {
    // Catch BrowserWindows created via setWindowOpenHandler / window.open that
    // share the browser partition (OAuth) even when did-create-window on the
    // webview was skipped for some navigations.
    try {
      const ses = contents.session;
      if (ses && typeof ses.getUserAgent === "function") {
        // Heuristic: only fingerprint guests already on (or bound to) the
        // browser partition. openPopoutWindow wires itself explicitly too.
        const partitionUA = (() => {
          try { return session.fromPartition("persist:browser").getUserAgent(); } catch { return ""; }
        })();
        const thisUA = (() => { try { return ses.getUserAgent(); } catch { return ""; } })();
        if (partitionUA && thisUA === partitionUA) {
          applyChromeFingerprint(contents);
          wireBrowserContentsAutomation(contents);
        }
      }
    } catch (_) {}
  }
});

// Explicit pop-out from the renderer ("Open externally" button / Cmd+click):
// create a standalone, always-on-top, persistent browser window.
// Shared standalone-popout factory: an always-on-top, persistent, main-process
// BrowserWindow on the shared browser partition. Used by BOTH the explicit
// "Pop out" button/IPC and the injected Cmd/Ctrl+click catcher so every pop-out
// behaves identically (floats on top, survives switching off the Browser tab).
function openPopoutWindow(url) {
  const raw = typeof url === "string" && url.trim() ? url.trim() : "about:blank";
  // Parity with browser:openExternal — never load file:// / custom schemes
  // into a persistent BrowserWindow from IPC or the click catcher.
  if (!isAllowedBrowserUrl(raw, { allowBlank: true })) {
    const err = new Error("only http(s) or about:blank URLs allowed");
    logMain(`openPopoutWindow blocked: ${raw.slice(0, 120)}`);
    throw err;
  }
  const target = raw;
  const win = new BrowserWindow({
    width: 900,
    height: 700,
    alwaysOnTop: true,
    title: "Browser",
    backgroundColor: "#0f1113",
    webPreferences: {
      partition: "persist:browser",
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
      preload: browserPreloadPath(),
    },
  });
  try { win.setAlwaysOnTop(true, "floating"); } catch {}
  applyChromeFingerprint(win.webContents);
  wireBrowserContentsAutomation(win.webContents);
  wireWikiConnectNavigation(win.webContents);
  wirePopoutWindow(win);
  win.loadURL(target);
  return win;
}

ipcMain.handle("browser:popout", (event, url) => {
  // Same sender+frame check as every other privileged channel: a popout window
  // is a persistent BrowserWindow, so an untrusted frame must not be able to
  // drive it. openPopoutWindow still validates the URL itself.
  if (!isAllowedSender(event)) return { ok: false, error: "untrusted sender" };
  try {
    openPopoutWindow(url);
    return { ok: true };
  } catch (e) {
    logMain(`browser:popout failed: ${e && e.message ? e.message : e}`);
    return { ok: false, error: String(e && e.message ? e.message : e) };
  }
});

ipcMain.handle("browser:setContext", (event, payload) => {
  if (!win || event.sender !== win.webContents) return { ok: false };
  try { return browserController.setContext(payload); }
  catch (error) { browserController.clear(); return { ok: false, error: error.message }; }
});
ipcMain.handle("computer:setSession", (event, sessionId) => {
  if (!win || event.sender !== win.webContents) return;
  computerController.setSession(sessionId);
});
ipcMain.handle("computer:releaseSession", (event, sessionId) => {
  if (!win || event.sender !== win.webContents) return;
  computerController.releaseSession(sessionId);
});
ipcMain.handle("computer:revoke", event => {
  if (!win || event.sender !== win.webContents) return;
  computerController.revoke();
});
// Cheap escape hatch when in-app Google/OAuth still rejects: open the URL in
// the user's real system browser (outside Electron guest fingerprinting).
ipcMain.handle("browser:openExternal", async (event, url) => {
  // shell.openExternal hands the URL to the OS, so this is the one channel that
  // can launch a handler outside the app: gate the sender, then the scheme.
  if (!isAllowedSender(event)) return { ok: false, error: "untrusted sender" };
  try {
    const target = typeof url === "string" ? url.trim() : "";
    if (!isAllowedExternalUrl(target)) {
      return { ok: false, error: "only http(s) or mailto URLs allowed" };
    }
    await shell.openExternal(target);
    logMain(`[browser] openExternal ${target}`);
    return { ok: true };
  } catch (e) {
    logMain(`browser:openExternal failed: ${e && e.message ? e.message : e}`);
    return { ok: false, error: String(e && e.message ? e.message : e) };
  }
});

ipcMain.handle("context-menu:native", (event) => {
  const contents = event.sender;
  const params = _editableContextByContents.get(contents);
  _editableContextByContents.delete(contents);
  if (!params) return;
  try {
    popupMenuForContents(contents, editableContextMenuTemplate(params, contents));
  } catch (err) {
    logMain(`context-menu failed: ${err && err.message ? err.message : err}`);
  }
});

ipcMain.handle("context-menu:edit", (event, command) => {
  if (command === "copy") event.sender.copy();
  else if (command === "cut") event.sender.cut();
  else if (command === "paste") event.sender.paste();
});

ipcMain.handle("context-menu:spellcheck", (event, action) => {
  if (!action || typeof action !== "object") return;
  const word = spellcheckWord(action.word);
  if (!word) return;
  if (action.kind === "replace") event.sender.replaceMisspelling(word);
  else if (action.kind === "add") event.sender.session.addWordToSpellCheckerDictionary(word);
});

ipcMain.handle("window:close", () => {
  if (win && !win.isDestroyed()) win.close();
  return { ok: true };
});


app.whenReady().then(async () => {
  if (!gotSingleInstanceLock) return; // a prior instance owns the backend
  registerMarionetteProtocol();
  configureBrowserSession();
  setupRequestInterception();
  // A GUI launch (Finder/Dock on macOS, Start menu on Windows) inherits a minimal
  // PATH that omits Homebrew, Node version managers, npm globals, and uv -- so the
  // FIRST-RUN bootstrap (git/node/uv discovery) can wrongly fail with "Node too
  // old / not found" even when the user has a modern Node in their terminal.
  // Merge the user's real login-shell PATH into this process BEFORE bootstrap so
  // tool discovery matches their terminal. bootstrap.cjs also hydrates PATH as a
  // second layer of defense on macOS/Linux.
  if (isPackaged) {
    try {
      const shellPath = loginShellEnv().PATH;
      if (shellPath) {
        const have = new Set(String(process.env.PATH || "").split(path.delimiter));
        const extra = String(shellPath).split(path.delimiter).filter((p) => p && !have.has(p));
        if (extra.length) process.env.PATH = extra.join(path.delimiter) + path.delimiter + (process.env.PATH || "");
      }
    } catch { /* fall back to bootstrap's hydratePath() / reinjectPortableTools() */ }
  }
  if (isPackaged && !process.env.MARIONETTE_BACKEND_RECEIPT) {
    try { await ensurePackagedCheckout(); } catch (e) {
      console.error("bootstrap failed:", e);
      dialog.showErrorBox("Marionette setup failed", String(e && e.message ? e.message : e));
      app.quit();
      return;
    }
  }
  try { await startBackend(); } catch (e) {
    console.error("backend start failed:", e);
    if (process.env.MARIONETTE_BACKEND_RECEIPT || e.code === "BACKEND_NOT_OWNED") {
      dialog.showErrorBox("Backend attachment failed", String(e.message || e));
      app.quit();
      return;
    }
  }
  createWindow();
  closeBootstrapWindow();
  flushWikiConnectQueue();
  const coldLink = (process.argv || []).find(
    (a) => typeof a === "string" && a.startsWith("marionette://"),
  );
  if (coldLink) {
    try { await applyWikiConnectDeepLink(coldLink); } catch (e) {
      logMain(`wiki-connect cold-start failed: ${e && e.message ? e.message : e}`);
    }
  }
  // Re-open: ensure a healthy backend, THEN (re)create the window. startBackend()
  // is idempotent -- it reuses a live backend via the marker, or respawns one if
  // it died -- so a reopened window always connects to a working backend.
  app.on("activate", async () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      try { await startBackend(); } catch (e) {
        console.error("backend re-ensure failed:", e);
        if (process.env.MARIONETTE_BACKEND_RECEIPT || e.code === "BACKEND_NOT_OWNED") {
          dialog.showErrorBox("Backend attachment failed", String(e.message || e));
          return;
        }
      }
      createWindow();
    } else {
      // A window exists but may be hidden/behind -- surface it.
      const w = BrowserWindow.getAllWindows()[0];
      try { if (w.isMinimized()) w.restore(); w.show(); w.focus(); } catch {}
    }
  });
});

// macOS: protocol opens arrive as open-url when the app is running / launched
// from a marionette:// click.
app.on("open-url", (event, url) => {
  event.preventDefault();
  applyWikiConnectDeepLink(url).catch((err) => {
    logMain(`wiki-connect open-url failed: ${err && err.message ? err.message : err}`);
  });
});

async function killBackendTree(b) {
  // Kill the backend AND its children (workers, codegraph node, wiki backend).
  // Ownership-safe + awaited: soft signal, bounded grace, then force. Callers
  // must await this before spawning a replacement so SQLite/port locks release.
  const spawnSync = require("node:child_process").spawnSync;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  return shutdownOwnedBackendTree({
    platform: process.platform,
    child: b,
    spawnSync,
    sleep,
    graceMs: WINDOWS_SHUTDOWN_GRACE_MS,
  });
}

async function cleanupBackend() {
  // Tear the backend down on a REAL quit so the next launch always starts a fresh
  // backend running the latest code. Two things matter for the "Cmd+Q then reopen
  // picks up my changes" workflow:
  //   1. Remove the marker FIRST when WE own the backend -- startBackend adopts
  //      any healthy backend it finds on the marker port, so a lingering survivor
  //      would be reused (old code). Adopted backends keep their marker.
  //   2. Await the whole owned process-tree shutdown so a slow-to-exit backend
  //      cannot retain locks into the next session / replacement spawn.
  unlinkMarkerIfOwned(backend && backend.pid, backendOwned);
  if (backend && backendOwned) {
    const b = backend;
    backend = null;
    backendOwned = false;
    await killBackendTree(b);
  }
  // Owned Chrome is a separate process group, so the backend-tree signal
  // leaves headed popups that lock Cookies for the next boot.
  try {
    reapMarionetteBrowsers({
      spawnSync: require("node:child_process").spawnSync,
      platform: process.platform,
    });
  } catch {
    /* best-effort */
  }
}
app.on("window-all-closed", () => {
  // On macOS the app stays alive when all windows close (standard behavior), so
  // we MUST keep the backend running -- otherwise reopening a window (Cmd/Ctrl+W
  // then reopen, or Dock click) loads a renderer against a dead backend and every
  // API call errors. The backend is torn down only on a real quit (before-quit).
  if (process.platform !== "darwin") {
    Promise.resolve(cleanupBackend())
      .catch(() => {})
      .finally(() => {
        cleanupVite();
        app.quit();
      });
  }
});
let quitFinalized = false;
app.on("before-quit", (e) => {
  speechBridge.stopAll();
  quitting = true;
  browserController.clear();
  computerController.close();
  desktopBrowserBridge?.close();
  try { translucency.flush(); } catch { /* persist must not block quit */ }
  if (quitFinalized) return;
  // Hold quit open until the awaited graceful->force shutdown finishes. The
  // previous fire-and-forget setTimeout race let relaunches start while the old
  // owned tree still held SQLite/port locks.
  e.preventDefault();
  Promise.resolve(cleanupBackend())
    .catch(() => {})
    .finally(() => {
      cleanupVite();
      quitFinalized = true;
      // Re-enter after the cancelled native quit event has unwound.
      setImmediate(() => app.quit());
    });
});
