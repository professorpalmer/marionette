"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { EventEmitter } = require("node:events");
const { createNativeComputer, _test } = require("./native-computer.cjs");

const echoHelper = String.raw`
const readline = require("node:readline");
readline.createInterface({ input: process.stdin }).on("line", line => {
  const request = JSON.parse(line);
  if (request.operation === "hang") return;
  if (request.operation === "fail") process.stdout.write(JSON.stringify({ id: request.id, ok: false, error: "native refusal" }) + "\n");
  else process.stdout.write(JSON.stringify({ id: request.id, ok: true, result: { operation: request.operation } }) + "\n");
});`;

test("protocol correlates replies, surfaces native errors, and kills work on abort", async () => {
  const client = _test.createProtocolClient({ file: process.execPath, args: ["-e", echoHelper] });
  try {
    assert.deepEqual(await client.request({ operation: "status" }), { operation: "status" });
    await assert.rejects(client.request({ operation: "fail" }), /native refusal/);
    const abort = new AbortController();
    const pending = client.request({ operation: "hang" }, abort.signal);
    abort.abort();
    await assert.rejects(pending, /cancelled/);
    assert.deepEqual(await client.request({ operation: "apps" }), { operation: "apps" });
  } finally { client.close(); }
});

test("payload validation admits only the fixed native operation schema", () => {
  assert.equal(_test.validatePayload({ operation: "status" }).operation, "status");
  assert.equal(_test.validatePayload({ operation: "snapshot", app_id: "bundle:test" }).operation, "snapshot");
  assert.equal(_test.validatePayload({ operation: "click", app_id: "bundle:test", snapshot_id: "one", ref: "r1" }).ref, "r1");
  assert.throws(() => _test.validatePayload({ operation: "eval", script: "whoami" }), /operation/);
  assert.throws(() => _test.validatePayload({ operation: "status", command: "whoami" }), /unknown field/);
  assert.throws(() => _test.validatePayload({ operation: "click", app_id: "a", snapshot_id: "s" }), /requires ref or coordinates/);
  assert.throws(() => _test.validatePayload({ operation: "type", app_id: "a", snapshot_id: "s", text: "x".repeat(70000) }), /text is invalid/);
  const keypress = { operation: "keypress", app_id: "a", snapshot_id: "s" };
  assert.throws(() => _test.validatePayload({ ...keypress, keys: ["WIN", "R"] }, "win32"), /app-scoped/);
  assert.throws(() => _test.validatePayload({ ...keypress, keys: ["CMD", "TAB"] }, "darwin"), /app-scoped/);
  assert.throws(() => _test.validatePayload({ ...keypress, keys: ["CTRL", "ALT", "DELETE"] }, "win32"), /app-scoped/);
  assert.ok(_test.validatePayload({ ...keypress, keys: ["CMD", "SHIFT", "Z"] }, "darwin"));
});
