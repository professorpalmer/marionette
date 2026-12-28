"use strict";

// Unit tests for the harness:stream SSE terminal contract (stream-bridge.cjs).
// Regression for the v0.9.95 update-skew incident: a 403 stream response used
// to fall through the SSE parser into `end` -> `:done`, which the renderer read
// as a clean close and painted the generic "[aborted]" message. Run with
// `node --test electron/*.test.cjs`.

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");

const {
  sanitizedStreamHttpError,
  sanitizedStreamConnError,
  wireStreamResponse,
} = require("./stream-bridge.cjs");

const SECRET_TOKEN = "deadbeefcafe1234deadbeefcafe1234";

function fakeResponse(statusCode) {
  const res = new EventEmitter();
  res.statusCode = statusCode;
  res.setEncoding = () => {};
  res.destroy = () => { res.destroyed = true; };
  return res;
}

function wireWithRecorder(res) {
  const calls = { events: [], done: 0, errors: [] };
  wireStreamResponse(res, {
    onEvent: (ev) => calls.events.push(ev),
    onDone: () => { calls.done += 1; },
    onError: (payload) => calls.errors.push(payload),
  });
  return calls;
}

test("403 response maps to :error (never :done), even when end fires", () => {
  const res = fakeResponse(403);
  const calls = wireWithRecorder(res);
  // Old backend behavior: JSON error body, then stream end.
  res.emit("data", `{"error":"missing or bad token ${SECRET_TOKEN}"}`);
  res.emit("end");
  assert.equal(calls.done, 0, "a 403 must never emit :done");
  assert.equal(calls.errors.length, 1);
  assert.equal(calls.errors[0].status, 403);
  assert.equal(calls.errors[0].code, "auth");
});

test("2xx SSE frames flow through; done frame ends the stream once", () => {
  const res = fakeResponse(200);
  const calls = wireWithRecorder(res);
  res.emit("data", 'data: {"kind":"delta","data":{"text":"hi"}}\n\n');
  res.emit("data", 'data: {"kind": "done"}\n\n');
  res.emit("end"); // must not double-fire the terminal callback
  assert.equal(calls.events.length, 1);
  assert.equal(calls.events[0].kind, "delta");
  assert.equal(calls.done, 1);
  assert.equal(calls.errors.length, 0);
});

for (const code of ["input_commit_uncertain", "input_stopped"])

for (const code of ["endpoint_mismatch", "boot_mismatch"])

test("real HTTP input rejection reaches the renderer contract with its safe code", async () => {
  const http = require("node:http");
  const server = http.createServer((_req, res) => {
    res.writeHead(503, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ ok: false, code: "input_attachment_unavailable", error: SECRET_TOKEN }));
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  try {
    const payload = await new Promise((resolve, reject) => {
      const req = http.get({ host: "127.0.0.1", port: server.address().port }, (res) => {
        wireStreamResponse(res, {
          onEvent: () => reject(new Error("HTTP failure emitted an SSE event")),
          onDone: () => reject(new Error("HTTP failure emitted completion")),
          onError: resolve,
        });
      });
      req.on("error", reject);
    });
    assert.equal(payload.code, "input_attachment_unavailable");
    assert.equal(payload.status, 503);
    assert.ok(!JSON.stringify(payload).includes(SECRET_TOKEN));
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});
