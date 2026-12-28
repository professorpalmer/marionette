"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {
  compareVersions,
  shellBehindCheckout,
  packagedUpdaterEnabled,
  mergeUpdateAvailability,
  shouldRelaunchAfterSourceUpdate,
  planSeamlessApplyStages,
  describePackagedUpdateError,
  registerPackagedUpdater,
} = require("./packaged-updater.cjs");

test("registerPackagedUpdater: progress + install path via injected autoUpdater", async () => {
  const events = {};
  const sent = [];
  const fakeUpdater = {
    autoDownload: true,
    autoInstallOnAppQuit: false,
    allowDowngrade: true,
    allowPrerelease: true,
    disableWebInstaller: false,
    on(name, cb) { events[name] = cb; },
    async checkForUpdates() {
      events["update-available"]({ version: "0.9.162" });
      return { updateInfo: { version: "0.9.162" } };
    },
    async downloadUpdate() {
      events["download-progress"]({ percent: 50 });
      events["update-downloaded"]({ version: "0.9.162" });
    },
    quitAndInstall() { fakeUpdater._quitCalled = true; },
  };
  const handle = registerPackagedUpdater(
    { handle() {} },
    { isPackaged: true },
    {
      createAutoUpdater: () => fakeUpdater,
      broadcast: (channel, payload) => sent.push({ channel, payload }),
      log: () => {},
    },
  );
  assert.equal(handle.enabled, true);
  assert.equal(fakeUpdater.autoDownload, false);
  assert.equal(fakeUpdater.disableWebInstaller, true);

  const checked = await handle.check();
  assert.equal(checked.available, true);
  assert.equal(checked.latest, "0.9.162");

  const installed = await handle.downloadAndInstall();
  assert.equal(installed.ok, true);
  assert.equal(installed.packagedInstallPending, true);
  assert.ok(sent.some((s) => s.channel === "updates:progress" && s.payload.stage === "download"));
  // quitAndInstall is deferred; wait for the timeout
  await new Promise((r) => setTimeout(r, 500));
  assert.equal(fakeUpdater._quitCalled, true);
});
