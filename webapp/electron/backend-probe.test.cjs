"use strict";

// Tests for the authenticated backend reuse probe (backend-probe.cjs).
// Regression: startBackend's reuse path used to accept ANY http answer on the
// marker port as "healthy", so a live backend holding a different token was
// adopted and every renderer request 403'd. Run with
// `node --test electron/*.test.cjs`.

const { test } = require("node:test");
const assert = require("node:assert/strict");
const http = require("node:http");

const {
  isAuthenticatedBackendHealthy,
  probeAuthenticatedBackend,
  waitForAuthenticatedBackend,
  requestAuthenticatedBackendStop,
} = require("./backend-probe.cjs");

const GOOD_TOKEN = "feedface0123456789abcdef01234567";

function startTokenGatedServer() {
  const server = http.createServer((req, res) => {
    if (req.headers["x-harness-token"] === GOOD_TOKEN) {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end('{"ok":true}');
    } else {
      res.writeHead(403, { "Content-Type": "application/json" });
      res.end('{"error":"missing or bad token"}');
    }
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => resolve({ server, port: server.address().port }));
  });
}

test("probe rejects a live backend on token mismatch (403 is NOT healthy)", async () => {
  const { server, port } = await startTokenGatedServer();
  try {
    await assert.rejects(
      probeAuthenticatedBackend({ port, token: "wrong-token" }),
      (err) => {
        assert.equal(err.tokenRejected, true);
        assert.ok(!String(err.message).includes("wrong-token"), "error must not echo the token");
        assert.ok(!String(err.message).includes(GOOD_TOKEN), "error must not echo the token");
        return true;
      }
    );
  } finally {
    server.close();
  }
});

test("requestAuthenticatedBackendStop: real HTTP leftover exits after /api/restart", async () => {
  let acceptedRestart = false;
  const server = http.createServer((req, res) => {
    if (req.headers["x-harness-token"] !== GOOD_TOKEN) {
      res.writeHead(403);
      res.end("{}");
      return;
    }
    if (req.method === "POST" && req.url === "/api/restart") {
      acceptedRestart = true;
      res.writeHead(200);
      res.end('{"ok":true,"restarting":true}');
      setImmediate(() => server.close());
      return;
    }
    res.writeHead(200);
    res.end('{"ok":true}');
  });
  const port = await new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => resolve(server.address().port));
  });
  try {
    assert.equal(
      await requestAuthenticatedBackendStop({
        port,
        token: GOOD_TOKEN,
        timeoutMs: 2000,
        probeIntervalMs: 20,
      }),
      true,
    );
    assert.equal(acceptedRestart, true);
  } finally {
    server.close();
  }
});
