import { describe, expect, it } from "vitest";
import { showToast, toastDurationMs } from "../lib/harnessToast";

describe("toastDurationMs", () => {
  it("keeps error copy readable", () => {
    expect(toastDurationMs("Configured pilot DeepSeek is unavailable — using Luna.")).toBe(12000);
    expect(toastDurationMs("Model switch failed -- try again")).toBe(12000);
  });

  it("keeps routine notices short", () => {
    expect(toastDurationMs("Path copied")).toBe(4000);
  });

  it("keeps a problem that starts with Could not readable", () => {
    expect(toastDurationMs("Could not rename the session")).toBe(12000);
    expect(toastDurationMs("Could not switch to main")).toBe(12000);
  });

  it("gives a long note more time, up to the limit for a problem", () => {
    const long = "Session deleted. The next session is not open because all session slots are busy. Stop another turn, then select a session.";
    expect(toastDurationMs(long)).toBeGreaterThan(8000);
    expect(toastDurationMs(long.repeat(4))).toBe(12000);
  });
});

describe("showToast", () => {
  function sent(send: () => void): unknown {
    let detail: unknown;
    const onToast = (e: Event) => { detail = (e as CustomEvent).detail; };
    window.addEventListener("harness-toast", onToast);
    send();
    window.removeEventListener("harness-toast", onToast);
    return detail;
  }

  it("sends a problem as plain text and a completed action with its tone", () => {
    expect(sent(() => showToast("Could not copy"))).toBe("Could not copy");
    expect(sent(() => showToast("Exported MD", "ok"))).toEqual({ message: "Exported MD", tone: "ok" });
  });
});
