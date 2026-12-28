import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Session } from "../lib/api";
import { buildSessionTree, storeNestExpanded, storedNestExpanded } from "../lib/nestedSessions";
import NestedSessionRows from "../components/NestedSessionRows";
import { parseSessionNote, SessionNoteRow } from "../components/conversation/SessionNoteRow";
import { appendSessionNote } from "../components/conversation/streamApply";
import { SWITCH_SESSION_EVENT } from "../lib/sessionNav";
import { type GroupedItem } from "../components/TranscriptList";
import { transcriptResponseToItems } from "../components/conversation/transcriptItems";
import { turnSpanMs } from "../lib/turnProgress";

afterEach(() => localStorage.clear());

const row = (id: string, created: number, parent?: string, extra: Partial<Session> = {}): Session => ({
  id,
  title: id,
  created,
  ...(parent ? { nest: { parent_id: parent, name: `${id}-name` } } : {}),
  ...extra,
});

describe("buildSessionTree", () => {
  it("puts children under their parent in created order and keeps top-level order", () => {
    const tree = buildSessionTree([
      row("p2", 5),
      row("c2", 9, "p1"),
      row("p1", 1),
      row("c1", 3, "p1"),
    ]);
    expect(tree.map((n) => n.row.id)).toEqual(["p2", "p1"]);
    expect(tree[1]?.children.map((c) => c.id)).toEqual(["c1", "c2"]);
    expect(tree[0]?.children).toEqual([]);
  });

  it("keeps a child at the top level when its parent is not in the list", () => {
    const tree = buildSessionTree([row("orphan", 1, "gone")]);
    expect(tree.map((n) => n.row.id)).toEqual(["orphan"]);
  });
});

describe("status and labels", () => {

  it("remembers the open state per parent", () => {
    expect(storedNestExpanded("p1")).toBeUndefined();
    storeNestExpanded("p1", false);
    expect(storedNestExpanded("p1")).toBe(false);
  });
});

describe("NestedSessionRows", () => {
  const kids = [row("c1", 1, "p1", { title: "Wrong vehicle return place" }), row("c2", 2, "p1", { title: "Robot change" })];

  it("collapsed shows one count row that opens the tree", () => {
    const onToggle = vi.fn();
    render(
      <NestedSessionRows sessions={kids} expanded={false} onToggle={onToggle} runners={{}}
        switchingSessionId={null} onOpen={vi.fn()} onPrefetch={vi.fn()} onContextMenu={vi.fn()} />,
    );
    fireEvent.click(screen.getByText("2 nested sessions"));
    expect(onToggle).toHaveBeenCalled();
  });

  it("open shows each child, a dot only while working, and opens on click", () => {
    const onOpen = vi.fn();
    render(
      <NestedSessionRows sessions={kids} expanded onToggle={vi.fn()} runners={{ c2: "running" }}
        switchingSessionId={null} onOpen={onOpen} onPrefetch={vi.fn()} onContextMenu={vi.fn()} />,
    );
    expect(screen.getByText("Wrong vehicle return place")).toBeTruthy();
    expect(screen.getAllByLabelText("Working")).toHaveLength(1);
    expect(screen.queryByLabelText("Done")).toBeNull();
    fireEvent.click(screen.getByText("Robot change"));
    expect(onOpen).toHaveBeenCalledWith("c2");
  });
});

describe("session notes", () => {

  it("appends one row per report", () => {
    const note = parseSessionNote({ child_id: "c1", ts: 7 });
    if (!note) throw new Error("note");
    const once = appendSessionNote([], note);
    expect(appendSessionNote(once, note)).toBe(once);
  });

  it("the row opens the child session", () => {
    const note = parseSessionNote({ child_id: "c9", name: "robot-change", status: "working", ts: 1 });
    if (!note) throw new Error("note");
    const seen: string[] = [];
    const listener = (e: Event) => {
      const detail: unknown = (e as CustomEvent<unknown>).detail;
      if (detail && typeof detail === "object" && "sessionId" in detail && typeof detail.sessionId === "string") {
        seen.push(detail.sessionId);
      }
    };
    window.addEventListener(SWITCH_SESSION_EVENT, listener);
    render(<SessionNoteRow item={note} />);
    expect(screen.getByText("· Working")).toBeTruthy();
    fireEvent.click(screen.getByText("robot-change"));
    window.removeEventListener(SWITCH_SESSION_EVENT, listener);
    expect(seen).toEqual(["c9"]);
  });
});

describe("the parent's wake turn", () => {
  const label = (g: GroupedItem): string =>
    g.kind === "activity_group" ? `fold[${g.items.length}]`
      : g.kind === "msg" ? `${g.msg.role}:${g.msg.text}`
        : g.kind;

  // Live 2026-11-14: a 1 s wake turn read "Worked for 2m 29s" after a reload.
  it("a reload times the wake turn from its report, not the last user message", () => {
    const items = transcriptResponseToItems({
      display: [
        { type: "message", role: "user", text: "start two children", ts: 1_000 },
        { type: "message", role: "assistant", text: "Both started.", ts: 3_000 },
        { type: "session_note", child_id: "c1", name: "kid", status: "done", report: "ok", ts: 150_000 },
        { type: "card", id: "k1", kind: "run_command", goal: "git log", ts: 150_200, result: { status: "ok", duration_ms: 300 } },
      ],
    });
    const cards = items.filter((it) => it.kind === "card");
    expect(turnSpanMs(cards)).toBe(500);
  });
});
