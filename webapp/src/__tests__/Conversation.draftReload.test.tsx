// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import Conversation from "../components/Conversation";
import { clearComposerAttachmentCache } from "../components/conversation/composerAttachmentCache";
import { clearComposerDraftCache, forgetComposerDraftMemory } from "../components/conversation/composerDraftCache";
import { withEndpointDiscovery } from "./endpointFixture";

vi.mock("../components/PilotPicker", () => ({ default: () => null }));
vi.mock("../components/SwarmReasoningPicker", () => ({ default: () => null }));
vi.mock("../components/conversation/WorkspaceChip", () => ({ default: () => null }));

const STORE_KEY = "marionette.composerDrafts.v1";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
  clearComposerAttachmentCache();
  clearComposerDraftCache();
});

/** Mount the chat on session A. The transcript reply says if A is encrypted. */
async function mount(sealed: boolean) {
  let transcriptReads = 0;
  vi.stubGlobal("fetch", withEndpointDiscovery(async (input) => {
    const path = String(input).split("?")[0];
    if (path === "/api/sessions/transcript") transcriptReads += 1;
    const payload = path === "/api/session/queue" ? { ok: true, session_id: "A", items: [], held_items: [], receipts: [], recovery: [] }
      : path === "/api/sessions/transcript" ? { history: [], display: [], sealed }
      : path === "/api/session/state" ? { state: "idle", runners: [], pending_swarms: false }
      : path === "/api/commands" ? { commands: [] }
      : path === "/api/swarm/live" ? []
      : path === "/api/workspace/files" ? { files: [], folders: [] } : {};
    return Response.json(payload);
  }));
  const view = render(<Conversation config={null} onArtifacts={() => {}} onJobChange={() => {}} activeSessionId="A" />);
  await waitFor(() => expect(transcriptReads).toBeGreaterThan(0));
  await act(async () => { await Promise.resolve(); });
  return { view, input: () => screen.getByPlaceholderText<HTMLTextAreaElement>("Message the pilot...") };
}

async function reload(view: { unmount: () => void }, sealed: boolean) {
  view.unmount();
  forgetComposerDraftMemory();
  return mount(sealed);
}

it("gives the typed draft back after a reload", async () => {
  const first = await mount(false);
  fireEvent.change(first.input(), { target: { value: "half a thought" } });
  await waitFor(() => expect(localStorage.getItem(STORE_KEY)).toContain("half a thought"));
  const second = await reload(first.view, false);
  await waitFor(() => expect(second.input().value).toBe("half a thought"));
});

it("saves the draft at once when the page goes away", async () => {
  const first = await mount(false);
  fireEvent.change(first.input(), { target: { value: "typed just before the reload" } });
  window.dispatchEvent(new Event("pagehide"));
  expect(localStorage.getItem(STORE_KEY)).toContain("typed just before the reload");
});

it("does not keep the draft of an encrypted session across a reload", async () => {
  const first = await mount(true);
  fireEvent.change(first.input(), { target: { value: "private words" } });
  await new Promise((resolve) => setTimeout(resolve, 400));
  window.dispatchEvent(new Event("pagehide"));
  expect(localStorage.getItem(STORE_KEY)).toBeNull();
  const second = await reload(first.view, true);
  expect(second.input().value).toBe("");
});
