import { describe, expect, it } from "vitest";
import { FEED_REPIN_THRESHOLD_PX, isFeedInputInterrupt, nextFeedSpringFollow, shouldUnpinOnKeyboard, feedResizeScrollFollowDecision, mergeFeedResizeObservationSnapshots, nextFeedPinState, scrollTopAfterFeedHeightChange, scrollToFeedEnd, applyUserSubmitFeedPin, shouldShowJumpToBottom } from "../components/conversation/feedScroll";

describe("feedScroll hysteresis", () => {
  const height = 2000;
  const client = 400;

  it("hides jump-to-latest when the viewport is already at the tail", () => {
    expect(
      shouldShowJumpToBottom({ pinned: false, settling: false, atTail: true }),
    ).toBe(false);
    expect(
      shouldShowJumpToBottom({
        pinned: false,
        settling: false,
        distanceFromEndPx: 10,
      }),
    ).toBe(false);
    expect(
      shouldShowJumpToBottom({
        pinned: false,
        settling: false,
        distanceFromEndPx: 80,
      }),
    ).toBe(true);
  });
});

describe("scrollTopAfterFeedHeightChange", () => {
  const client = 400;

  it("does not follow fold or tool-shelf expansion while unpinned", () => {
    expect(
      scrollTopAfterFeedHeightChange({
        scrollHeight: 2400,
        scrollTop: 200,
        clientHeight: client,
        pinned: false,
        settling: false,
        releasedByGesture: false,
      }),
    ).toBeNull();
    expect(
      feedResizeScrollFollowDecision({
        scrollHeight: 2400,
        scrollTop: 200,
        clientHeight: client,
        offsetHeight: client,
        snapshotPinned: false,
        snapshotSettling: false,
        snapshotScrollTop: 200,
        snapshotScrollHeight: 2000,
        releasedByGesture: false,
      }),
    ).toEqual({ kind: "noop" });
  });
});

describe("feedResizeScrollFollowDecision", () => {
  const client = 400;
  const offset = 400;

  it("no-ops when scrollTop drops between observation and rAF while content grew", () => {
    const oldMax = 1600 - client;
    const newHeight = 2200;
    expect(
      feedResizeScrollFollowDecision({
        scrollHeight: newHeight,
        scrollTop: 400,
        clientHeight: client,
        offsetHeight: offset,
        snapshotPinned: true,
        snapshotSettling: false,
        snapshotScrollTop: oldMax,
        snapshotScrollHeight: 1600,
        releasedByGesture: false,
      }),
    ).toEqual({ kind: "noop" });
  });

  it("restores pin ownership when already at max with valid pinned snapshot", () => {
    const max = 2000 - client;
    expect(
      feedResizeScrollFollowDecision({
        scrollHeight: 2000,
        scrollTop: max,
        clientHeight: client,
        offsetHeight: offset,
        snapshotPinned: true,
        snapshotSettling: false,
        snapshotScrollTop: max,
        snapshotScrollHeight: 2000,
        releasedByGesture: false,
      }),
    ).toEqual({ kind: "restore_pin_only" });
  });
});

describe("mergeFeedResizeObservationSnapshots", () => {
  it("merges pinned/settling monotonically while preserving earliest scroll geometry", () => {
    const first = {
      pinned: false,
      settling: false,
      scrollTop: 400,
      scrollHeight: 2000,
    };
    const second = {
      pinned: true,
      settling: true,
      scrollTop: 1600,
      scrollHeight: 2200,
    };
    expect(mergeFeedResizeObservationSnapshots(first, second)).toEqual({
      pinned: true,
      settling: true,
      scrollTop: 400,
      scrollHeight: 2000,
    });
  });
});

