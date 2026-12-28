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

test("describePackagedUpdateError: ShipIt requirement mismatch names the unsigned zip", () => {
  const explained = describePackagedUpdateError(
    "Code signature at URL file:///tmp/Marionette.app/ did not pass validation: code failed to satisfy specified code requirement(s)",
  );
  assert.match(explained, /not signed with the same Developer ID/);
  assert.match(explained, /CSC_FOR_PULL_REQUEST/);
});

test("planSeamlessApplyStages: git + shell becomes one source-then-shell sequence", () => {
  const both = planSeamlessApplyStages({
    isPackaged: true,
    gitAvailable: true,
    packagedAvailable: true,
    shellSkew: true,
  });
  assert.equal(both.runSource, true);
  assert.equal(both.runShell, true);
  assert.deepEqual(both.sequence, ["source", "shell"]);

  const shellOnly = planSeamlessApplyStages({
    isPackaged: true,
    gitAvailable: false,
    packagedDownloaded: true,
    shellSkew: true,
  });
  assert.deepEqual(shellOnly.sequence, ["shell"]);

  const sourceOnly = planSeamlessApplyStages({
    isPackaged: false,
    gitAvailable: true,
    packagedAvailable: true,
  });
  assert.deepEqual(sourceOnly.sequence, ["source"]);
  assert.equal(sourceOnly.runShell, false);

  // After a source pull, main-process changes force the shell stage even when
  // the pre-apply packaged check looked idle.
  const afterMain = planSeamlessApplyStages({
    isPackaged: true,
    gitAvailable: false,
    mainProcessChanged: true,
  });
  assert.deepEqual(afterMain.sequence, ["shell"]);
});
