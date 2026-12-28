import {
  cleanup,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import {
  useLayoutEffect,
  useRef,
  useState,
  type RefObject,
} from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TranscriptList, type Item } from "../components/TranscriptList";
import { feedLayoutMotionEnabled } from "../components/conversation/feedMotion";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function listProps(
  items: Item[],
  scrollContainerRef: RefObject<HTMLDivElement | null> = { current: null },
) {
  return {
    items,
    status: "done" as const,
    compactingStatus: null as string | null,
    editingIndex: null as number | null,
    auto: false,
    plan: false,
    turnOpen: false,
    scrollContainerRef,
    onEditMessage: vi.fn(),
    onExecuteSend: vi.fn(),
    onImageClick: vi.fn(),
    onSetCard: vi.fn(),
    onExecutePlan: vi.fn(),
    onCommandApproval: vi.fn(),
  };
}

function longTranscript(count: number): Item[] {
  const items: Item[] = [];
  for (let i = 0; i < count; i++) {
    items.push({
      kind: "msg",
      msg: { role: "user", text: `user turn ${i}` },
    });
    items.push({
      kind: "msg",
      msg: { role: "assistant", text: `assistant reply ${i}` },
    });
  }
  return items;
}

/** TanStack reads offsetHeight first, then RO borderBoxSize — feed both. */
class SizedResizeObserver {
  private readonly callback: ResizeObserverCallback;
  constructor(callback: ResizeObserverCallback) {
    this.callback = callback;
  }
  observe(target: Element) {
    const box = { inlineSize: 600, blockSize: 360 };
    const rect = {
      x: 0,
      y: 0,
      width: 600,
      height: 360,
      top: 0,
      left: 0,
      bottom: 360,
      right: 600,
      toJSON() {
        return this;
      },
    };
    this.callback(
      [
        {
          target,
          contentRect: rect as DOMRectReadOnly,
          borderBoxSize: [box],
          contentBoxSize: [box],
          devicePixelContentBoxSize: [box],
        } as ResizeObserverEntry,
      ],
      this as unknown as ResizeObserver,
    );
  }
  unobserve() {}
  disconnect() {}
}

function sizeFeedElement(el: HTMLDivElement) {
  Object.defineProperty(el, "offsetHeight", {
    configurable: true,
    get: () => 360,
  });
  Object.defineProperty(el, "offsetWidth", {
    configurable: true,
    get: () => 600,
  });
  Object.defineProperty(el, "clientHeight", {
    configurable: true,
    get: () => 360,
  });
  Object.defineProperty(el, "clientWidth", {
    configurable: true,
    get: () => 600,
  });
  Object.defineProperty(el, "scrollHeight", {
    configurable: true,
    get: () => 80 * 72,
  });
  el.getBoundingClientRect = () =>
    ({
      x: 0,
      y: 0,
      width: 600,
      height: 360,
      top: 0,
      left: 0,
      bottom: 360,
      right: 600,
      toJSON() {
        return this;
      },
    }) as DOMRect;
}

function VirtualFeedHarness({ items }: { items: Item[] }) {
  const feedRef = useRef<HTMLDivElement>(null);
  const [, setReady] = useState(0);
  useLayoutEffect(() => {
    const el = feedRef.current;
    if (!el) return;
    sizeFeedElement(el);
    setReady((n) => n + 1);
  }, []);
  return (
    <div
      ref={feedRef}
      data-testid="virtual-feed"
      style={{ height: 360, overflow: "auto" }}
    >
      <TranscriptList {...listProps(items, feedRef)} />
    </div>
  );
}

function parseTranslateY(transform: string): number | null {
  const match = /translateY\(([-\d.]+)px\)/.exec(transform);
  return match ? Number(match[1]) : null;
}

describe("feed Motion", () => {

  it("keeps distinct virtualizer translateY", async () => {
    expect(feedLayoutMotionEnabled(false)).toBe(true);
    vi.stubGlobal("ResizeObserver", SizedResizeObserver);
    render(<VirtualFeedHarness items={longTranscript(40)} />);

    await waitFor(() => {
      const rows = screen.getAllByTestId("transcript-virtual-row");
      expect(rows.length).toBeGreaterThan(1);
    });

    const rows = screen.getAllByTestId("transcript-virtual-row");
    const ys = rows.map((row) => parseTranslateY((row as HTMLElement).style.transform));
    expect(ys.every((y) => y != null)).toBe(true);
    expect(new Set(ys).size).toBe(ys.length);
    expect(ys.some((y) => y !== 0)).toBe(true);
  });
});
