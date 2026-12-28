import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { Profiler, useState, type ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { _resetActivityForTests, setActivity } from "../lib/appActivity";

// Polling cadences here are the fast ones, which apply while something is
// running (idle cadence: idlePolling.test.ts).
beforeEach(() => { setActivity("test", true); });
afterEach(() => { _resetActivityForTests(); });
import RightPane from "../components/RightPane";
import RightDock from "../components/RightDock";
import { api } from "../lib/api";
import { dispatchProjectSelected } from "../lib/panelTransition";
import { clearSWRCache, readSWRCache } from "../lib/useStaleWhileRevalidate";
import { JobMetadataOwner, useSharedJobMetadata } from "../lib/jobMetadataContext";
import { JobMetadataStore } from "../lib/useJobMetadata";
import { CombinedMetadataFixture } from "./metadataMigration.fixtures";
import { context } from "./jobMetadata.fixtures";
import { resetSettingsOverlay } from "../lib/settingsOverlay";

vi.mock("../lib/api", () => ({
  api: {
    getReviews: vi.fn().mockResolvedValue([]),
    swarmLive: vi.fn().mockResolvedValue({ jobs: [] }),
  },
}));

vi.mock("../components/StatePane", () => ({ default: () => <div data-testid="state-pane" /> }));
vi.mock("../components/BrowserPane", () => ({ default: () => <div /> }));
vi.mock("../components/FileTree", () => ({ default: () => <div /> }));
vi.mock("../components/SourceControl", () => ({ default: () => <div /> }));
vi.mock("../components/WorktreesPane", () => ({ default: () => <div /> }));
vi.mock("../components/SettingsShell", () => ({
  default: ({ onClose }: { onClose: () => void }) => (
    <div data-testid="settings-shell">
      <button type="button" onClick={onClose}>close-settings</button>
    </div>
  ),
}));
const terminalLife = vi.hoisted(() => ({ mounts: 0, unmounts: 0 }));
vi.mock("../components/TerminalPane", async () => {
  const { useEffect } = await import("react");
  return {
    default: () => {
      useEffect(() => {
        terminalLife.mounts += 1;
        return () => { terminalLife.unmounts += 1; };
      }, []);
      return <div data-testid="terminal-pane" />;
    },
  };
});
vi.mock("../components/CheckpointsPane", () => ({ default: () => <div /> }));
vi.mock("../components/DiffReviewPane", () => ({
  default: ({ loadError }: { loadError?: string | null }) =>
    loadError
      ? <div data-testid="reviews-load-error">{loadError}</div>
      : <div data-testid="diff-review-pane" />,
}));
vi.mock("../components/SwarmPane", () => ({ default: () => <div /> }));
vi.mock("../components/EconomicsPane", () => ({
  default: function MockEconomicsPane() {
    const [scope, setScope] = useState("repo");
    return (
      <div data-testid="economics-pane">
        <select
          aria-label="Economics ownership"
          value={scope}
          onChange={(event) => setScope(event.target.value)}
        >
          <option value="conversation">This session</option>
          <option value="repo">This repo</option>
        </select>
      </div>
    );
  },
}));
vi.mock("../components/ErrorBoundary", () => ({
  default: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

const baseProps = {
  visible: true,
  artifacts: [],
  onOpenWizard: vi.fn(),
  onCollapse: vi.fn(),
};

function CaptureMetadataStore({ capture }: { capture: (store: JobMetadataStore) => void }) {
  capture(useSharedJobMetadata().store);
  return null;
}

function OwnedActivity({ fixture, capture, children }: {
  fixture: CombinedMetadataFixture;
  capture: (store: JobMetadataStore) => void;
  children: ReactNode;
}) {
  return <JobMetadataOwner repo={fixture.target.repo} sessionId={fixture.target.session_id}>
    <CaptureMetadataStore capture={capture} />
    {children}
  </JobMetadataOwner>;
}

function expectBoundedActivity(fixture: CombinedMetadataFixture) {
  expect(api.swarmLive).not.toHaveBeenCalled();
  expect(fixture.calls.every(({ method, path }) => method === "POST" && path === "/api/jobs/metadata/pins" || method === "GET"
    && ["/api/endpoint", "/api/jobs/metadata/view", "/api/jobs/metadata", "/api/jobs/metadata/local", "/api/jobs/metadata/detail"]
      .includes(new URL(path, "http://fixture").pathname))).toBe(true);
  expect(fixture.maximumActive).toBe(1);
}

function seedBoardTabOrder(openCards: string[] = ["state", "terminal"]) {
  localStorage.setItem(
    "pmharness.tabOrder",
    JSON.stringify([
      "state", "swarm", "files", "git", "worktrees", "terminal",
      "review", "checkpoints", "browser", "settings",
    ]),
  );
  localStorage.setItem("pmharness.tabOrder.swarm2nd", "1");
  localStorage.setItem("pmharness.tabOrder.mcpMerged", "1");
  localStorage.setItem("pmharness.board.openCards", JSON.stringify(openCards));
}

function expectCardGridPlacement(label: string, gridColumn: string, gridRow: string) {
  const card = screen.getByRole("region", { name: `${label} panel` });
  const stack = card.closest(".right-pane-card-stack") as HTMLElement | null;
  expect(stack).not.toBeNull();
  expect(stack!.style.gridColumn).toBe(gridColumn);
  expect(card.style.gridRow).toBe(gridRow);
}

describe("RightPane collapse placement", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    resetSettingsOverlay();
    Element.prototype.scrollIntoView = vi.fn();
    seedBoardTabOrder();
  });

  it("renders anchored grid cards that can be reordered and closed independently", () => {
    render(<><RightDock onOpenTab={vi.fn()} onExpand={vi.fn()} onCollapse={baseProps.onCollapse} /><RightPane {...baseProps} /></>);

    const stateCard = screen.getByRole("region", { name: "State panel" });
    expect(stateCard).toHaveClass("right-pane-card");
    expect(stateCard).not.toHaveClass("right-pane-floating-card");
    expect(stateCard.style.position).toBe("");
    expectCardGridPlacement("State", "1", "1");
    const board = stateCard.closest(".right-pane-board");
    expect(board).toHaveClass("h-full", "w-full");
    expect(board?.querySelector(".right-pane-board-grid")).toContainElement(stateCard);
    const terminalCard = screen.getByRole("region", { name: "Terminal panel" });
    const stateDragHandle = screen.getByRole("button", { name: "Drag State panel" });

    fireEvent.dragStart(stateDragHandle, {
      dataTransfer: { effectAllowed: "", setData: vi.fn() },
    });
    fireEvent.drop(terminalCard, {
      dataTransfer: { getData: () => "state" },
    });

    expect(JSON.parse(localStorage.getItem("pmharness.board.openCards") || "[]")).toEqual([
      "terminal",
      "state",
    ]);
    expect(screen.getAllByRole("region").map((card) => card.getAttribute("aria-label"))).toEqual([
      "Terminal panel",
      "State panel",
    ]);

    fireEvent.click(screen.getByRole("button", { name: "Close State panel" }));
    expect(screen.queryByRole("region", { name: "State panel" })).toBeNull();
  });
});

describe("RightPane Claude-style card packing", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    Element.prototype.scrollIntoView = vi.fn();
    seedBoardTabOrder();
  });

  it("resizes the middle column against its left neighbor only", () => {
    localStorage.setItem(
      "pmharness.board.openCards",
      JSON.stringify(["files", "browser", "state"]),
    );
    localStorage.setItem(
      "pmharness.board.columns.v1",
      JSON.stringify([["files"], ["browser"], ["state"]]),
    );
    localStorage.setItem(
      "pmharness.board.cardLayouts.v1",
      JSON.stringify({
        files: { columnSpan: 4, customized: true },
        browser: { columnSpan: 4, customized: true },
        state: { columnSpan: 4, customized: true },
      }),
    );

    render(<RightPane {...baseProps} />);

    fireEvent.keyDown(screen.getByTestId("column-resize-1"), { key: "ArrowLeft" });

    expect(JSON.parse(localStorage.getItem("pmharness.board.cardLayouts.v1") || "{}")).toMatchObject({
      files: { columnSpan: 4, customized: true },
      browser: { columnSpan: 5, customized: true },
      state: { columnSpan: 3, customized: true },
    });
    expectCardGridPlacement("Files", "3", "1");
    expectCardGridPlacement("Browser", "2", "1");
    expectCardGridPlacement("State", "1", "1");
  });

  it("opens a left column when a stacked card is dropped on the new-column zone", () => {
    localStorage.setItem(
      "pmharness.board.openCards",
      JSON.stringify(["review", "swarm", "browser"]),
    );
    const onRequestMinWidth = vi.fn();
    render(<RightPane {...baseProps} onRequestMinWidth={onRequestMinWidth} />);

    const dataTransfer = { effectAllowed: "", setData: vi.fn(), getData: vi.fn(() => "browser") };
    fireEvent.dragStart(screen.getByRole("button", { name: "Drag Browser panel" }), { dataTransfer });
    fireEvent.drop(screen.getByRole("region", { name: "Drop to open a column" }), { dataTransfer });

    expectCardGridPlacement("Review", "2", "1");
    expectCardGridPlacement("Jobs", "2", "2");
    expectCardGridPlacement("Browser", "1", "1");
    expect(onRequestMinWidth).toHaveBeenCalledWith(420);
    expect(JSON.parse(localStorage.getItem("pmharness.board.columns.v1") || "[]")).toEqual([
      ["review", "swarm"],
      ["browser"],
    ]);
  });

  it("keeps stacked column pairs on independent height splits", () => {
    localStorage.setItem(
      "pmharness.board.openCards",
      JSON.stringify(["terminal", "swarm", "state", "review"]),
    );
    localStorage.setItem(
      "pmharness.board.columns.v1",
      JSON.stringify([["terminal", "swarm"], ["state", "review"]]),
    );
    localStorage.setItem(
      "pmharness.board.stackSplits.v1",
      JSON.stringify({ "terminal|swarm": 0.2, "state|review": 0.5 }),
    );

    render(<RightPane {...baseProps} />);

    const handles = screen.getAllByRole("separator", { name: "Resize stacked panel height" });
    expect(handles).toHaveLength(2);
    fireEvent.keyDown(handles[0], { key: "ArrowUp" });

    const terminalStack = screen.getByRole("region", { name: "Terminal panel" }).closest(".right-pane-card-stack") as HTMLElement;
    const stateStack = screen.getByRole("region", { name: "State panel" }).closest(".right-pane-card-stack") as HTMLElement;
    expect(terminalStack.style.gridTemplateRows).toBe("minmax(0, 15fr) minmax(0, 85fr)");
    expect(stateStack.style.gridTemplateRows).toBe("minmax(0, 50fr) minmax(0, 50fr)");
  });
});

