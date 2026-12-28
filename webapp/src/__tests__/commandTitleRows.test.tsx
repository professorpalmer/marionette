import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TranscriptList, type Item } from "../components/TranscriptList";
import { _resetAgentCommandIndexForTests, lookupAgentCommandSession } from "../lib/agentCommandIndex";
import { getProcessSelection, selectProcess } from "../lib/processes";

const COMMAND = "cd ~/repo && rg -n foo src | head -20";
const NOTE = { note: "Find foo in src" };

const user: Item = { kind: "msg", msg: { role: "user", text: "look around" } };

type CardItem = Extract<Item, { kind: "card" }>;

function card(id: string, kind: string, goal: string, over: Partial<CardItem["card"]> = {}): CardItem {
  return {
    kind: "card",
    card: { id, kind, goal, cwd: null, running: false, open: false, result: { status: "ok", output: "out" }, ...over },
  };
}

function running(id: string, kind: string, goal: string): CardItem {
  return card(id, kind, goal, { running: true, result: undefined });
}

function list(items: Item[], live = false) {
  return (
    <TranscriptList
      items={items}
      status={live ? "executing" : "done"}
      compactingStatus={null}
      editingIndex={null}
      auto
      plan={false}
      turnOpen={live}
      scrollContainerRef={{ current: null }}
      onEditMessage={vi.fn()}
      onExecuteSend={vi.fn()}
      onImageClick={vi.fn()}
      onSetCard={vi.fn()}
      onExecutePlan={vi.fn()}
      onCommandApproval={vi.fn()}
    />
  );
}

beforeEach(() => {
  _resetAgentCommandIndexForTests();
  selectProcess(null);
});
afterEach(() => selectProcess(null));

describe("tool rows show titles", () => {

  it("keeps the exact command for the reveal, the index and the Run button", () => {
    const spy = vi.spyOn(window, "dispatchEvent");
    render(list([user, card("c1", "run_command", COMMAND, NOTE)]));
    fireEvent.click(screen.getByText("foo in src"));
    expect(getProcessSelection()).toEqual({ id: "c1", command: COMMAND, output: "out" });
    expect(lookupAgentCommandSession(COMMAND)?.id).toBe("c1");
    fireEvent.click(screen.getByTestId("command-run"));
    const sent = spy.mock.calls.map(([e]) => e).find((e) => e.type === "harness-run-command");
    expect(sent instanceof CustomEvent ? sent.detail.command : null).toBe(COMMAND);
    spy.mockRestore();
  });

  it("names other tools by their title and keeps what they worked on", () => {
    render(list([user, card("w", "query_wiki", "auth flow"), card("p", "run_ipython", "import os; print(os.getcwd())")]));
    fireEvent.click(screen.getByTestId("activity-fold").querySelector("button")!);
    const [wiki, python] = screen.getAllByTestId("action-row");
    expect(wiki).toHaveTextContent("Asked the wiki");
    expect(wiki).toHaveTextContent("auth flow");
    expect(python).toHaveTextContent(/^Ran\s*some Python$/);
    expect(python).toHaveAttribute("title", "import os; print(os.getcwd())");
  });

  it("never says that a refused call was done", () => {
    const refused = { status: undefined, error: "(SUPPRESSED: per-turn tool-call budget exhausted)" };
    render(list([
      user,
      card("ra", "edit_file", "src/a.py"),
      card("rb", "edit_file", "src/b.py", { result: refused }),
      card("rc", "run_command", COMMAND, { ...NOTE, result: refused }),
      card("rd", "run_command", "ls", { result: refused }),
      card("re", "query_wiki", "auth flow", { result: refused }),
      card("rf", "viewImageToolCall", "a.png", { result: refused }),
    ]));
    const header = screen.getByTestId("activity-fold").querySelector("button")!;
    expect(header).toHaveTextContent(/^Edited\s*1 file, skipped 5 steps$/);
    fireEvent.click(header);
    const rows = screen.getAllByTestId("action-row").map((row) => row.textContent);
    expect(rows).toEqual(["Edited" + "a.py", "Skipped edit" + "b.py", "Skipped" + "Find foo in src", "Skipped" + "ls", "Skipped" + "asking the wiki", "Skipped view" + "a.png"]);
  });
});
