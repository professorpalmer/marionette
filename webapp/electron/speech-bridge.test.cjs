"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const EventEmitter = require("node:events");
const { PassThrough } = require("node:stream");
const { createSpeechBridge, macMajor, MICROPHONE_SETTINGS_URL } = require("./speech-bridge.cjs");

function fakeChild() {
  const child = new EventEmitter();
  child.stdin = new PassThrough();
  child.stdout = new PassThrough();
  child.stderr = new PassThrough();
  child.written = [];
  child.stdin.on("data", chunk => child.written.push(Buffer.from(chunk)));
  child.killed = null;
  child.kill = signal => { child.killed = signal; };
  return child;
}

function fakeSender(id = 7) {
  return { id, events: [], isDestroyed: () => false, send(channel, event) { this.events.push([channel, event]); } };
}

function bridge(overrides = {}) {
  const children = [];
  const calls = { spawn: [], compile: [], ask: 0, opened: [] };
  const access = { value: overrides.microphone || "not-determined" };
  const instance = createSpeechBridge({
    app: { isPackaged: false, getPath: () => "/tmp/user-data" },
    platform: "darwin",
    osRelease: "25.4.0",
    systemPreferences: {
      getMediaAccessStatus: () => access.value,
      askForMediaAccess: async () => { calls.ask += 1; access.value = overrides.grant === false ? "denied" : "granted"; return overrides.grant !== false; },
    },
    shell: { openExternal: async url => { calls.opened.push(url); } },
    compile: async (destination, source, frameworks) => {
      calls.compile.push({ destination, source, frameworks });
      if (overrides.compileError) throw new Error(overrides.compileError);
      return destination;
    },
    spawn: (file, args) => {
      calls.spawn.push({ file, args });
      const child = fakeChild();
      children.push(child);
      return child;
    },
    ...overrides.options,
  });
  return { instance, children, calls, access };
}

test("start streams helper JSON lines to the renderer and stop closes stdin", async () => {
  const { instance, children, calls } = bridge();
  const sender = fakeSender();
  const started = await instance.start(sender, { locale: "en-GB" });
  assert.equal(started.ok, true);
  assert.deepEqual(calls.spawn[0].args, ["--locale", "en-GB"]);
  const child = children[0];
  child.stdout.write('{"type":"ready"}\n{"type":"partial","te');
  child.stdout.write('xt":"hello"}\nnot json\n');
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(sender.events.map(([, e]) => e), [
    { id: started.id, type: "ready" },
    { id: started.id, type: "partial", text: "hello" },
  ]);
  assert.ok(sender.events.every(([channel]) => channel === "voice:event"));

  instance.write(started.id, new Uint8Array([1, 0, 2, 0]));
  instance.write(started.id, new Uint8Array([1, 0, 2]));
  instance.write("other", new Uint8Array([1, 0]));
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(Buffer.concat(child.written), Buffer.from([1, 0, 2, 0]));

  let ended = false;
  child.stdin.on("finish", () => { ended = true; });
  instance.stop(started.id);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ended, true);
  child.emit("exit", 0, null);
  assert.deepEqual(sender.events.at(-1)[1], { id: started.id, type: "exit", code: 0, signal: null, stderr: undefined });
});
