/**
 * streamErrorText: the renderer's terminal text for a failed live stream.
 * Regression for the v0.9.95 update-skew incident -- a 403 from the backend
 * auth gate must read as an authentication/backend problem, not the generic
 * "[aborted] Connection closed" chrome, and must never echo raw error payloads
 * (which cross the IPC boundary and could carry sensitive text).
 */
import { describe, expect, it } from "vitest";
import { STREAM_ABORT_MESSAGE, streamErrorText, streamOnDoneDecision } from "../components/conversation/streamTerminal";

const SECRET = "deadbeefcafe1234deadbeefcafe1234";

describe("streamErrorText", () => {
  it("renders an authentication error for a structured 403 from the Electron bridge", () => {
    const text = streamErrorText({
      status: 403,
      code: "auth",
      message: "backend rejected the stream (HTTP 403: authentication failed)",
    });
    expect(text).toMatch(/403/);
    expect(text).toMatch(/authentication failed/i);
    expect(text).toMatch(/out of sync|relaunch/i);
    expect(text).not.toBe(STREAM_ABORT_MESSAGE);
  });

  it("never echoes raw error payload text (no token/body leakage)", () => {
    for (const err of [
      { status: 403, code: "auth", message: `rejected token ${SECRET}` },
      new Error(`stream /api/chat?token=${SECRET} -> 403`),
      { status: null, code: "ECONNRESET", message: `reset while sending ${SECRET}` },
      `weird failure carrying ${SECRET}`,
    ]) {
      expect(streamErrorText(err as any)).not.toContain(SECRET);
    }
  });
});

describe("Wave 5 stream terminal chrome gates", () => {
  it("treats stream EOF without assistant_done as an honest abort", () => {
    expect(streamOnDoneDecision({ turnSettled: false, userStopped: false }).kind).toBe(
      "abort_error",
    );
    expect(streamOnDoneDecision({ turnSettled: true, userStopped: false }).kind).toBe("done");
  });
});