describe("RightPane keeps TerminalPane mounted across tab switches", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    Element.prototype.scrollIntoView = vi.fn();
    localStorage.setItem(
      "pmharness.tabOrder",
      JSON.stringify([
        "state", "swarm", "files", "git", "worktrees", "terminal",
        "review", "checkpoints", "browser", "settings",
      ]),
    );
    localStorage.setItem("pmharness.tabOrder.swarm2nd", "1");
    localStorage.setItem("pmharness.tabOrder.mcpMerged", "1");
    localStorage.setItem(
      "pmharness.splitState",
      JSON.stringify({
        isSplit: false,
        primaryTab: "terminal",
        secondaryTab: "files",
        direction: "horizontal",
        percent: 50,
      }),
    );
  });

  it("closing and reopening the Terminal card never remounts the shell", () => {
    terminalLife.mounts = 0;
    terminalLife.unmounts = 0;
    const { rerender } = render(<RightPane {...baseProps} />);
    expect(within(screen.getByRole("region", { name: "Terminal panel" })).getByTestId("terminal-pane")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Close Terminal panel" }));
    expect(screen.queryByRole("region", { name: "Terminal panel" })).toBeNull();
    rerender(<RightPane {...baseProps} initialTab="terminal" />);
    expect(within(screen.getByRole("region", { name: "Terminal panel" })).getByTestId("terminal-pane")).toBeTruthy();
    // One TerminalPane (one PTY) for the dock's lifetime: an unmount would
    // have posted /api/terminal/kill and a remount a fresh shell.
    expect(terminalLife.unmounts).toBe(0);
    expect(terminalLife.mounts).toBe(1);
    expect(screen.getAllByTestId("terminal-pane")).toHaveLength(1);
  });
});

