import { afterEach, describe, expect, it } from "vitest";
import { resolveSwitchTranscript, clearComposerDraftCache, peekComposerDraft, resolveComposerDraftOnSwitch, clearComposerAttachmentCache, peekComposerAttachments, resolveComposerAttachmentsOnSwitch } from "../components/Conversation";
import type { Item } from "../components/TranscriptList";

/**
 * Phase C warm-cache + non-destructive attach contracts.
 * Mirrors Conversation.tsx session-switch behavior without mounting the full UI.
 */

function makeMsg(role: "user" | "assistant", text: string, id?: string): Item {
  return { kind: "msg", msg: { role, text, ...(id ? { id } : {}) } };
}

describe("resolveSwitchTranscript", () => {
  // Cross-session relic paint is forbidden: a full session A must not leak
  // Investigated/swarm chunks into an uncached (often brand-new empty) B.
  it("cache miss blanks prior items and marks stale (no cross-session relics)", () => {
    const prior = [makeMsg("user", "from A")];
    const r = resolveSwitchTranscript({
      nextId: "sess-b",
      cached: undefined,
      priorItems: prior,
    });
    expect(r.items).toEqual([]);
    expect(r.stale).toBe(true);
    expect(r.blank).toBe(false);
  });
});

describe("per-session composer draft cache across session switch", () => {
  afterEach(() => {
    clearComposerDraftCache();
  });

  it("restores mid-type draft when returning to a session", () => {
    // Mirror useSessionSwitch: cache outgoing draft, restore incoming.
    let input = "hello from A";
    const composerInputRef = { current: input };

    const switchTo = (prevId: string, nextId: string) => {
      const restored = resolveComposerDraftOnSwitch({
        prevId,
        nextId,
        currentDraft: composerInputRef.current,
      });
      composerInputRef.current = restored;
      input = restored;
    };

    switchTo("sess-a", "sess-b");
    expect(input).toBe("");
    expect(peekComposerDraft("sess-a")).toBe("hello from A");

    composerInputRef.current = "typing in B";
    input = "typing in B";
    switchTo("sess-b", "sess-a");
    expect(input).toBe("hello from A");
    expect(peekComposerDraft("sess-b")).toBe("typing in B");
  });
});

describe("per-session composer attachment cache across session switch", () => {
  afterEach(() => {
    clearComposerAttachmentCache();
  });

  it("A attachments must not remain after switch to B; restoring B restores B", () => {
    // Mirror useSessionSwitch: cache outgoing attachments, restore incoming.
    const imgA = {
      path: "uploads/a.png",
      name: "a.png",
      previewUrl: "blob:http://localhost/a",
    };
    const imgB = {
      path: "uploads/b.png",
      name: "b.png",
      previewUrl: "blob:http://localhost/b",
    };
    let attached = [imgA];
    const attachedImagesRef = { current: attached };

    const switchTo = (prevId: string, nextId: string) => {
      const restored = resolveComposerAttachmentsOnSwitch({
        prevId,
        nextId,
        currentAttachments: attachedImagesRef.current,
      });
      attachedImagesRef.current = restored;
      attached = restored;
    };

    switchTo("sess-a", "sess-b");
    expect(attached).toEqual([]);
    expect(peekComposerAttachments("sess-a")).toEqual([imgA]);

    attachedImagesRef.current = [imgB];
    attached = [imgB];
    switchTo("sess-b", "sess-a");
    expect(attached).toEqual([imgA]);
    expect(peekComposerAttachments("sess-b")).toEqual([imgB]);

    switchTo("sess-a", "sess-b");
    expect(attached).toEqual([imgB]);
  });
});
