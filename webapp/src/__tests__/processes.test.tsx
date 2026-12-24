import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const transport = vi.hoisted(() => ({
  getJSON: vi.fn(),
  getJSONSoft: vi.fn(),
  postJSON: vi.fn(),
}));

vi.mock("../lib/transport", async () => {
  const actual = await vi.importActual<typeof import("../lib/transport")>("../lib/transport");
  return { ...actual, ...transport };
});

import ProcessesPane from "../components/ProcessesPane";
import ProcessesChip from "../components/conversation/ProcessesChip";
import {
  formatElapsed,
  getProcessSelection,
  joinOutput,
  matchProcess,
  openProcess,
  plainOutput,
  processStatus,
  selectProcess,
  type ProcessRow,
} from "../lib/processes";

function row(over: Partial<ProcessRow> = {}): ProcessRow {
  return {
    job_id: "local-cmd-1",
    session_id: "s1",
    action_id: "call_1",
    command: "npm test",
    cwd: "/repo",
    mode: "foreground",
    state: "running",
    running: true,
    exit_code: null,
    started_at: Date.now() / 1000 - 5,
    finished_at: null,
    elapsed_s: 5,
    can_background: true,
    can_stop: false,
    ...over,
  };
}

describe("process helpers", () => {
  it("matches a job id, a card action id and a scoped positional id", () => {
    const rows = [row(), row({ job_id: "local-cmd-2", action_id: "s1/u3/run_command:4" })];
    expect(matchProcess(rows, "local-cmd-1")?.job_id).toBe("local-cmd-1");
    expect(matchProcess(rows, "call_1")?.job_id).toBe("local-cmd-1");
    expect(matchProcess(rows, "run_command:4")?.job_id).toBe("local-cmd-2");
    expect(matchProcess(rows, "nope")).toBeNull();
  });

  it("formats elapsed time", () => {
    expect(formatElapsed(4.9)).toBe("4s");
    expect(formatElapsed(125)).toBe("2m 05s");
    expect(formatElapsed(3720)).toBe("1h 02m");
  });

  it("gives each state a label, not color alone", () => {
    expect(processStatus(row())).toEqual({ label: "Running", tone: "running" });
    expect(processStatus(row({ mode: "background" })).label).toBe("Running in background");
    expect(processStatus(row({ state: "completed", exit_code: 0 }))).toEqual({ label: "Exit 0", tone: "good" });
    expect(processStatus(row({ state: "failed", exit_code: 2 })).label).toBe("Failed · exit 2");
    expect(processStatus(row({ state: "cancelled" })).label).toBe("Stopped");
  });

  it("strips color codes and keeps the last carriage-return write", () => {
    expect(plainOutput("\x1b[32mok\x1b[0m\r\n")).toBe("ok\n");
    expect(plainOutput("10%\r50%\r100%\ndone")).toBe("100%\ndone");
  });

  it("appends reads and restarts on a gap", () => {
    expect(joinOutput("a\n", { text: "b\n", gap: false })).toBe("a\nb\n");
    expect(joinOutput("a\n", { text: "tail\n", gap: true })).toBe("tail\n");
  });
});

