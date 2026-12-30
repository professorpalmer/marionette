// The switch from the Electron app to this app, on a CI machine (docs/switch.md).
//
//   node tools/switch/check.mjs --exe OLD_APP --feed DIR --want X.Y.Z --installed FILE --out DIR
//
// 1. Serves DIR (latest*.yml and the new package) on 127.0.0.1:8905. The app-update.yml of the old
//    app names that address already.
// 2. Starts the old app as a new user, and waits until it is set up and offers version X.Y.Z.
// 3. Calls what its update button calls, `harnessIPC.updates.apply()`.
// 4. FILE must then hold the new version (Info.plist, version.txt, or the AppImage by its size), the
//    new app must run by itself with a backend, and each chat of the old app must still be there.
import { spawn, execFileSync } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";

const arg = (name) => process.argv[process.argv.indexOf(`--${name}`) + 1];
const [exe, feed, want, installed, out] = ["exe", "feed", "want", "installed", "out"].map(arg);
const WIN = process.platform === "win32";
const MAC = process.platform === "darwin";
fs.mkdirSync(out, { recursive: true });
const started = Date.now();
const say = (...a) => console.log(`[${Math.round((Date.now() - started) / 1000)} s]`, ...a);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const fail = (why) => { throw new Error(why); };

http.createServer((req, res) => {
  const name = decodeURIComponent(new URL(req.url, "http://x").pathname.slice(1));
  const file = path.join(feed, path.basename(name));
  const ok = name && fs.existsSync(file);
  say("feed:", req.method, req.url, ok ? 200 : 404);
  if (!ok) { res.writeHead(404); return res.end(); }
  res.writeHead(200, { "content-length": fs.statSync(file).size });
  if (req.method === "HEAD") return res.end();
  fs.createReadStream(file).pipe(res);
}).listen(8905, "127.0.0.1");

// One expression in a page of the old app, over the debug port.
let seq = 0;
function evaluate(page, expression, timeout = 30000) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(page.webSocketDebuggerUrl);
    const timer = setTimeout(() => { ws.close(); reject(new Error("no answer of the page")); }, timeout);
    const id = ++seq;
    ws.onopen = () => ws.send(JSON.stringify({ id, method: "Runtime.evaluate", params: { expression, awaitPromise: true, returnByValue: true } }));
    ws.onerror = () => { clearTimeout(timer); reject(new Error("the page is gone")); };
    ws.onmessage = (m) => {
      const r = JSON.parse(m.data);
      if (r.id !== id) return;
      clearTimeout(timer); ws.close();
      r.result?.exceptionDetails ? reject(new Error(JSON.stringify(r.result.exceptionDetails).slice(0, 500))) : resolve(r.result?.result?.value);
    };
  });
}
async function page() {
  const list = await (await fetch("http://127.0.0.1:9333/json")).json();
  for (const p of list.filter((p) => p.type === "page")) {
    if (await evaluate(p, "typeof window.harnessIPC?.updates?.apply").catch(() => "") === "function") return p;
  }
  return null;
}

// A new user of the old app has no `state` folder, so the app keeps its files in `.pmharness` itself.
const root = path.join(os.homedir(), ".pmharness");
const stateDir = () => (fs.existsSync(path.join(root, "state")) ? path.join(root, "state") : root);
const chats = () => { try { return JSON.parse(fs.readFileSync(path.join(stateDir(), "harness_sessions.json"), "utf8")).sessions.map((s) => s.id); } catch { return []; } };
const version = () => {
  try {
    if (MAC) return execFileSync("/usr/libexec/PlistBuddy", ["-c", "Print :CFBundleShortVersionString", installed], { encoding: "utf8" }).trim();
    if (WIN) return fs.readFileSync(installed, "utf8").trim();
    const next = path.join(feed, `Marionette-${want}.AppImage`);
    // The Electron updater gives the file the new name when the old name had a version.
    return [installed, path.join(path.dirname(installed), path.basename(next))].some((f) => fs.existsSync(f) && fs.statSync(f).size === fs.statSync(next).size) ? want : "old";
  } catch { return ""; }
};
const processes = () => WIN
  ? execFileSync("powershell.exe", ["-NoProfile", "-Command", "Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId) $($_.ExecutablePath) $($_.CommandLine)\" }"], { encoding: "utf8", maxBuffer: 1e8 }).split(/\r?\n/)
  : execFileSync("ps", ["axww", "-o", "pid=,command="], { encoding: "utf8", maxBuffer: 1e8 }).split("\n");
const newApp = () => processes().filter((l) => (MAC ? /Marionette\.app\/Contents\/MacOS\/marionette( |$)/ : WIN ? /\\marionette\.exe/ : /usr\/bin\/marionette|Marionette-.*AppImage/).test(l) && !/remote-debugging-port|--type=|check\.mjs/.test(l));
const backend = () => processes().filter((l) => /harness(\.cli|[\\/]server|\.server)/.test(l));
const shot = (name) => {
  const file = path.join(out, `${name}.png`);
  try {
    if (MAC) execFileSync("screencapture", ["-x", file]);
    else if (WIN) execFileSync("powershell.exe", ["-NoProfile", "-Command", `Add-Type -AssemblyName System.Windows.Forms,System.Drawing; $b=[System.Windows.Forms.Screen]::PrimaryScreen.Bounds; $i=New-Object System.Drawing.Bitmap $b.Width,$b.Height; [System.Drawing.Graphics]::FromImage($i).CopyFromScreen($b.Location,[System.Drawing.Point]::Empty,$b.Size); $i.Save('${file}')`]);
    else execFileSync("import", ["-window", "root", file]);
  } catch (e) { say("no picture:", e.message.split("\n")[0]); }
};

