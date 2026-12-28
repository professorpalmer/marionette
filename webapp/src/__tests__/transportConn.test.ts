import { withEndpointDiscovery } from "./endpointFixture";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DESKTOP_BRIDGE_MISSING } from "../lib/operationalDiagnostic";
import { getActiveDiagnostic, resetDiagnosticBus } from "../lib/operationalDiagnosticBus";
import { getJSON, stream } from "../lib/transport";

describe("desktop bridge refuse", () => {
  afterEach(() => {
    resetDiagnosticBus();
    vi.restoreAllMocks();
  });

  it("throws one desktop-bridge diagnostic instead of fetching", async () => {
    const w = window as any;
    const prev = w.harnessIPC;
    delete w.harnessIPC;
    vi.spyOn(navigator, "userAgent", "get").mockReturnValue("Mozilla/5.0 Electron/39.0.0");
    await expect(getJSON("/api/workspaces")).rejects.toMatchObject({
      code: DESKTOP_BRIDGE_MISSING,
      message: "Desktop bridge is missing",
    });
    expect(getActiveDiagnostic()?.code).toBe(DESKTOP_BRIDGE_MISSING);
    if (prev === undefined) delete w.harnessIPC;
    else w.harnessIPC = prev;
  });
});

describe("web fetch SSE stream terminal settle", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  function sseResponse(chunks: string[]): Response {
    const encoder = new TextEncoder();
    let i = 0;
    const body = new ReadableStream<Uint8Array>({
      pull(controller) {
        if (i < chunks.length) {
          controller.enqueue(encoder.encode(chunks[i++]));
          return;
        }
        controller.close();
      },
    });
    return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
  }

  it("calls onDone when the body ends without a framing done event", async () => {
    const w = window as any;
    const prevIpc = w.harnessIPC;
    delete w.harnessIPC;
    vi.stubGlobal(
      "fetch",
      withEndpointDiscovery(vi.fn(async () => sseResponse(['data: {"kind":"message_delta","data":{"text":"hi"}}\n\n']))),
    );
    const events: string[] = [];
    let done = false;
    let err: unknown = null;
    stream(
      "/api/chat",
      (ev) => { events.push(ev.kind); },
      () => { done = true; },
      (e) => { err = e; },
    );
    await vi.waitFor(() => expect(done).toBe(true));
    expect(events).toEqual(["message_delta"]);
    expect(err).toBeNull();
    if (prevIpc === undefined) delete w.harnessIPC;
    else w.harnessIPC = prevIpc;
  });
});
