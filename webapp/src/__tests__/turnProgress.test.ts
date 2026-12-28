import { describe, expect, it } from "vitest";
import { activityHeadline, deriveBusyProgress, toolVerb, resolveCardCliInput, shouldShowBusyFooter, quietWorkingCueVisible, turnLooksAnswerComplete } from "../lib/turnProgress";
import { deduplicateAssistantNarration, upsertToolPrep, hoistCardsBeforeTrailingFinals } from "../components/Conversation";
import type { Item } from "../components/TranscriptList";

function card(id: string, goal: string, kind = "read_file", running = false): Item {
  return {
    kind: "card",
    card: { id, goal, cwd: null, kind, running, open: false },
  };
}

function msg(role: "user" | "assistant", text: string, streaming = false): Item {
  return { kind: "msg", msg: { role, text, streaming } };
}

describe("deriveBusyProgress", () => {

  it("surfaces tool_prep while waiting for the first card", () => {
    const items: Item[] = [
      msg("user", "diagnose"),
      { kind: "tool_prep", name: "read_file" },
    ];
    const p = deriveBusyProgress(items, "thinking", 12_000);
    expect(p.label).toContain("read file");
    expect(p.label).toContain("12s");
    expect(p.label.toLowerCase()).not.toContain("thinking");
    expect(p.pill).toContain("Still working");
    expect(p.pill).toContain("read file");
    expect(p.pill.toLowerCase()).not.toMatch(/\b(running|thinking|streaming)\b/);
  });

  it("clears busy labels when pure-chat answer is complete despite lagging status (T5)", () => {
    const items: Item[] = [
      msg("user", "hi"),
      msg("assistant", "Hello — here is a quick answer."),
    ];
    const p = deriveBusyProgress(items, "thinking", 20_000);
    expect(p.phase).toBe("idle");
    expect(p.label).toBe("");
    expect(p.pill).toBe("idle");
    expect(p.label.toLowerCase()).not.toContain("thinking");
  });
});

describe("exploring headline / live line / exploration summary", () => {

  it("gives the fold headline the verb of what the fold holds", () => {
    const step = (kind: string, target?: string) => ({ kind, target });
    expect(activityHeadline([step("read_file"), step("read_file"), step("grep")], true)).toBe("Exploring 2 files, 1 search");
    expect(activityHeadline([step("read_file"), step("read_file"), step("read_file"), step("grep")], false)).toBe("Explored 3 files, 1 search");
    expect(activityHeadline([step("edit_file", "src/a.py")], true)).toBe("Editing 1 file");
    expect(activityHeadline([step("edit_file", "src/a.py"), step("edit_file", "src/a.py")], false)).toBe("Edited 1 file");
    expect(activityHeadline([step("run_command"), step("run_command")], false)).toBe("Ran 2 commands");
    expect(
      activityHeadline([step("read_file"), step("grep"), step("edit_file", "a"), step("edit_file", "b"), step("run_command")], false),
    ).toBe("Edited 2 files, ran 1 command, explored 1 file, 1 search");
    expect(activityHeadline([step("read_file"), step("run_command")], true)).toBe("Running 1 command, explored 1 file");
    expect(activityHeadline([step("run_command"), step("read_file")], true)).toBe("Ran 1 command, exploring 1 file");
    expect(activityHeadline([], false)).toBe("Explored");
    expect(activityHeadline([step("search_wiki")], false)).not.toContain("search");
    expect(activityHeadline([step("delete_file")], false)).toBe("Edited 1 file");
    // A call that a guard refused did not run.
    const refused = { ...step("edit_file", "b.md"), skipped: true };
    expect(activityHeadline([step("edit_file", "a.md"), refused, refused], false)).toBe("Edited 1 file, skipped 2 steps");
    expect(activityHeadline([refused], false)).toBe("Skipped 1 step");
  });

  it("gives each tool a past verb for its row and a live verb for the wheel line", () => {
    expect(toolVerb("read_file", false)).toBe("Read");
    expect(toolVerb("grep", false)).toBe("Grepped");
    expect(toolVerb("run_command", false)).toBe("Ran");
    expect(toolVerb("ShellToolCall", true)).toBe("Running");
    expect(toolVerb("edit_file", true)).toBe("Editing");
    expect(toolVerb("custom_probe", false)).toBe("Custom Probe");
    expect(toolVerb("constructor", false)).toBe("Constructor");
    expect(toolVerb("TodoWrite", true)).toBe("Updating the plan");
    expect(toolVerb("get_mcp_tools", true)).toBe("Listing the MCP tools");
  });
});

describe("turnLooksAnswerComplete / shouldShowBusyFooter (T5)", () => {

  it("is false between tool steps after mid-turn narration (no idle blink)", () => {
    // Narration + finished write, next tool not started yet — header used to
    // flash idle because nothing was card.running.
    const items: Item[] = [
      msg("user", "scaffold"),
      msg("assistant", "Let me lay down the core files:"),
      card("1", "README.md", "write_file", false),
      card("2", "src/index.ts", "write_file", false),
    ];
    expect(turnLooksAnswerComplete(items)).toBe(false);
    expect(shouldShowBusyFooter(items, "executing")).toBe(true);
    const p = deriveBusyProgress(items, "executing", 90_000);
    expect(p.phase).not.toBe("idle");
    expect(p.pill).not.toBe("idle");
  });
});