async function main() {
  say("old app:", exe, "version file says", version());
  let main, offered, before, runs = 0, made = 0;
  // Up to v0.9.754 the app ends after its first setup on Windows and Linux, so a person starts it again.
  const start = () => spawn(exe, ["--remote-debugging-port=9333", ...(process.platform === "linux" ? ["--no-sandbox"] : [])],
    { detached: true, stdio: ["ignore", fs.openSync(path.join(out, "old.log"), "a"), fs.openSync(path.join(out, "old.err.log"), "a")] })
    .on("exit", (code) => { say("the old app ended:", code); if (!offered && ++runs < 3) start(); });
  // The old app of a Mac quits 5 s after `apply`, also when macOS still unpacks and checks the update.
  // Nothing is installed then, so a person opens it and tries again.
  for (let tries = 1; version() !== want; tries++) {
    if (tries > (MAC ? 3 : 1)) fail(`still version ${version()}`);
    say("try", tries);
    offered = false;
    start();
    for (let i = 0; i < 180 && !offered; i++) {
      await sleep(5000);
      if (i % 12 === 5) { say("waiting; chats:", chats().length); shot("old"); }
      main = await page().catch(() => null);
      if (!main) continue;
      // A new user has no chat, so the test makes one.
      if (!chats().length) {
        if (++made > 5) fail(`the old app stores no chat in ${stateDir()}`);
        const reply = await evaluate(main, `harnessIPC.postJSON("/api/sessions/create", { title: "Before the switch" })`).catch((e) => e.message);
        say("new chat:", JSON.stringify(reply)?.slice(0, 200));
        continue;
      }
      const reply = await evaluate(main, "harnessIPC.updates.check()", 60000).catch((e) => ({ error: e.message }));
      say("check:", JSON.stringify(reply).slice(0, 400));
      offered = reply?.available && reply.latest === want && reply.installerUpdateRequired;
    }
    shot("old-offers");
    if (!offered) fail("the old app never offered the new version");
    before ??= chats();
    // What the window keeps in the Chromium storage comes over too.
    const draft = JSON.stringify({ "switch-test": { text: "Not sent \u2192", at: 1 } });
    await evaluate(main, `localStorage.setItem("pmharness.sound", "false"); localStorage.setItem("marionette.composerDrafts.v1", ${JSON.stringify(draft)})`);
    await sleep(6000);
    say("chats before:", before.join(" "), "in", stateDir());
    // The page goes away while the app quits, so no answer is a good answer.
    const reply = await evaluate(main, "harnessIPC.updates.apply()", 400000).catch((e) => ({ gone: e.message }));
    say("apply:", JSON.stringify(reply).slice(0, 600));
    if (reply?.ok === false) fail("the old app could not start the update");
    for (let i = 0; i < (MAC ? 45 : 120) && version() !== want; i++) await sleep(2000);
  }
  say("installed", want);
  let app = [];
  for (let i = 0; i < 90 && !app.length; i++) {
    await sleep(2000); app = newApp();
    // The old app quits 5 s after `apply`. When macOS still checks the update then, the updater puts
    // it in but does not try to start it, so a person opens the app.
    if (MAC && i === 14 && !app.length && !fs.readFileSync(path.join(os.homedir(), "Library/Caches/com.marionette.app.ShipIt/ShipIt_stderr.log"), "utf8").includes("Launching new ShipIt")) {
      say("the old updater starts no app: a person opens it");
      execFileSync("open", [path.resolve(installed, "../..")]);
    }
  }
  if (!app.length) { console.log(processes().filter((l) => /arionette/.test(l)).join("\n")); fail("the new app did not start by itself"); }
  say("runs:", app[0].slice(0, 200));
  let server = [];
  for (let i = 0; i < 90 && !server.length; i++) { await sleep(2000); server = backend(); }
  await sleep(20000);
  shot("new");
  if (!newApp().length) fail("the new app ended");
  if (!server.length) fail("the new app has no backend");
  say("backend:", server[0].slice(0, 200));
  const lost = before.filter((id) => !chats().includes(id));
  if (lost.length) fail(`chats are gone: ${lost}`);
  const kept = JSON.parse(fs.readFileSync(path.join(os.homedir(), ".marionette-rune", "storage.json"), "utf8"));
  if (kept["pmharness.sound"] !== "false" || !kept["marionette.composerDrafts.v1"]?.includes("Not sent \u2192")) fail(`the window storage did not come over: ${Object.keys(kept)}`);
  say("each chat, the draft and the settings are there. The switch works.");
}

main().then(() => 0, (e) => { shot("failed"); say("FAILED:", e.message); return 1; }).then((code) => {
  for (const file of ["update.log", "electron.log"].map((f) => path.join(root, f)).concat(path.join(os.tmpdir(), "marionette-setup.log"))) {
    if (fs.existsSync(file)) fs.copyFileSync(file, path.join(out, path.basename(file)));
  }
  const setup = path.join(out, "marionette-setup.log");
  if (fs.existsSync(setup)) say("setup gave up:", fs.readFileSync(setup, "utf8").trim());
  process.exit(code);
});
