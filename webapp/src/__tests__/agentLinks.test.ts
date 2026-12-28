import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { parseFileHref, classifyActionGoal, classifyTranscriptHref, commandMarkdownHref, fileMarkdownHref, autolinkAgentText, openAgentLink, openAgentCommand, openAgentImage, openAgentWorkspace } from "../lib/agentLinks";
import { getProcessSelection, selectProcess } from "../lib/processes";
import {
  registerAgentCommandSession,
  _resetAgentCommandIndexForTests,
} from "../lib/agentCommandIndex";

describe("agentLinks detection", () => {

  it("classifies action goals by kind", () => {
    expect(classifyActionGoal("read_file", "a/b.ts")).toEqual({
      linkKind: "file",
      value: "a/b.ts",
    });
    expect(classifyActionGoal("web_fetch", "https://x.com")).toEqual({
      linkKind: "url",
      value: "https://x.com",
    });
    expect(classifyActionGoal("run_command", "pytest -q")).toEqual({
      linkKind: "command",
      value: "pytest -q",
    });
    expect(classifyActionGoal("run_ipython", "df.head()")).toEqual({
      linkKind: "command",
      value: "df.head()",
    });
    expect(classifyActionGoal("view_image", "uploads/shot.png")).toEqual({
      linkKind: "image",
      value: "uploads/shot.png",
    });
    expect(classifyActionGoal("open_project", "C:\\Users\\me\\proj")).toEqual({
      linkKind: "workspace",
      value: "C:\\Users\\me\\proj",
    });
    expect(classifyActionGoal(
      "run_implement",
      "Prefer C:\\Users\\pwall\\.marionette\\marionette over parent",
    ).linkKind).toBe("none");
    expect(classifyActionGoal(
      "run_parallel",
      "audit harness/send_loop_dispatch.py mode=analysis",
    ).linkKind).toBe("none");
    expect(classifyActionGoal("run_swarm", "audit composer terminal ownership").linkKind).toBe("none");
    expect(classifyActionGoal("route_task", "implement the terminal rail fix").linkKind).toBe("none");
    expect(classifyActionGoal(
      "search_codegraph",
      "custom OpenAI-compatible provider API base URL model configuration settings",
    ).linkKind).toBe("none");
    expect(classifyActionGoal("search_files", "base_url|api_base").linkKind).toBe("none");
    expect(classifyActionGoal("query_wiki", "terminal process list").linkKind).toBe("none");
    expect(classifyActionGoal("custom_tool", "npm.cmd").linkKind).toBe("none");
    expect(classifyActionGoal("custom_tool", "git status").linkKind).toBe("none");
    expect(classifyActionGoal("custom_tool", "webapp/src/App.tsx").linkKind).toBe("file");
  });
});

describe("autolinkAgentText", () => {
  it("wraps bare urls and paths outside fences", () => {
    const src = "See https://example.com/docs and webapp/src/App.tsx please.";
    const out = autolinkAgentText(src);
    expect(out).toContain("[https://example.com/docs](https://example.com/docs)");
    expect(out).toContain("[`webapp/src/App.tsx`](webapp/src/App.tsx)");
  });
});

describe("classifyTranscriptHref", () => {

  it("lights a command href only after a live session is registered", () => {
    _resetAgentCommandIndexForTests();
    expect(classifyTranscriptHref("git pull")).toBe("none");
    expect(classifyTranscriptHref(commandMarkdownHref("card-9"))).toBe("none");
    registerAgentCommandSession({ id: "card-9", command: "git pull", output: "ok\n" });
    expect(classifyTranscriptHref("git pull")).toBe("command");
    expect(classifyTranscriptHref("$ git pull")).toBe("command");
    expect(classifyTranscriptHref(commandMarkdownHref("card-9"))).toBe("command");
    expect(classifyTranscriptHref(fileMarkdownHref("webapp/src/App.tsx"))).toBe("file");
    _resetAgentCommandIndexForTests();
  });
});

