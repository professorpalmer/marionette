import { act, cleanup, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api } from "../lib/api";
import StatePane from "../components/StatePane";
import MemoryPane from "../components/MemoryPane";
import SkillsPane from "../components/SkillsPane";
import PluginsPane from "../components/PluginsPane";
import McpPane from "../components/McpPane";
import { usePolling } from "../lib/usePolling";
import { _resetActivityForTests, setActivity } from "../lib/appActivity";
import { clearSWRCache } from "../lib/useStaleWhileRevalidate";
vi.mock("../lib/api", () => ({ api: {
  memory: vi.fn().mockResolvedValue({ memory: [] }),
  memoryGraph: vi.fn().mockResolvedValue({ nodes: [], edges: [] }),
  skills: vi.fn().mockResolvedValue([]),
  rules: vi.fn().mockResolvedValue([]),
  plugins: vi.fn().mockResolvedValue({ plugins: [] }),
  mcpStart: vi.fn().mockResolvedValue({ ok: true }),
  mcp: vi.fn().mockResolvedValue({ servers: [], tools: [] }),
  mcpCatalog: vi.fn().mockResolvedValue({ catalog: {} }),
  getWikiStatus: vi.fn().mockResolvedValue({ status: "not_configured" }),
  getCodegraph: vi.fn().mockResolvedValue({ status: "none" }),
  environmentReadiness: vi.fn().mockResolvedValue({}),
} }));
// These assert the fast cadence, which applies while something is running
// (idle cadence: idlePolling.test.ts).
beforeEach(() => { vi.useFakeTimers(); vi.clearAllMocks(); localStorage.clear(); clearSWRCache(); setActivity("test", true); });
afterEach(() => { cleanup(); vi.useRealTimers(); _resetActivityForTests(); });
const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
it("disabled State retains event listeners without network reads", async () => {
  render(<StatePane artifacts={[]} networkEnabled={false} />);
  act(() => { window.dispatchEvent(new Event("harness-config-changed")); window.dispatchEvent(new Event("harness-expand-mcp")); });
  await advance(20000);
  for (const method of Object.values(api)) expect(method).not.toHaveBeenCalled();
});
it("poll recovers from rejection and respects enabled and document visibility", async () => {
  const poll = vi.fn().mockRejectedValue(new Error("offline"));
  const view = renderHook(({ enabled }) => usePolling(poll, 1000, { enabled }), { initialProps: { enabled: false } });
  await advance(3000); expect(poll).not.toHaveBeenCalled();
  view.rerender({ enabled: true }); await advance(0); await advance(1000); expect(poll).toHaveBeenCalledTimes(2);
  vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  await advance(4000); expect(poll).toHaveBeenCalledTimes(2);
  vi.restoreAllMocks();
});

it.each([
  { Pane: MemoryPane, method: "memory", interval: 15000 },
  { Pane: SkillsPane, method: "rules", interval: 5000 },
  { Pane: PluginsPane, method: "plugins", interval: 5000 },
] as const)("$method waits for the entire refresh", async ({ Pane, method, interval }) => {
  const read = vi.mocked(api[method]);
  read.mockImplementationOnce(() => new Promise(() => {}));
  render(<Pane />);
  await advance(0); await advance(interval * 4);
  expect(read).toHaveBeenCalledTimes(1);
});
it("MCP action publishes refreshed status to its parent", async () => {
  const onStatus = vi.fn();
  vi.mocked(api.mcp).mockResolvedValueOnce({ servers: [{ name: "test", running: false, tools: 0 }], tools: [] });
  render(<McpPane onStatus={onStatus} />); await advance(0);
  const fresh = { servers: [{ name: "test", running: true, tools: 2 }], tools: [{ name: "fresh" }] };
  vi.mocked(api.mcp).mockResolvedValueOnce(fresh);
  fireEvent.click(screen.getByTitle("Start")); await advance(0);
  expect(onStatus).toHaveBeenLastCalledWith(fresh);
});
it.each(["0", "1"])("State serializes MCP reads through expansion changes from %s", async (open) => {
  localStorage.setItem("pmharness.statePane.mcpOpen", open);
  type Status = Awaited<ReturnType<typeof api.mcp>>;
  let resolveOld!: (data: Status) => void;
  let resolveNew!: (data: Status) => void;
  const old = new Promise<Status>(resolve => { resolveOld = resolve; });
  const fresh = new Promise<Status>(resolve => { resolveNew = resolve; });
  vi.mocked(api.mcp).mockReturnValueOnce(old).mockReturnValueOnce(fresh);
  const view = render(<StatePane artifacts={[]} />);
  await advance(0);
  const toggle = () => fireEvent.click(screen.getByTitle(
    screen.queryByTitle("Hide MCP servers") ? "Hide MCP servers" : "Show MCP servers"));
  toggle(); await advance(0);
  toggle(); await advance(0);
  expect(api.mcp).toHaveBeenCalledTimes(1);
  // Resolve the newer response first: it cannot publish until the owner starts its next read.
  await act(async () => { resolveNew({ servers: [{ name: "fresh", running: true, tools: 0 }], tools: [] }); });
  expect(api.mcp).toHaveBeenCalledTimes(1);
  await act(async () => { resolveOld({ servers: [], tools: [] }); });
  await advance(4000);
  expect(api.mcp).toHaveBeenCalledTimes(2);
  expect(screen.getByTestId("state-card-mcp")).toHaveTextContent("1/1");
  toggle(); await advance(0);
  expect(api.mcp).toHaveBeenCalledTimes(2);
  expect(screen.getByTestId("state-card-mcp")).toHaveTextContent("1/1");
  view.rerender(<StatePane artifacts={[]} networkEnabled={false} />);
  await advance(20000); expect(api.mcp).toHaveBeenCalledTimes(2);
});
it("queues a fresh MCP read when an action lands during an older poll", async () => {
  type Status = Awaited<ReturnType<typeof api.mcp>>;
  const initial: Status = { servers: [{ name: "test", running: false, tools: 0 }], tools: [] };
  let resolveOld!: (data: Status) => void;
  const old = new Promise<Status>(resolve => { resolveOld = resolve; });
  const fresh: Status = { servers: [{ name: "test", running: true, tools: 2 }], tools: [] };
  vi.mocked(api.mcp).mockResolvedValueOnce(initial).mockReturnValueOnce(old).mockResolvedValueOnce(fresh);
  render(<StatePane artifacts={[]} />);
  await advance(0);
  await advance(4000);
  fireEvent.click(screen.getByTitle("Start"));
  await advance(0);
  expect(api.mcp).toHaveBeenCalledTimes(2);
  await act(async () => { resolveOld(initial); });
  await advance(0);
  expect(api.mcp).toHaveBeenCalledTimes(3);
  expect(screen.getByTestId("state-card-mcp")).toHaveTextContent("1/1");
});
it("Memory waits for its graph request too", async () => {
  vi.mocked(api.memoryGraph).mockImplementationOnce(() => new Promise(() => {}));
  render(<MemoryPane />); await advance(0); await advance(60000);
  expect(api.memory).toHaveBeenCalledTimes(1);
  expect(api.memoryGraph).toHaveBeenCalledTimes(1);
});