describe("ProcessesPane", () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    transport.getJSON.mockReset();
    transport.getJSONSoft.mockReset();
    transport.postJSON.mockReset();
    selectProcess(null);
  });
  afterEach(() => {
    vi.useRealTimers();
    selectProcess(null);
  });

  it("lists running and recent commands with state and elapsed time", async () => {
    transport.getJSON.mockResolvedValue({
      processes: [
        row(),
        row({ job_id: "local-cmd-0", action_id: "call_0", command: "ls", state: "completed", running: false, exit_code: 0, elapsed_s: 0.2, can_background: false }),
      ],
    });
    render(<ProcessesPane sessionId="s1" />);
    expect(await screen.findAllByTestId("process-row")).toHaveLength(1);
    fireEvent.click(screen.getByTestId("process-finished"));
    const items = screen.getAllByTestId("process-row");
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent("Running npm test");
    expect(items[0]).toHaveAttribute("title", "npm test");
    expect(items[0]).toHaveTextContent("Running");
    expect(items[1]).toHaveTextContent("Exit 0");
    expect(transport.getJSON).toHaveBeenCalledWith("/api/processes?session_id=s1");
  });

  it("puts running commands on top and the others under one closed row", async () => {
    const done = (id: string, command: string, state: ProcessRow["state"]) =>
      row({ job_id: id, action_id: id, command, state, running: false, exit_code: state === "completed" ? 0 : 1 });
    transport.getJSON.mockResolvedValue({
      processes: [
        done("a", "ls src", "completed"),
        done("b", "cat a.txt", "failed"),
        row({ job_id: "c", command: "rg -n foo src | head", note: "Find foo in src" }),
        done("d", "git push", "timeout"),
        done("e", "ls out", "truncated"),
        done("f", "ls lib", "cancelled"),
      ],
    });
    transport.getJSONSoft.mockResolvedValue(null);
    render(<ProcessesPane sessionId="s1" />);
    const finished = await screen.findByTestId("process-finished");
    expect(finished).toHaveAttribute("aria-expanded", "false");
    expect(finished).toHaveTextContent(/^Finished 5\s*3 failed$/);
    expect(screen.getAllByTestId("process-row").map((r) => r.title)).toEqual(["rg -n foo src | head"]);
    expect(screen.getByTestId("process-row")).toHaveTextContent("Find foo in src");
    expect(screen.getByTestId("process-row").querySelector(".font-mono")).toBeNull();

    fireEvent.click(finished);
    expect(finished).toHaveAttribute("aria-expanded", "true");
    expect(screen.getAllByTestId("process-row").map((r) => r.title))
      .toEqual(["rg -n foo src | head", "ls src", "cat a.txt", "git push", "ls out", "ls lib"]);

    // A look at one command and back keeps the row open.
    fireEvent.click(screen.getByTitle("ls src"));
    expect(getProcessSelection()).toEqual({ id: "a", command: "ls src" });
    fireEvent.click(await screen.findByRole("button", { name: /All processes/ }));
    expect(screen.getByTestId("process-finished")).toHaveAttribute("aria-expanded", "true");
  });

  it("shows no failed count when each finished command did its work", async () => {
    transport.getJSON.mockResolvedValue({ processes: [row({ state: "completed", running: false, exit_code: 0 })] });
    render(<ProcessesPane sessionId="s1" />);
    expect((await screen.findByTestId("process-finished")).textContent).toBe("Finished 1");
    expect(screen.queryAllByTestId("process-row")).toHaveLength(0);
  });

  it("shows the title of the open command, and the whole command after a click", async () => {
    const command = "cd /repo && rg -n foo src | head -20";
    transport.getJSON.mockResolvedValue({ processes: [row({ command, note: "Find foo in src" })] });
    transport.getJSONSoft.mockResolvedValue({ ...row({ command, note: "Find foo in src" }), text: "x\n", offset: 0, next: 2, gap: false });
    act(() => openProcess({ id: "local-cmd-1", command }));
    render(<ProcessesPane sessionId="s1" />);
    await waitFor(() => expect(screen.getByTestId("process-title")).toHaveTextContent("Find foo in src"));
    const raw = screen.getByTestId("process-command");
    expect(raw.textContent).toBe(command);
    expect(raw).toHaveAttribute("aria-expanded", "false");
    expect(raw).toHaveClass("truncate", "text-faint");
    fireEvent.click(raw);
    expect(raw).toHaveAttribute("aria-expanded", "true");
    expect(raw).not.toHaveClass("truncate");
  });

  it("opens a card click on the live output, never a blank pane", async () => {
    // Regression: a click on a running command opened an empty xterm.
    transport.getJSON.mockResolvedValue({ processes: [row()] });
    transport.getJSONSoft
      .mockResolvedValueOnce({ ...row(), text: "building...\n", offset: 0, next: 12, gap: false })
      .mockResolvedValue({ ...row(), text: "step 2\n", offset: 12, next: 19, gap: false });
    act(() => openProcess({ id: "call_1", command: "npm test" }));
    render(<ProcessesPane sessionId="s1" />);
    const out = await screen.findByTestId("process-output");
    await waitFor(() => expect(out).toHaveTextContent("building..."));
    expect(screen.getByTestId("process-status")).toHaveTextContent("Running");
    expect(screen.getByTestId("process-elapsed")).toHaveTextContent(/\ds/);
    // The live tail asks only for text after what it holds.
    await act(async () => { vi.advanceTimersByTime(600); });
    await waitFor(() => expect(out).toHaveTextContent("step 2"));
    expect(transport.getJSONSoft).toHaveBeenCalledWith("/api/processes/output?job_id=local-cmd-1&since=12");
  });

  it("shows exit code and stops polling when the command ends", async () => {
    const done = row({ state: "failed", running: false, exit_code: 3, finished_at: Date.now() / 1000, can_background: false });
    transport.getJSON.mockResolvedValue({ processes: [done] });
    transport.getJSONSoft.mockResolvedValue({ ...done, text: "boom\n", offset: 0, next: 5, gap: false });
    act(() => openProcess({ id: "local-cmd-1", command: "npm test" }));
    render(<ProcessesPane sessionId="s1" />);
    await waitFor(() => expect(screen.getByTestId("process-status")).toHaveTextContent("Failed · exit 3"));
    // The list knows the state before the first read of the output comes.
    await waitFor(() => expect(screen.getByTestId("process-output")).toHaveTextContent("boom"));
    const calls = transport.getJSONSoft.mock.calls.length;
    await act(async () => { vi.advanceTimersByTime(3000); });
    expect(transport.getJSONSoft.mock.calls.length).toBe(calls);
    expect(screen.queryByRole("button", { name: /Run in background/ })).toBeNull();
  });

  it("moves a running foreground command to the background", async () => {
    transport.getJSON.mockResolvedValue({ processes: [row()] });
    transport.getJSONSoft.mockResolvedValue({ ...row(), text: "x\n", offset: 0, next: 2, gap: false });
    transport.postJSON.mockResolvedValue({ ok: true });
    act(() => openProcess({ id: "local-cmd-1", command: "npm test" }));
    render(<ProcessesPane sessionId="s1" />);
    const button = await screen.findByRole("button", { name: /Run in background/ });
    fireEvent.click(button);
    await waitFor(() => expect(transport.postJSON).toHaveBeenCalledWith("/api/processes/background", { job_id: "local-cmd-1" }, { failureKind: "lookup" }));
  });

  it("shows a refused move as a notice, not the raw code", async () => {
    // Regression: the command ended between two polls; the 409 showed "not_movable".
    transport.getJSON.mockResolvedValue({ processes: [row()] });
    transport.getJSONSoft.mockResolvedValue({ ...row(), text: "x\n", offset: 0, next: 2, gap: false });
    transport.postJSON.mockRejectedValue(Object.assign(new Error("not_movable"), { status: 409, body: { error: "not_movable" } }));
    act(() => openProcess({ id: "local-cmd-1", command: "npm test" }));
    render(<ProcessesPane sessionId="s1" />);
    fireEvent.click(await screen.findByRole("button", { name: /Run in background/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("no longer a running foreground command");
  });

  it("does not show the command of another chat after a chat switch", async () => {
    // Regression: the selection was global, so chat B showed chat A's command.
    transport.getJSON.mockImplementation((path: string) =>
      Promise.resolve({ processes: path.endsWith("s1") ? [row()] : [row({ job_id: "local-cmd-9", session_id: "s2", action_id: "call_9", command: "ls -la" })] }));
    transport.getJSONSoft.mockResolvedValue({ ...row(), text: "x\n", offset: 0, next: 2, gap: false });
    act(() => openProcess({ id: "local-cmd-1", command: "npm test" }));
    const view = render(<ProcessesPane sessionId="s1" />);
    expect(await screen.findByTestId("process-detail")).toBeInTheDocument();
    view.rerender(<ProcessesPane sessionId="s2" />);
    expect(await screen.findByTestId("process-list")).toHaveTextContent("Running ls -la");
    expect(screen.queryByTestId("process-detail")).toBeNull();
    view.rerender(<ProcessesPane sessionId="s1" />);
    expect(await screen.findByTestId("process-detail")).toBeInTheDocument();
  });

  it("drops a late list reply of the chat before a switch", async () => {
    let lateResolve: (v: unknown) => void = () => {};
    transport.getJSON.mockImplementation((path: string) =>
      path.endsWith("s1")
        ? new Promise((resolve) => { lateResolve = resolve; })
        : Promise.resolve({ processes: [row({ job_id: "local-cmd-9", session_id: "s2", command: "ls -la" })] }));
    const view = render(<ProcessesPane sessionId="s1" />);
    view.rerender(<ProcessesPane sessionId="s2" />);
    expect(await screen.findByTestId("process-list")).toHaveTextContent("Running ls -la");
    await act(async () => { lateResolve({ processes: [row()] }); });
    expect(screen.getByTestId("process-list")).toHaveTextContent("Running ls -la");
    expect(screen.getByTestId("process-list")).not.toHaveTextContent("Running npm test");
  });

  it("falls back to the transcript output when the backend has no record", async () => {
    transport.getJSON.mockResolvedValue({ processes: [] });
    act(() => openProcess({ id: "card-old", command: "git pull", output: "Already up to date.\n" }));
    render(<ProcessesPane sessionId="s1" />);
    await waitFor(() => expect(screen.getByTestId("process-output")).toHaveTextContent("Already up to date."));
    expect(screen.getByTestId("process-facts")).toHaveTextContent("No live record");
    expect(transport.getJSONSoft).not.toHaveBeenCalled();
  });

  it("goes back to the list", async () => {
    transport.getJSON.mockResolvedValue({ processes: [row()] });
    transport.getJSONSoft.mockResolvedValue({ ...row(), text: "", offset: 0, next: 0, gap: false });
    act(() => openProcess({ id: "local-cmd-1", command: "npm test" }));
    render(<ProcessesPane sessionId="s1" />);
    fireEvent.click(await screen.findByRole("button", { name: /All processes/ }));
    expect(getProcessSelection()).toBeNull();
    expect(await screen.findByTestId("process-list")).toBeInTheDocument();
  });
});

describe("ProcessesChip", () => {
  beforeEach(() => {
    transport.getJSON.mockReset();
    selectProcess(null);
  });

  it("stays hidden until the chat ran a command", async () => {
    transport.getJSON.mockResolvedValue({ processes: [] });
    const { container } = render(<ProcessesChip sessionId="s1" />);
    await waitFor(() => expect(transport.getJSON).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  it("counts running commands and opens the list", async () => {
    transport.getJSON.mockResolvedValue({ processes: [row(), row({ job_id: "b", running: true })] });
    const spy = vi.spyOn(window, "dispatchEvent");
    render(<ProcessesChip sessionId="s1" />);
    const chip = await screen.findByTestId("composer-processes-chip");
    expect(within(chip).getByText("2 running")).toBeInTheDocument();
    fireEvent.click(chip);
    const focus = spy.mock.calls.map((c) => c[0] as CustomEvent).find((e) => e.type === "harness-focus-tab");
    expect(focus?.detail).toBe("processes");
    expect(getProcessSelection()).toBeNull();
    spy.mockRestore();
  });
});

describe("command links", () => {
  beforeEach(() => selectProcess(null));
  afterEach(() => selectProcess(null));

  it("a link that names the command by its text opens the registered run", async () => {
    // Regression: the text was passed as the id, so no live row matched.
    const { openAgentCommand } = await import("../lib/agentLinks");
    const { registerAgentCommandSession } = await import("../lib/agentCommandIndex");
    registerAgentCommandSession({ id: "call_77", command: "npm run build", output: "", state: "running" });
    openAgentCommand("npm run build", { id: "npm run build", run: false });
    expect(getProcessSelection()?.id).toBe("call_77");
  });

  it("a blocked command does not show an earlier run of the same text", async () => {
    const { openAgentCommand } = await import("../lib/agentLinks");
    const { registerAgentCommandSession } = await import("../lib/agentCommandIndex");
    registerAgentCommandSession({ id: "call_78", command: "rm -rf build", output: "old run\n", state: "done" });
    openAgentCommand("rm -rf build", { id: "rm -rf build", run: false, notRun: true });
    const target = getProcessSelection();
    expect(target?.id).not.toBe("call_78");
    expect(target?.output || "").toBe("");
  });
});

describe("process list errors", () => {
  beforeEach(() => { transport.getJSON.mockReset(); selectProcess(null); });

  it("a failed first poll after a switch does not show the rows of the chat before", async () => {
    transport.getJSON.mockImplementation((path: string) =>
      path.endsWith("s1") ? Promise.resolve({ processes: [row()] }) : Promise.reject(new Error("backend busy")));
    const view = render(<ProcessesPane sessionId="s1" />);
    expect(await screen.findByTestId("process-list")).toHaveTextContent("Running npm test");
    view.rerender(<ProcessesPane sessionId="s2" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("backend busy");
    expect(screen.getByTestId("process-list")).not.toHaveTextContent("Running npm test");
  });
});