describe("openAgentLink events", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    selectProcess(null);
    _resetAgentCommandIndexForTests();
  });

  afterEach(() => {
    selectProcess(null);
    _resetAgentCommandIndexForTests();
  });

  it("opens the Processes pane on default command click", () => {
    const spy = vi.spyOn(window, "dispatchEvent");
    openAgentCommand("pytest -q", { id: "card-1", output: "ok\n", run: false });
    const focus = spy.mock.calls
      .map((c) => c[0] as CustomEvent)
      .filter((e) => e.type === "harness-focus-tab")
      .map((e) => e.detail);
    expect(focus).toEqual(["processes"]);
    expect(spy.mock.calls.map((c) => (c[0] as CustomEvent).type)).not.toContain("harness-run-command");
    expect(getProcessSelection()).toEqual({
      id: "card-1",
      command: "pytest -q",
      output: "ok\n",
    });
  });

  it("openAgentLink routes url vs file and ignores dead command/file hrefs", () => {
    const spy = vi.spyOn(window, "dispatchEvent");
    const prevent = vi.fn();
    openAgentLink("https://x.com", { preventDefault: prevent });
    expect(prevent).toHaveBeenCalled();
    openAgentLink("foo/bar.ts", { preventDefault: prevent });
    openAgentLink("npm.cmd", { preventDefault: prevent });
    openAgentLink("backend.py", { preventDefault: prevent });
    openAgentLink("Starting the job", { preventDefault: prevent });
    const types = spy.mock.calls.map((c) => (c[0] as CustomEvent).type);
    expect(types).toContain("harness-open-url");
    expect(types).toContain("harness-open-file");
    expect(getProcessSelection()).toBeNull();
    expect(types).not.toContain("harness-run-command");
  });

  it("dispatches lightbox event for images", () => {
    const spy = vi.spyOn(window, "dispatchEvent");
    openAgentImage("https://cdn.example.com/a.png");
    openAgentImage("uploads/shot.png");
    const events = spy.mock.calls
      .map((c) => c[0] as CustomEvent)
      .filter((e) => e.type === "harness-open-image");
    expect(events).toHaveLength(2);
    expect(events[0]?.detail).toEqual({
      path: "https://cdn.example.com/a.png",
      url: "https://cdn.example.com/a.png",
    });
    expect(events[1]?.detail).toEqual({
      path: "uploads/shot.png",
      url: undefined,
    });
  });

  it("dispatches workspace open event", () => {
    const spy = vi.spyOn(window, "dispatchEvent");
    openAgentWorkspace("C:\\Users\\me\\proj");
    const ev = spy.mock.calls
      .map((c) => c[0] as CustomEvent)
      .find((e) => e.type === "harness-open-workspace");
    expect(ev?.detail).toEqual({ path: "C:\\Users\\me\\proj" });
  });

  it("Cmd/middle-click opens the system browser instead of the in-app pane", () => {
    const openExternal = vi.fn();
    const prev = (window as any).harnessIPC;
    (window as any).harnessIPC = { openExternal };
    const spy = vi.spyOn(window, "dispatchEvent");
    openAgentLink("https://example.com/cmd", { preventDefault: vi.fn(), metaKey: true });
    openAgentLink("https://example.com/mid", { preventDefault: vi.fn(), button: 1 });
    const types = spy.mock.calls.map((c) => (c[0] as CustomEvent).type);
    expect(types).not.toContain("harness-open-url");
    expect(openExternal).toHaveBeenCalledWith("https://example.com/cmd");
    expect(openExternal).toHaveBeenCalledWith("https://example.com/mid");
    if (prev === undefined) delete (window as any).harnessIPC;
    else (window as any).harnessIPC = prev;
  });
});

it('decodes local file URLs exactly once and rejects remote hosts', () => {
  expect(parseFileHref('file:///tmp/space%20%2520.txt:12:3')).toEqual({ path: '/tmp/space %20.txt', line: 12, col: 3 });
  expect(parseFileHref('file://localhost/tmp/a%23b.txt')?.path).toBe('/tmp/a#b.txt');
  expect(parseFileHref('/tmp/literal%20.txt')?.path).toBe('/tmp/literal%20.txt');
  expect(parseFileHref('file://server/share/a.txt')).toBeNull();
  expect(parseFileHref('file:///tmp/%00.txt')).toBeNull();
});