describe("feedScroll spring follow", () => {

  it("preserves distance-from-end then springs residual pin error", () => {
    const sprung = nextFeedSpringFollow({
      scrollTop: 1198,
      maxScrollTop: 1280,
      contentDeltaPx: 80,
      velocityPxPerMs: 0,
    });
    expect(sprung.scrollTop).toBeGreaterThan(1198);
    expect(sprung.scrollTop).toBeLessThanOrEqual(1280);
  });

  it("unpins on keyboard input and treats wheel/touch/keyboard as interrupts", () => {
    expect(shouldUnpinOnKeyboard("PageUp")).toBe(true);
    expect(shouldUnpinOnKeyboard("ArrowUp")).toBe(true);
    expect(shouldUnpinOnKeyboard("Home")).toBe(true);
    expect(shouldUnpinOnKeyboard("ArrowDown")).toBe(false);
    expect(isFeedInputInterrupt("wheel")).toBe(true);
    expect(isFeedInputInterrupt("keyboard")).toBe(true);
    expect(
      nextFeedPinState({
        wasPinned: true,
        releasedByGesture: false,
        scrollHeight: 2000,
        scrollTop: 800,
        clientHeight: 400,
        prevScrollTop: 1600,
        settling: false,
        inputInterrupt: false,
      }),
    ).toEqual({ pinned: true, releasedByGesture: false });
    expect(
      nextFeedPinState({
        wasPinned: true,
        releasedByGesture: false,
        scrollHeight: 2000,
        scrollTop: 800,
        clientHeight: 400,
        prevScrollTop: 1600,
        settling: false,
        inputInterrupt: true,
      }),
    ).toEqual({ pinned: false, releasedByGesture: true });
  });
});

describe("feedScroll user-gesture deferral", () => {
  const height = 2000;
  const client = 400;
  const max = height - client;

  it("does not re-pin into the restick band while the user gesture is still active", () => {
    const lightUpTop = height - client - 40;
    expect(
      nextFeedPinState({
        wasPinned: false,
        releasedByGesture: true,
        scrollHeight: height,
        scrollTop: height - client - 10,
        clientHeight: client,
        prevScrollTop: lightUpTop,
        settling: false,
        repinPx: FEED_REPIN_THRESHOLD_PX,
        userGestureActive: true,
      }),
    ).toEqual({ pinned: false, releasedByGesture: true });
    expect(
      scrollTopAfterFeedHeightChange({
        scrollHeight: height + 80,
        scrollTop: height - client - 10,
        clientHeight: client,
        pinned: false,
        settling: false,
        releasedByGesture: true,
        userGestureActive: true,
      }),
    ).toBeNull();
    expect(
      feedResizeScrollFollowDecision({
        scrollHeight: height + 80,
        scrollTop: height - client - 10,
        clientHeight: client,
        offsetHeight: client,
        snapshotPinned: false,
        snapshotSettling: false,
        snapshotScrollTop: height - client - 10,
        snapshotScrollHeight: height,
        releasedByGesture: true,
        userGestureActive: true,
      }),
    ).toEqual({ kind: "noop" });
  });

  it("follows to the new max after arriving at the tail plus immediate growth", () => {
    const arrived = nextFeedPinState({
      wasPinned: false,
      releasedByGesture: true,
      scrollHeight: height,
      scrollTop: max,
      clientHeight: client,
      prevScrollTop: max - 20,
      settling: false,
      userGestureActive: true,
    });
    expect(arrived).toEqual({ pinned: true, releasedByGesture: false });
    const newHeight = height + 120;
    expect(
      nextFeedPinState({
        wasPinned: arrived.pinned,
        releasedByGesture: arrived.releasedByGesture,
        scrollHeight: newHeight,
        scrollTop: max,
        clientHeight: client,
        prevScrollTop: max,
        settling: false,
        userGestureActive: true,
      }),
    ).toEqual({ pinned: true, releasedByGesture: false });
    expect(
      scrollTopAfterFeedHeightChange({
        scrollHeight: newHeight,
        scrollTop: max,
        clientHeight: client,
        pinned: true,
        settling: false,
        releasedByGesture: false,
        userGestureActive: true,
      }),
    ).toBe(newHeight - client);
    expect(
      feedResizeScrollFollowDecision({
        scrollHeight: newHeight,
        scrollTop: max,
        clientHeight: client,
        offsetHeight: client,
        snapshotPinned: true,
        snapshotSettling: false,
        snapshotScrollTop: max,
        snapshotScrollHeight: height,
        releasedByGesture: false,
        userGestureActive: true,
      }),
    ).toEqual({ kind: "follow", scrollTop: newHeight - client });
  });
});

describe("feedScroll layout contracts", () => {
  const client = 400;

  it("user submit re-pins to the new tail even when the prior pin was stale", () => {
    const next = applyUserSubmitFeedPin({ scrollHeight: 2000, clientHeight: client });
    expect(next.pinned).toBe(true);
    expect(next.settling).toBe(true);
    expect(next.scrollTop).toBe(scrollToFeedEnd(2000, client));
  });
});