describe("RightPane reviews-load failure honesty", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    Element.prototype.scrollIntoView = vi.fn();
    localStorage.setItem(
      "pmharness.tabOrder",
      JSON.stringify([
        "state", "swarm", "files", "git", "worktrees", "terminal",
        "review", "checkpoints", "browser", "settings",
      ]),
    );
    localStorage.setItem("pmharness.tabOrder.swarm2nd", "1");
    localStorage.setItem("pmharness.tabOrder.mcpMerged", "1");
    // Review is optional by default — enable so DiffReviewPane mounts.
    localStorage.setItem(
      "pmharness.rightPane.visibleTabs.v1",
      JSON.stringify({ worktrees: false, review: true, checkpoints: false }),
    );
    localStorage.setItem(
      "pmharness.splitState",
      JSON.stringify({
        isSplit: false,
        primaryTab: "review",
        secondaryTab: "files",
        direction: "horizontal",
        percent: 50,
      }),
    );
  });

  it("surfaces loadError on DiffReviewPane when getReviews fails", async () => {
    vi.mocked(api.getReviews).mockRejectedValue(new Error("network"));
    vi.mocked(api.swarmLive).mockResolvedValue({ jobs: [] } as never);
    const errSpy = vi.spyOn(console, "error").mockImplementation(() => {});

    render(<RightPane {...baseProps} />);

    expect(screen.getByRole("region", { name: "Review panel" })).toBeInTheDocument();

    await waitFor(() => {
      expect(screen.getByTestId("reviews-load-error")).toHaveTextContent(
        /Couldn't load pending reviews/i,
      );
    });
    errSpy.mockRestore();
  });
});

