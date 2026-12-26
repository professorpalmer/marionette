import { fireEvent, render, screen, within } from "@testing-library/react";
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
  it("shows the note of a command in the UI font, with the exact command one step away", () => {
    render(list([user, card("c1", "run_command", COMMAND, NOTE)]));
    const row = screen.getByTestId("action-row");
    expect(row).toHaveTextContent(/^Find\s*foo in src$/);
    expect(row).toHaveAttribute("title", COMMAND);
    expect(row.querySelector(".font-mono")).toBeNull();
    expect(screen.queryByText(/rg -n foo/)).toBeNull();
  });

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

  it("shows the exact command in the opened card", () => {
    const long = `${COMMAND}\nprint(1)`;
    render(list([user, card("c1", "run_command", long, { open: true })]));
    // The lines stay, and the box has a limit of its height and its width.
    const box = screen.getByTestId("card-command");
    expect(box.textContent).toBe(long);
    expect(box).toHaveClass("max-h-48", "overflow-auto", "whitespace-pre-wrap");
  });

  it("keeps the exact command on the approval card", () => {
    render(list([user, {
      kind: "command_approval", command: "rm -rf build", category: "delete", matched: "rm", reason: "It deletes files.",
      status: "pending", approvalId: "ap1", actionId: "a1",
    }]));
    expect(screen.getByRole("alert")).toHaveTextContent("rm -rf build");
    expect(screen.queryByText(/Deleted build/)).toBeNull();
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

  it("shows the note on the live line, with the exact command as its title", () => {
    render(list([user, card("c0", "run_command", "ls"), { ...running("c1", "run_command", COMMAND), card: { ...running("c1", "run_command", COMMAND).card, ...NOTE } }], true));
    const line = screen.getByTestId("live-activity-line");
    expect(line).toHaveTextContent("Find foo in src");
    expect(within(line).getByRole("button")).toHaveAttribute("title", COMMAND);
  });

  it("keeps the finished command in the list while the next one has no arguments yet", () => {
    render(list([user, card("ha", "run_command", "ls"), running("hb", "run_command", "")], true));
    const line = screen.getByTestId("live-activity-line");
    // A press must not open the finished command as the running one.
    expect(within(line).queryByRole("button")).toBeNull();
    if (screen.queryAllByTestId("action-row").length === 0) {
      fireEvent.click(screen.getByTestId("activity-fold").querySelector("button")!);
    }
    expect(screen.getAllByTestId("action-row").map((row) => row.textContent)).toEqual(["Ran" + "ls"]);
  });
});

describe("tool rows are muted", () => {
  it("gives the row and the header of tool work muted text", () => {
    render(list([user, card("a", "run_command", "ls"), card("b", "run_command", COMMAND, NOTE)]));
    fireEvent.click(screen.getByText("Ran"));
    expect(screen.getByText("Find")).toHaveClass("text-muted/85", "group-hover:text-txt/90");
    expect(screen.getByText("foo in src")).toHaveClass("text-faint/60");
    expect(screen.getAllByText("Ran")[0]).toHaveClass("text-muted/90");
  });

  it("gives the group of a running turn the look of a finished one", () => {
    const steps = [card("a", "run_command", "ls"), card("b", "run_command", COMMAND)];
    const looks = () => {
      const header = screen.getByRole("button", { name: /^(Ran|Running) 2 commands/ });
      return [header, ...header.querySelectorAll("span")].map((el) => el.className);
    };
    const view = render(list([user, ...steps], true));
    const live = looks();
    view.rerender(list([user, ...steps, { kind: "msg", msg: { role: "assistant", text: "Done." } }]));
    expect(looks()).toEqual(live);
    expect(live.join(" ")).not.toContain("fold-shimmer");
  });
});