describe("looksLikeFinalAnswer / late Cursor tool insert", () => {

  it("appends later tools after mid-turn narration (chronological interleave)", () => {
    let items: Item[] = [
      msg("user", "go"),
      {
        kind: "card",
        card: {
          id: "tool-prep:c1",
          goal: "a.py",
          cwd: null,
          kind: "read_file",
          running: false,
          open: false,
        },
      },
      { kind: "msg", msg: { role: "assistant", text: "Found the bug.", streaming: true } },
    ];
    items = upsertToolPrep(items, "run_command", {
      id: "c2",
      goal: "pytest",
      status: "in_progress",
    });
    const kinds = items.map((it) => {
      if (it.kind === "card") return `card:${it.card.id}`;
      if (it.kind === "msg") return `msg:${it.msg.role}`;
      return it.kind;
    });
    // Must NOT insert the new tool before the streaming narration.
    expect(kinds).toEqual([
      "msg:user",
      "card:tool-prep:c1",
      "msg:assistant",
      "card:tool-prep:c2",
      "tool_prep",
    ]);
  });
});

describe("upsertToolPrep promotes into ActivityGroup cards", () => {

  it("accumulates Cursor tools by call id instead of wiping the fold", () => {
    const once = upsertToolPrep([msg("user", "go")], "read_file", {
      id: "c1",
      goal: "a.py",
      status: "in_progress",
    });
    const twice = upsertToolPrep(once, "run_command", {
      id: "c2",
      goal: "pytest",
      status: "in_progress",
    });
    const done = upsertToolPrep(twice, "read_file", {
      id: "c1",
      status: "completed",
    });
    const cards = done.filter((i) => i.kind === "card") as Extract<Item, { kind: "card" }>[];
    expect(cards).toHaveLength(2);
    expect(cards[0].card.id).toBe("tool-prep:c1");
    expect(cards[0].card.running).toBe(false);
    expect(cards[0].card.goal).toBe("a.py");
    expect(cards[1].card.id).toBe("tool-prep:c2");
    expect(cards[1].card.running).toBe(true);
    expect(cards[1].card.goal).toBe("pytest");
  });
});

describe("quietWorkingCueVisible / turnHasVisibleBusySurface (no idle flicker)", () => {

  it("hides on tool_prep (Investigating placeholder already shows)", () => {
    const items: Item[] = [
      msg("user", "go"),
      { kind: "tool_prep", name: "grep" },
    ];
    expect(quietWorkingCueVisible(items, "thinking", false, false)).toBe(false);
  });
});

describe("deduplicateAssistantNarration", () => {
  it("drops near-duplicate diagnosis across tool cards in a turn", () => {
    const diagnosis =
      "Found the root causes. Two issues: API key is invalid and Unicode crash on cp1252.";
    const items: Item[] = [
      msg("user", "diagnose"),
      msg("assistant", diagnosis),
      card("a1", "config.txt"),
      msg("assistant", diagnosis + " Also logging."),
      card("a2", "spawn.lua"),
      msg("assistant", diagnosis),
    ];
    const out = deduplicateAssistantNarration(items);
    const assistants = out.filter((i) => i.kind === "msg" && i.msg.role === "assistant");
    expect(assistants).toHaveLength(1);
    expect((assistants[0] as { msg: { text: string } }).msg.text).toContain("Also logging");
  });
});

describe("tool card CLI input + stale running", () => {

  it("resolves empty goal from artifact headline", () => {
    expect(
      resolveCardCliInput({
        kind: "search_codegraph",
        goal: "",
        result: {
          artifacts: [
            {
              type: "SEARCH_CODEGRAPH",
              headline: "CodeGraph search: _token_ok CORS",
            },
          ],
        },
      }),
    ).toBe("_token_ok CORS");
  });
});

describe("hoist of late reasoning in a stopped turn", () => {
  const finalText = "Here is what I found so far.\n\nThe parser reads each option.\n\nNext I check the tests.";
  const base = (): Item[] => [
    { kind: "msg", msg: { role: "user", text: "check it" } },
    { kind: "msg", msg: { role: "assistant", text: finalText } },
    { kind: "thinking", text: "Now the tests.", id: "th-after" },
  ];
  const kinds = (items: Item[]) => items.map((it) => (it.kind === "msg" ? `msg:${it.msg.role}` : it.kind));

  it("moves only the native cards of a stopped turn", () => {
    const items: Item[] = [
      ...base(),
      { kind: "card", card: { id: "n1", goal: "Read", cwd: null, kind: "read_file", running: false, open: false, native_tool: true } },
    ];
    expect(kinds(hoistCardsBeforeTrailingFinals(items, { stopped: true }))).toEqual([
      "msg:user", "card", "msg:assistant", "thinking",
    ]);
  });
});