describe("RightPane add-panel menu", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    Element.prototype.scrollIntoView = vi.fn();
    localStorage.setItem("pmharness.tabOrder.swarm2nd", "1");
    localStorage.setItem("pmharness.tabOrder.mcpMerged", "1");
  });

  it("adds a closed panel from the menu without an optional-panels gate", () => {
    const onOpenTab = (tab: string) => {
      window.dispatchEvent(new CustomEvent("harness-focus-tab", { detail: tab }));
    };
    render(<><RightDock onOpenTab={onOpenTab} onExpand={vi.fn()} onCollapse={baseProps.onCollapse} /><RightPane {...baseProps} /></>);

    expect(screen.queryByRole("region", { name: "Worktrees panel" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Add panel" }));
    expect(screen.getByRole("menu", { name: "Add panel" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "Economics" })).toBeInTheDocument();
    expect(screen.queryByText("Optional panels")).toBeNull();
    expect(screen.queryByRole("checkbox", { name: "Worktrees" })).toBeNull();

    fireEvent.click(screen.getByRole("menuitem", { name: "Worktrees" }));
    expect(screen.getByRole("region", { name: "Worktrees panel" })).toBeInTheDocument();
  });
});

describe("RightPane and RightDock polling ownership", () => {
  let fixture: CombinedMetadataFixture;
  let store: JobMetadataStore;
  const capture = (value: JobMetadataStore) => { store = value; };
  beforeEach(() => {
    vi.useFakeTimers();
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    clearSWRCache();
    resetSettingsOverlay();
    dispatchProjectSelected("");
    seedBoardTabOrder(["review", "swarm"]);
    localStorage.setItem("marionette.jobScope.v1", "repo");
    vi.mocked(api.getReviews).mockResolvedValue([]);
    fixture = new CombinedMetadataFixture();
    fixture.total = 1;
    fixture.installIPC();
    vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  });
  afterEach(() => {
    cleanup();
    store?.dispose();
    vi.useRealTimers();
    vi.restoreAllMocks();
    Reflect.deleteProperty(window, "harnessIPC");
  });
  const tick = (ms = 0) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  const dock = <RightDock panelsOpen={false} onOpenTab={vi.fn()} onExpand={vi.fn()} onCollapse={vi.fn()} />;
  const owned = (children: ReactNode) => <OwnedActivity fixture={fixture} capture={capture}>{children}</OwnedActivity>;

  it("stops new metadata requests while document-hidden and after owner disposal", async () => {
    const mounted = render(owned(<>{dock}<RightPane {...baseProps} /></>));
    await tick(8000);
    const before = fixture.calls.length;
    vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    act(() => document.dispatchEvent(new Event("visibilitychange")));
    await tick(10000);
    expect(fixture.calls).toHaveLength(before);
    vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    act(() => document.dispatchEvent(new Event("visibilitychange")));
    await tick();
    expect(fixture.calls).toHaveLength(before + 1);
    mounted.unmount();
    const stopped = fixture.calls.length;
    await tick(10000);
    expect(fixture.calls).toHaveLength(stopped);
    expectBoundedActivity(fixture);
  });

  for (const surface of ["pane", "dock"]) {
    for (const change of ["session", "repo"]) {
      it(`${surface} rejects late ${change} responses before cache and badge writes`, async () => {
        let rejectReviews: (reason: Error) => void = () => {};
        vi.mocked(api.getReviews).mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectReviews = reject; }));
        const content = surface === "pane" ? <RightPane {...baseProps} /> : dock;
        const mounted = render(owned(content));
        await tick();
        fixture.holdNext = true;
        await tick(2000);
        expect(fixture.nextRelease).not.toBeNull();
        const oldEpoch = store.getSnapshot().contextEpoch;
        const switchTarget = (session: string, repo: string) => {
          act(() => {
            fixture.switchTarget(session, repo);
            window.dispatchEvent(change === "repo"
              ? new CustomEvent("harness-project-selected", { detail: repo })
              : new CustomEvent("harness-session-changed", { detail: { sessionId: session } }));
          });
          mounted.rerender(owned(content));
        };
        switchTarget(change === "session" ? "next" : context.session_id, change === "repo" ? "/next" : context.repo);
        await tick();
        switchTarget(context.session_id, context.repo);
        await tick();
        expect(api.getReviews).toHaveBeenCalledTimes(3);
        expect(store.getSnapshot().contextEpoch).toBeGreaterThan(oldEpoch);
        await act(async () => {
          fixture.nextRelease?.();
          rejectReviews(new Error("obsolete failure"));
        });
        expect(screen.queryByTestId("reviews-load-error")).toBeNull();
        expect(readSWRCache(`swarm:${context.repo}`)).toBeUndefined();
        expect(readSWRCache("swarm:/next")).toBeUndefined();
        await tick(4000);
        expect(screen.getByTitle(/At least .*active jobs; coverage incomplete/)).toBeInTheDocument();
        expectBoundedActivity(fixture);
      });
    }
  }
});

