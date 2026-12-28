import { createRef, type ReactNode } from "react";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import ConversationChatColumn from "../components/conversation/ConversationChatColumn";
import { FEED_COMPOSER_CLEARANCE_PX, FEED_SCROLLPORT_OVERFLOW_ANCHOR, feedLiveStreamOpen, feedSeatingReservePx } from "../components/conversation/feedScroll";
import type { Item } from "../components/TranscriptList";

afterEach(() => {
  cleanup();
});

function renderColumn(opts: {
  items?: Item[];
  composerDock?: ReactNode;
  status?: "idle" | "thinking" | "executing" | "done" | "error" | "streaming" | "awaiting_swarm";
  turnOpen?: boolean;
} = {}) {
  const feedRef = createRef<HTMLDivElement>();
  const feedContentRef = createRef<HTMLDivElement>();
  render(
    <div style={{ height: 640, display: "flex", flexDirection: "column" }}>
      <ConversationChatColumn
        feedRef={feedRef}
        feedContentRef={feedContentRef}
        transcriptStale={false}
        items={opts.items ?? []}
        status={opts.status ?? "idle"}
        compactingStatus={null}
        editingIndex={null}
        auto={false}
        plan={false}
        busyElapsedMs={null}
        turnOpen={opts.turnOpen ?? false}
        onEditMessage={vi.fn()}
        onExecuteSend={vi.fn()}
        onImageClick={vi.fn()}
        onSetCard={vi.fn()}
        onExecutePlan={vi.fn()}
        onCommandApproval={vi.fn()}
        composerDock={opts.composerDock ?? <div data-testid="fake-composer">Message the composer</div>}
      />
    </div>,
  );
  return { feedRef, feedContentRef };
}

describe("chat column feed alignment", () => {

  it("keeps composer clearance while streaming (Cursor-like gap)", () => {
    renderColumn({
      status: "streaming",
      turnOpen: true,
      items: [
        { kind: "msg", msg: { role: "user", text: "hello" } },
        {
          kind: "msg",
          msg: { role: "assistant", text: "a longer live answer that keeps growing", streaming: true },
        },
      ],
    });
    const scrollport = screen.getByTestId("transcript-feed-scrollport");
    const content = screen.getByTestId("transcript-feed-content");
    expect(feedLiveStreamOpen("streaming", false)).toBe(true);
    expect(feedSeatingReservePx({ liveStreamOpen: true })).toBe(FEED_COMPOSER_CLEARANCE_PX);
    expect(content.style.paddingBottom).toBe(`${FEED_COMPOSER_CLEARANCE_PX}px`);
    expect(scrollport.style.scrollPaddingBottom).toBe(
      `${FEED_COMPOSER_CLEARANCE_PX}px`,
    );
    expect(scrollport.style.overflowAnchor).toBe(FEED_SCROLLPORT_OVERFLOW_ANCHOR);
    expect(content.className).toContain("min-h-full");
    expect(content.className).toContain("justify-start");
  });
});
