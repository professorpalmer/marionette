// The first start of a packaged app on a clean machine: the app sets itself up, opens its main
// window, and stays open. CI runs it on the unpacked app of Windows and Linux:
//
//   node scripts/first-start-smoke.mjs release/linux-unpacked/marionette
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

export async function firstStart(file) {
  const exe = path.resolve(file);
  // Windows keeps the real home: Chromium ends when the user folders of a made-up profile are absent.
  const home = process.platform === "win32" ? os.homedir() : fs.mkdtempSync(path.join(os.tmpdir(), "mn-first-start-"));
  const log = path.join(home, ".pmharness", "electron.log");
  const env = { ...process.env, HOME: home };
  const app = spawn(exe, process.platform === "linux" ? ["--no-sandbox"] : [], { env, stdio: "inherit", detached: process.platform !== "win32" });
  let ended = null;
  app.on("exit", (code) => { ended = code ?? "signal"; });
  app.on("error", (error) => { ended = error.message; });

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const opened = () => fs.existsSync(log) && fs.readFileSync(log, "utf8").includes("loadRenderer:");
  let problem = "no main window after 10 minutes";
  for (let i = 0; i < 600 && ended === null; i++) {
    await sleep(1000);
    if (!opened()) continue;
    await sleep(10000); // The old fault ended the app at this point.
    problem = "";
    break;
  }
  if (ended !== null) problem = `the app ended by itself (${ended})`;
  else if (process.platform === "win32") spawnSync("taskkill", ["/PID", String(app.pid), "/T", "/F"]);
  else process.kill(-app.pid, "SIGKILL"); // Its own group: detached above.
  if (fs.existsSync(log)) console.log(fs.readFileSync(log, "utf8"));
  console.log(problem ? `FAILED: ${problem}` : "ok: the app is set up and stays open");
  return !problem;
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) process.exit((await firstStart(process.argv[2])) ? 0 : 1);