it("absorbs shell-edge growth in the leftmost column and keeps mounted card state", () => {
  localStorage.clear();
  seedBoardTabOrder(["state", "economics"]);
  localStorage.setItem("pmharness.board.columns.v1", '[["state"],["economics"]]');
  const layouts = '{"state":{"columnSpan":7,"customized":true},"economics":{"columnSpan":5,"customized":true}}';
  localStorage.setItem("pmharness.board.cardLayouts.v1", layouts);
  let notifyResize = () => {};
  const rectSpy = vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 700, 600));
  vi.stubGlobal("ResizeObserver", class {
    constructor(callback: () => void) { notifyResize = callback; }
    observe() {}
    disconnect() {}
  });
  try {
    const view = render(<RightPane {...baseProps} />);
    const card = screen.getByRole("region", { name: "Economics panel" });
    fireEvent.change(screen.getByRole("combobox", { name: "Economics ownership" }), { target: { value: "conversation" } });
    card.scrollTop = 37;
    rectSpy.mockReturnValue(new DOMRect(0, 0, 900, 600));
    act(() => notifyResize());
    view.rerender(<RightPane {...baseProps} visible={false} />);
    const resized = JSON.parse(localStorage.getItem("pmharness.board.cardLayouts.v1") || "{}");
    expect(resized.state.columnSpan / 12 * 900).toBeCloseTo(7 / 12 * 700);
    expect(resized.economics.columnSpan / 12 * 900).toBeCloseTo(900 - 7 / 12 * 700);
    view.rerender(<RightPane {...baseProps} visible />);
    expect(screen.getByRole("region", { name: "Economics panel" })).toBe(card);
    expect(card.scrollTop).toBe(37);
    expect(screen.getByRole("combobox", { name: "Economics ownership" })).toHaveValue("conversation");
    rectSpy.mockReturnValue(new DOMRect(0, 0, 700, 600));
    act(() => notifyResize());
    view.unmount();
    const restored = JSON.parse(localStorage.getItem("pmharness.board.cardLayouts.v1") || "{}");
    expect(restored.state.columnSpan).toBeCloseTo(7);
    expect(restored.economics.columnSpan).toBeCloseTo(5);
  } finally {
    rectSpy.mockRestore();
    vi.unstubAllGlobals();
  }
});

describe("RightPane pointer resize scheduling", () => {
  const captureMethods = ["setPointerCapture", "hasPointerCapture", "releasePointerCapture"];
  const originalCapture = captureMethods.map(name => Object.getOwnPropertyDescriptor(Element.prototype, name));
  beforeEach(() => {
    localStorage.clear();
    resetSettingsOverlay();
    seedBoardTabOrder();
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 1200, 600));
    vi.stubGlobal("PointerEvent", class extends MouseEvent {
      readonly pointerId: number;
      constructor(type: string, init: PointerEventInit = {}) {
        super(type, init);
        this.pointerId = init.pointerId ?? 1;
      }
    });
    let captured = false;
    Object.defineProperty(Element.prototype, "setPointerCapture", { configurable: true, value: () => { captured = true; } });
    Object.defineProperty(Element.prototype, "hasPointerCapture", { configurable: true, value: () => captured });
    Object.defineProperty(Element.prototype, "releasePointerCapture", { configurable: true, value: () => { captured = false; } });
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    captureMethods.forEach((name, index) => {
      const original = originalCapture[index];
      if (original) Object.defineProperty(Element.prototype, name, original);
      else Reflect.deleteProperty(Element.prototype, name);
    });
  });

  for (const axis of ["column", "row"]) {
    it(`measures ${axis} event bursts`, () => {
      if (axis === "column") localStorage.setItem("pmharness.board.columns.v1", '[["state"],["terminal"]]');
      const frames = new Map<number, FrameRequestCallback>();
      let frameId = 0;
      vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => { frames.set(++frameId, callback); return frameId; });
      vi.stubGlobal("cancelAnimationFrame", (id: number) => frames.delete(id));
      const frame = () => act(() => { const batch = [...frames.values()]; frames.clear(); batch.forEach(callback => callback(0)); });
      let commits = 0;
      render(<Profiler id="resize" onRender={() => { commits += 1; }}><RightPane {...baseProps} /></Profiler>);
      const handle = screen.getByRole("separator", { name: axis === "column" ? "Resize tool columns" : "Resize stacked panel height" });
      const writes = vi.spyOn(Storage.prototype, "setItem");
      commits = 0;
      fireEvent.pointerDown(handle, { button: 0, clientX: 600, clientY: 300 });
      // Separate events, ten frames; every coordinate reaches the same clamp.
      for (let burst = 0; burst < 10; burst += 1) {
        for (let index = 0; index < 24; index += 1) fireEvent.pointerMove(handle, { clientX: -1000 - index, clientY: 2000 + index });
        frame();
      }
      const during = { writes: writes.mock.calls.length, commits };
      fireEvent.pointerUp(handle, { clientX: 500, clientY: 420 });
      process.stdout.write(JSON.stringify({ axis, events: 240, frames: 10, during, total: { writes: writes.mock.calls.length, commits } }) + "\n");
      expect(during).toEqual({ writes: 0, commits: 1 });
      expect(writes).toHaveBeenCalledTimes(1);
      expect(commits).toBe(2);
      expect(frames.size).toBe(0);
      if (axis === "column") {
        expect(JSON.parse(localStorage.getItem("pmharness.board.cardLayouts.v1") || "{}").state.columnSpan).toBe(7);
      } else {
        expect(JSON.parse(localStorage.getItem("pmharness.board.stackFractions.v2") || "{}")["state|terminal"][0]).toBeCloseTo(0.7);
      }
    });
  }
  for (const axis of ["column", "row"]) {
    for (const completion of ["pointerup", "pointercancel", "lostpointercapture", "unmount"]) {
    }
  }

});
