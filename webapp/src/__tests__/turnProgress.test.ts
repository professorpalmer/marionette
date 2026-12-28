import { describe, expect, it } from "vitest";
import {
  activityHeadline,
  cardEffectivelyRunning,
  cardHasDurableJob,
  deriveBusyProgress,
  activityWorkDurationMs,
  foldWorkDurationMs,
  joinThoughtFoldText,
  resolveSealedWorkMs,
  formatBusyElapsed,
  latchWaitingPhaseStartedAt,
  liveActivityLine,
  partitionActivityRows,
  toolVerb,
  itemsInCurrentTurn,
  resolveCardCliInput,
  shortenGoal,
  shouldShowBusyFooter,
  toolFocusPhrase,
  toolInputFieldKey,
  toolRowLabel,
  isRedundantToolGoal,
  quietWorkingCueVisible,
  turnHasVisibleBusySurface,
  turnHasLiveInvestigation,
  turnLooksAnswerComplete,
} from "../lib/turnProgress";
import {
  clearToolPrepPlaceholders,
  deduplicateAssistantNarration,
  upsertToolPrep,
  upsertStreamingThinking,
  looksLikeFinalAnswer,
  hoistCardsBeforeTrailingFinals,
} from "../components/Conversation";
import { derivePillStatus } from "../components/conversation/pillStatus";
import { statusPillLabel } from "../components/conversation/StatusPill";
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
  it("surfaces running tool kind, step count, and elapsed", () => {
    const items: Item[] = [
      msg("user", "diagnose"),
      card("1", "addons/foo.lua", "read_file", false),
      card("2", "translator_config.txt", "read_file", true),
    ];
    const p = deriveBusyProgress(items, "executing", 75_000);
    expect(p.label).toContain("read file");
    expect(p.label).toContain("step 2");
    expect(p.label).toContain("1m 15s");
    expect(p.label.toLowerCase()).not.toContain("running");
    expect(p.pill).toContain("Investigating");
    expect(p.pill).toContain("read file");
    expect(p.pill.toLowerCase()).not.toMatch(/\b(running|thinking|streaming)\b/);
    expect(p.step).toBe(2);
  });

  it("returns empty label when idle", () => {
    const p = deriveBusyProgress([msg("user", "hi")], "idle", null);
    expect(p.label).toBe("");
  });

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

  it("says Waiting on provider before first token or tool (T3)", () => {
    const items: Item[] = [msg("user", "diagnose")];
    const p = deriveBusyProgress(items, "thinking", 8_000);
    expect(p.phase).toBe("waiting");
    expect(p.label).toBe("Waiting on provider… · 8s");
    expect(p.pill).toBe("Waiting on provider… · 8s");
    expect(p.label.toLowerCase()).not.toContain("thinking");
  });

  it("names the pilot model while waiting on provider", () => {
    const p = deriveBusyProgress([msg("user", "hi")], "thinking", 5_000, {
      modelLabel: "openai-codex:gpt-5.6-luna",
    });
    expect(p.label).toBe("Waiting on gpt-5.6-luna… · 5s");
  });

  it("appends a wait hint for Codex continuation", () => {
    const p = deriveBusyProgress([msg("user", "hi")], "thinking", 2_000, {
      modelLabel: "openai-codex:gpt-5.6-luna",
      waitHint: "asking it to continue (1/3)",
    });
    expect(p.label).toContain("gpt-5.6-luna");
    expect(p.label).toContain("asking it to continue (1/3)");
  });

  it("omits elapsed under 1s while waiting on provider", () => {
    const p = deriveBusyProgress([msg("user", "hi")], "thinking", 400);
    expect(p.label).toBe("Waiting on provider…");
  });

  it("uses Still working chrome once reasoning tokens arrive", () => {
    const items: Item[] = [
      msg("user", "go"),
      { kind: "thinking", text: "Let me check", streaming: true },
    ];
    const p = deriveBusyProgress(items, "thinking", 3_000);
    expect(p.phase).toBe("thinking");
    expect(p.label).toContain("Still working");
    expect(p.pill).toContain("Still working");
    expect(p.label).not.toContain("Waiting on provider");
    expect(p.label.toLowerCase()).not.toMatch(/\b(running|thinking|streaming)\b/);
  });

  it("waitHint overrides thinking after partial reasoning paints", () => {
    const items: Item[] = [
      msg("user", "go"),
      { kind: "thinking", text: "Let me check", streaming: true },
    ];
    const p = deriveBusyProgress(items, "thinking", 12_000, {
      waitHint: "Provider still working — stream idle",
    });
    expect(p.phase).toBe("waiting");
    expect(p.label).toContain("Waiting on provider");
    expect(p.label).toContain("Provider still working — stream idle");
    expect(p.label.toLowerCase()).not.toContain("thinking");
  });

  it("Waiting-on-model elapsed uses providerElapsedMs after finished cards", () => {
    const items: Item[] = [
      msg("user", "go"),
      ...Array.from({ length: 18 }, (_, i) =>
        card(String(i + 1), `f${i}.ts`, "read_file", false),
      ),
      { kind: "thinking", text: "Executing Wave 1A…", streaming: false },
    ];
    const turnMs = 24 * 60 * 1000 + 53 * 1000;
    const p = deriveBusyProgress(items, "thinking", turnMs, {
      modelLabel: "openrouter:google/gemini-3.7-flash",
      waitHint: "Provider still working — stream idle",
      providerElapsedMs: 4000,
    });
    expect(p.phase).toBe("waiting");
    expect(p.label).toContain("Waiting on gemini-3.7-flash");
    expect(p.pill).toContain("Waiting on gemini-3.7-flash");
    expect(p.label).toContain("4s");
    expect(p.pill).toContain("4s");
    expect(p.label).not.toContain("24m");
    expect(p.pill).not.toContain("24m");
    expect(p.label).not.toContain("Still working");
    expect(p.pill).not.toContain("Still working");
  });

  it("footer and pill both Waiting on model when waitHint and modelLabel are passed", () => {
    const items: Item[] = [
      msg("user", "go"),
      card("1", "a.ts", "read_file", false),
      { kind: "thinking", text: "Executing Wave 1A…", streaming: false },
    ];
    const p = deriveBusyProgress(items, "thinking", 8_000, {
      modelLabel: "openrouter:google/gemini-3.7-flash",
      waitHint: "Provider still working — stream idle",
    });
    expect(p.label).toContain("Waiting on gemini-3.7-flash");
    expect(p.pill).toContain("Waiting on gemini-3.7-flash");
    expect(p.label).toContain("8s");
    expect(p.pill).toContain("8s");
    expect(p.label).not.toContain("Still working");
    expect(p.pill).not.toContain("Still working");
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

  it("keeps busy labels after tools when status lags (no idle blink)", () => {
    const items: Item[] = [
      msg("user", "diagnose"),
      card("1", "a.ts", "read_file", false),
      msg("assistant", "Here is the fix."),
    ];
    const p = deriveBusyProgress(items, "thinking", 20_000);
    expect(p.phase).not.toBe("idle");
    expect(p.pill).not.toBe("idle");
  });

  it("includes thinking and tool_prep kinds in the current turn", () => {
    const items: Item[] = [
      msg("user", "go"),
      { kind: "thinking", text: "Let me check", streaming: true },
      { kind: "tool_prep", name: "grep" },
    ];
    const turn = itemsInCurrentTurn(items);
    expect(turn).toHaveLength(2);
    expect(turn[0].kind).toBe("thinking");
    expect((turn[0] as { streaming?: boolean }).streaming).toBe(true);
    expect(turn[1].kind).toBe("tool_prep");
    expect((turn[1] as { name: string }).name).toBe("grep");
  });
});

describe("exploring headline / live line / exploration summary", () => {
  it("names the running tool with a progressive verb and its target", () => {
    expect(liveActivityLine({ runningKind: "read_file", runningGoal: "config.txt" }).text).toBe("Reading config.txt");
    expect(liveActivityLine({ runningKind: "run_command", runningGoal: "pytest -q" }).text).toBe("Running pytest -q");
    expect(liveActivityLine({ runningKind: "web_fetch", runningGoal: "https://x.dev" }).text).toBe("Fetching https://x.dev");
  });

  it("names a tool by its title, with the running form", () => {
    expect(liveActivityLine({ runningKind: "run_command", runningGoal: "rg -n foo src", runningNote: "Find foo in src" }).text)
      .toBe("Find foo in src");
    expect(liveActivityLine({ runningKind: "ShellToolCall", runningGoal: "cd /repo && git push" }).text).toBe("Running git push");
    expect(liveActivityLine({ runningKind: "query_wiki", runningGoal: "auth flow" }).text).toBe("Asking the wiki: auth flow");
    expect(liveActivityLine({ runningKind: "run_ipython", runningGoal: "import os; os.getcwd()" }).text).toBe("Running some Python");
    expect(toolVerb("query_wiki", false)).toBe("Asked the wiki");
  });

  it("drops a goal that only restates the tool or is model junk", () => {
    expect(liveActivityLine({ runningKind: "read_file", runningGoal: "read file" }).text).toBe("Reading");
    expect(liveActivityLine({ runningKind: "run_command", runningGoal: "null | wc -l" }).text).toBe("Running a command");
  });

  it("names the model in a quiet gap and marks both model lines as timed waits", () => {
    expect(liveActivityLine({ liveThinking: true })).toEqual({ text: "Thinking", modelWait: true });
    expect(liveActivityLine({ modelLabel: "openrouter:deepseek/deepseek-v4.1-flash" })).toEqual({
      text: "Waiting on deepseek-v4.1-flash…",
      modelWait: true,
    });
    expect(liveActivityLine({})).toEqual({ text: "Waiting on provider…", modelWait: true });
    expect(liveActivityLine({ runningKind: "run_command", runningGoal: "ls" }).modelWait).toBe(false);
  });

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

  it("maps tool kinds to row labels", () => {
    expect(toolRowLabel("read_file")).toBe("Read");
    expect(toolRowLabel("grep")).toBe("Grep");
    expect(toolRowLabel("run_command")).toBe("Run");
    expect(toolRowLabel("query_wiki")).toBe("Query wiki");
    expect(toolRowLabel("call_mcp")).toBe("MCP");
    expect(toolFocusPhrase("run_command")).toBe("run");
    expect(toolRowLabel("readToolCall")).toBe("Read");
    expect(toolRowLabel("ShellToolCall")).toBe("Run");
    expect(toolRowLabel("execute")).toBe("Run");
  });

  it("treats kind-echo goals as redundant", () => {
    expect(isRedundantToolGoal("read_file", "read file")).toBe(true);
    expect(isRedundantToolGoal("read_file", "tool")).toBe(true);
    expect(isRedundantToolGoal("call_mcp", "MCP")).toBe(true);
    expect(isRedundantToolGoal("read_file", "harness/server.py")).toBe(false);
  });

  it("treats literal null/none/undefined goals as junk", () => {
    expect(isRedundantToolGoal("run_command", "null")).toBe(true);
    expect(isRedundantToolGoal("run_command", "None")).toBe(true);
    expect(isRedundantToolGoal("run_command", "UNDEFINED")).toBe(true);
    expect(isRedundantToolGoal("run_command", "null | tail -40")).toBe(true);
    expect(isRedundantToolGoal("run_command", "pytest -q")).toBe(false);
  });

  it("shortens path tails", () => {
    expect(shortenGoal("a/b/c/very-long-name-that-exceeds-limit.lua", 20).endsWith("…")).toBe(true);
    expect(shortenGoal("https://a.com/docs/install", 72, "web_fetch")).toBe("https://a.com/docs/install");
    expect(shortenGoal("/Users/dev/My Projects/app.ts", 72, "read_file")).toBe("app.ts");
    expect(shortenGoal("/Users/dev/work/src/", 72, "read_file")).toBe("src");
  });

  it("keeps the head of a command, not the text after its last slash", () => {
    expect(shortenGoal('cd ~/Projects/marionette && rg -n "foo" webapp/src | head -n 5', 72))
      .toBe('rg -n "foo" webapp/src | head -n 5');
    expect(shortenGoal("git diff --stat -- webapp/src/lib", 20)).toBe("git diff --stat --…");
    // A real pilot heredoc: the row showed "gdn-ab.json')) print([ (r['label'], ...".
    const heredoc = "python3 - <<'PY'\nimport json,statistics\nj=json.load(open('artifacts/uzu/gdn-ab.json'))\nPY";
    expect(shortenGoal(heredoc, 72))
      .toBe("python3 - <<'PY' import json,statistics j=json.load(open('artifacts/uzu…");
  });
});

describe("turnHasLiveInvestigation", () => {
  it("is true while a card is running", () => {
    const items: Item[] = [
      msg("user", "go"),
      card("1", "a.ts", "read_file", true),
    ];
    expect(turnHasLiveInvestigation(items)).toBe(true);
  });

  it("is true while thinking streams", () => {
    const items: Item[] = [
      msg("user", "go"),
      { kind: "thinking", text: "hmm", streaming: true },
    ];
    expect(turnHasLiveInvestigation(items)).toBe(true);
  });

  it("is false when tools finished and the agent loop is closed", () => {
    const items: Item[] = [
      msg("user", "go"),
      card("1", "a.ts", "read_file", false),
    ];
    expect(turnHasLiveInvestigation(items)).toBe(false);
    expect(turnHasLiveInvestigation(items, false)).toBe(false);
  });

  it("stays live between tool steps while the agent loop is open", () => {
    const items: Item[] = [
      msg("user", "go"),
      card("1", "a.ts", "read_file", false),
    ];
    expect(turnHasLiveInvestigation(items, true)).toBe(true);
  });

  it("leftover tool_prep is live only while the agent loop is open", () => {
    const items: Item[] = [
      msg("user", "go"),
      card("1", "a.ts", "read_file", false),
      { kind: "tool_prep", name: "read_file" },
      msg("assistant", "Here is the answer."),
    ];
    expect(turnHasLiveInvestigation(items, true)).toBe(true);
    expect(turnHasLiveInvestigation(items, false)).toBe(false);
    expect(
      statusPillLabel(
        derivePillStatus({
          transcriptStale: false,
          answerChromeIdle: false,
          liveInvestigation: turnHasLiveInvestigation(items, false),
          turnOpen: false,
          status: "idle",
          agentLoopOpen: false,
        }),
      ),
    ).toBe("Ready");
  });

  it("is true while nested worker actions are still running", () => {
    const items: Item[] = [
      msg("user", "go"),
      {
        kind: "card",
        card: {
          id: "p1",
          goal: "parallel",
          kind: "run_parallel",
          running: false,
          open: false,
          actions: [
            { action_id: "n1", kind: "read_file", goal: "a.py", status: "running" },
          ],
        },
      },
    ];
    expect(turnHasLiveInvestigation(items)).toBe(true);
  });
});

describe("turnLooksAnswerComplete / shouldShowBusyFooter (T5)", () => {
  it("is true for pure chat when assistant text is done (T5)", () => {
    const items: Item[] = [
      msg("user", "go"),
      msg("assistant", "Final answer."),
    ];
    expect(turnLooksAnswerComplete(items)).toBe(true);
    expect(shouldShowBusyFooter(items, "thinking")).toBe(false);
    expect(shouldShowBusyFooter(items, "streaming")).toBe(false);
  });

  it("is false after tools even when assistant narration looks final", () => {
    // Same shape as a finished tool turn — must NOT early-idle between steps.
    const items: Item[] = [
      msg("user", "go"),
      card("1", "a.ts", "read_file", false),
      { kind: "thinking", text: "done thinking", streaming: false },
      msg("assistant", "Final answer."),
    ];
    expect(turnLooksAnswerComplete(items)).toBe(false);
    expect(shouldShowBusyFooter(items, "thinking")).toBe(true);
    expect(shouldShowBusyFooter(items, "executing")).toBe(true);
  });

  it("is false when narration follows finished cards (gap before next tool)", () => {
    const items: Item[] = [
      msg("user", "fix"),
      card("1", "server.py", "edit_file", false),
      msg("assistant", "Now the bigger fix — never use the queue."),
    ];
    expect(turnLooksAnswerComplete(items)).toBe(false);
    expect(turnHasLiveInvestigation(items, true)).toBe(true);
    expect(turnHasLiveInvestigation(items, false)).toBe(false);
    const p = deriveBusyProgress(items, "thinking", 30_000);
    expect(p.pill).not.toBe("idle");
  });

  it("is false while the assistant bubble is still streaming", () => {
    const items: Item[] = [
      msg("user", "go"),
      msg("assistant", "partial…", true),
    ];
    expect(turnLooksAnswerComplete(items)).toBe(false);
    expect(shouldShowBusyFooter(items, "streaming")).toBe(false);
  });

  it("keeps the footer while a card is running", () => {
    const items: Item[] = [
      msg("user", "go"),
      msg("assistant", "Working on it."),
      card("1", "a.ts", "read_file", true),
    ];
    expect(turnLooksAnswerComplete(items)).toBe(false);
    expect(shouldShowBusyFooter(items, "executing")).toBe(true);
  });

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

  it("keeps the footer while thinking streams after tools", () => {
    const items: Item[] = [
      msg("user", "go"),
      card("1", "a.ts", "read_file", false),
      msg("assistant", "Earlier note."),
      { kind: "thinking", text: "more", streaming: true },
    ];
    expect(turnLooksAnswerComplete(items)).toBe(false);
    expect(shouldShowBusyFooter(items, "thinking")).toBe(true);
  });

  it("hides the footer while pre-tool thinking streams (row owns the signal)", () => {
    const items: Item[] = [
      msg("user", "go"),
      msg("assistant", "Earlier note."),
      { kind: "thinking", text: "more", streaming: true },
    ];
    expect(turnLooksAnswerComplete(items)).toBe(false);
    expect(shouldShowBusyFooter(items, "thinking")).toBe(false);
  });

  it("keeps the footer while tool_prep is active", () => {
    const items: Item[] = [
      msg("user", "go"),
      msg("assistant", "Next I will grep."),
      { kind: "tool_prep", name: "grep" },
    ];
    expect(turnLooksAnswerComplete(items)).toBe(false);
    expect(shouldShowBusyFooter(items, "thinking")).toBe(true);
  });

  it("keeps the footer on idle status flaps while the agent loop is still open", () => {
    const items: Item[] = [
      msg("user", "go"),
      card("1", "a.ts", "read_file", false),
    ];
    expect(shouldShowBusyFooter(items, "idle")).toBe(false);
    expect(shouldShowBusyFooter(items, "idle", true)).toBe(true);
  });

  it("is false with no assistant text yet (T3 waiting still shows)", () => {
    const items: Item[] = [msg("user", "go")];
    expect(turnLooksAnswerComplete(items)).toBe(false);
    expect(shouldShowBusyFooter(items, "thinking")).toBe(true);
  });

  it("returns false for shouldShowBusyFooter when status is idle", () => {
    const items: Item[] = [msg("user", "go"), msg("assistant", "done")];
    expect(shouldShowBusyFooter(items, "idle")).toBe(false);
  });
});

describe("looksLikeFinalAnswer / late Cursor tool insert", () => {
  it("treats short preambles as non-final and long/table answers as final", () => {
    expect(looksLikeFinalAnswer("I'll validate the schedule fixes.")).toBe(false);
    expect(looksLikeFinalAnswer("Inspecting…")).toBe(false);
    expect(looksLikeFinalAnswer("Investigating…")).toBe(false);
    expect(looksLikeFinalAnswer("x".repeat(240))).toBe(true);
    expect(
      looksLikeFinalAnswer(
        "Validated.\n\n| Fix | Impl |\n|---|---|\n| Lease | heartbeat |\n\nDone.",
      ),
    ).toBe(true);
  });

  it("slots late Cursor CLI tool card before a sealed final answer", () => {
    const finalText =
      "Validated — schedule audit close on v0.9.106 looks correct.\n\n"
      + "| Fix | Implementation |\n|---|---|\n"
      + "| Lease heartbeat | renews while blocked |\n\n"
      + "Tests: 113 passed across the schedule suite.";
    const items: Item[] = [
      msg("user", "validate"),
      { kind: "thinking", text: "Checking commits.", id: "th-1" },
      { kind: "msg", msg: { role: "assistant", text: finalText } },
    ];
    const next = upsertToolPrep(items, "read_file", {
      id: "c-late",
      goal: "schedule_core.py",
      status: "in_progress",
    });
    const kinds = next.map((it) => {
      if (it.kind === "card") return `card:${it.card.id}`;
      if (it.kind === "msg") return `msg:${it.msg.role}`;
      return it.kind;
    });
    // Cursor CLI often flushes the finale before tool_call events — put the
    // late card under Explored above the answer, not after it.
    expect(kinds).toEqual([
      "msg:user",
      "thinking",
      "card:tool-prep:c-late",
      "tool_prep",
      "msg:assistant",
    ]);
  });

  it("keeps short sticky preamble above the first tool card", () => {
    const items: Item[] = [
      msg("user", "validate"),
      { kind: "msg", msg: { role: "assistant", text: "I'll validate the fixes." } },
    ];
    const next = upsertToolPrep(items, "read_file", {
      id: "c1",
      goal: "a.py",
      status: "in_progress",
    });
    const kinds = next.map((it) => it.kind);
    expect(kinds.indexOf("msg")).toBeLessThan(
      kinds.findIndex((k, i) => k === "card" && i > 0),
    );
    expect(next[1].kind).toBe("msg");
    expect(next[2].kind).toBe("card");
  });

  it("hoists cards that already sit under a sealed final answer", () => {
    const finalText =
      "Validated.\n\n| Gap | Evidence |\n|---|---|\n| Lease | heartbeat |\n\nShip-ready.";
    const items: Item[] = [
      msg("user", "validate"),
      { kind: "thinking", text: "Checking.", id: "th-1" },
      { kind: "msg", msg: { role: "assistant", text: finalText } },
      {
        kind: "card",
        card: {
          id: "tool-prep:c-late",
          goal: "mcp_manager.py",
          cwd: null,
          kind: "read_file",
          running: false,
          open: false,
          native_tool: true,
        },
      },
    ];
    const next = hoistCardsBeforeTrailingFinals(items);
    const kinds = next.map((it) => {
      if (it.kind === "card") return "card";
      if (it.kind === "msg") return `msg:${it.msg.role}`;
      return it.kind;
    });
    expect(kinds).toEqual([
      "msg:user",
      "thinking",
      "card",
      "msg:assistant",
    ]);
  });

  it("keeps a host tool call below the long message that announced it", () => {
    // Stop, a failure or a step limit ends a turn after a tool step. The
    // tool ran after the message, so it stays below it.
    const said =
      "Validated.\n\n| Gap | Evidence |\n|---|---|\n| Lease | heartbeat |\n\nNext I read the manager.";
    const items: Item[] = [
      msg("user", "validate"),
      { kind: "msg", msg: { role: "assistant", text: said } },
      {
        kind: "card",
        card: { id: "a1", goal: "mcp_manager.py", cwd: null, kind: "read_file", running: false, open: false },
      },
      { kind: "thinking", text: "The manager holds the lease.", id: "th-next" },
    ];
    expect(hoistCardsBeforeTrailingFinals(items)).toBe(items);
  });

  it("hoists late Cursor CLI reasoning under a sealed finale into the fold", () => {
    const finalText =
      "v0.9.112 is already tagged and released with installers.\n\n"
      + "My vote: cut v0.9.113 now.\n\n"
      + "Which do you want?";
    const items: Item[] = [
      msg("user", "release?"),
      {
        kind: "card",
        card: {
          id: "c1",
          goal: "VERSION",
          cwd: null,
          kind: "read_file",
          running: false,
          open: false,
        },
      },
      { kind: "msg", msg: { role: "assistant", text: finalText } },
      { kind: "thinking", text: "v0.9.112 is already tagged.", id: "th-late-1" },
      { kind: "thinking", text: "HEAD matches that release.", id: "th-late-2" },
    ];
    const next = hoistCardsBeforeTrailingFinals(items);
    const kinds = next.map((it) => {
      if (it.kind === "card") return "card";
      if (it.kind === "msg") return `msg:${it.msg.role}`;
      if (it.kind === "thinking") return `thinking:${it.id}`;
      return it.kind;
    });
    expect(kinds).toEqual([
      "msg:user",
      "card",
      "thinking:th-late-1",
      "thinking:th-late-2",
      "msg:assistant",
    ]);
  });

  it("hoists every trailing tool_prep (relative order) before the sealed finale", () => {
    const finalText =
      "Validated.\n\n| Gap | Evidence |\n|---|---|\n| Lease | heartbeat |\n\nShip-ready.";
    const items: Item[] = [
      msg("user", "validate"),
      { kind: "thinking", text: "Checking.", id: "th-1" },
      { kind: "msg", msg: { role: "assistant", text: finalText } },
      {
        kind: "card",
        card: {
          id: "c-late",
          goal: "mcp_manager.py",
          cwd: null,
          kind: "read_file",
          running: false,
          open: false,
          native_tool: true,
        },
      },
      { kind: "tool_prep", name: "Read" },
      { kind: "thinking", text: "late reason", id: "th-late" },
      { kind: "tool_prep", name: "Grep" },
    ];
    const next = hoistCardsBeforeTrailingFinals(items);
    const kinds = next.map((it) => {
      if (it.kind === "card") return "card";
      if (it.kind === "tool_prep") return `tool_prep:${it.name}`;
      if (it.kind === "msg") return `msg:${it.msg.role}`;
      if (it.kind === "thinking") return `thinking:${it.id}`;
      return it.kind;
    });
    expect(kinds).toEqual([
      "msg:user",
      "thinking:th-1",
      "card",
      "thinking:th-late",
      "tool_prep:Read",
      "tool_prep:Grep",
      "msg:assistant",
    ]);
  });

  it("never hoists cards before an earlier pre-tool assistant when a trailing finale exists", () => {
    const preToolText =
      "**Checking Deployment Status**\n\n"
      + "I'm currently verifying the deployment status. My immediate focus is on checking Git's status, "
      + "remote repositories, and the execution of our deployment scripts to confirm if everything is live and operational.";
    const finalText =
      "**Yes, the work is finished and merged to `main`.**\n\n"
      + "### 1. Delivery & Deployment Status\n"
      + "- All 7 commits from `dev` were pushed to GitHub.\n"
      + "- Merged PR #20 into `main`.\n\n"
      + "Everything is live.";
    const items: Item[] = [
      msg("user", "sry did u finish? is it deployed?"),
      { kind: "msg", msg: { role: "assistant", text: preToolText } },
      {
        kind: "card",
        card: {
          id: "c1",
          goal: "git status",
          cwd: null,
          kind: "run_command",
          running: false,
          open: false,
        },
      },
      {
        kind: "card",
        card: {
          id: "c2",
          goal: "gh pr merge",
          cwd: null,
          kind: "run_command",
          running: false,
          open: false,
        },
      },
      { kind: "msg", msg: { role: "assistant", text: finalText } },
    ];
    const next = hoistCardsBeforeTrailingFinals(items);
    const kinds = next.map((it) => {
      if (it.kind === "card") return `card:${it.card.goal}`;
      if (it.kind === "msg") return `msg:${it.msg.role}:${it.msg.text.slice(0, 15)}`;
      return it.kind;
    });
    // Order MUST remain strictly chronological: pre-tool thought, tools, finale.
    // It must NOT hoist the cards before preToolText or stack the two assistant msgs.
    expect(kinds).toEqual([
      "msg:user:sry did u finis",
      "msg:assistant:**Checking Depl",
      "card:git status",
      "card:gh pr merge",
      "msg:assistant:**Yes, the work",
    ]);
  });

  it("upsertStreamingThinking keys late deltas by stream_id after a finale", () => {
    const finalText =
      "Ship it.\n\n"
      + "| Step | Status |\n|---|---|\n"
      + "| CI | green |\n\n"
      + "Ready when you are.";
    let items: Item[] = [
      msg("user", "go"),
      {
        kind: "card",
        card: {
          id: "c1",
          goal: "a.py",
          cwd: null,
          kind: "read_file",
          running: false,
          open: false,
        },
      },
      { kind: "msg", msg: { role: "assistant", text: finalText } },
    ];
    items = upsertStreamingThinking(items, "checking ", { streamId: "rs_late" });
    items = upsertStreamingThinking(items, "tag…", { streamId: "rs_late" });
    const thinking = items.filter((it) => it.kind === "thinking");
    expect(thinking).toHaveLength(1);
    expect(thinking[0]).toMatchObject({
      text: "checking tag…",
      stream_id: "rs_late",
      streaming: true,
    });
  });

  it("late tool after first card still slots before a trailing sealed finale", () => {
    const finalText =
      "Validated — MCP peel gaps closed.\n\n"
      + "| Gap | Evidence |\n|---|---|\n"
      + "| status tools | alive-only |\n\n"
      + "Ship-ready on the peel findings.";
    let items: Item[] = [
      msg("user", "validate"),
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
      { kind: "msg", msg: { role: "assistant", text: finalText } },
    ];
    items = upsertToolPrep(items, "grep", {
      id: "c-late",
      goal: "status",
      status: "in_progress",
    });
    const kinds = items.map((it) => {
      if (it.kind === "card") return `card:${it.card.id}`;
      if (it.kind === "msg") return `msg:${it.msg.role}`;
      return it.kind;
    });
    // Cursor CLI flush-before-tools: keep both cards under Explored above finale.
    expect(kinds).toEqual([
      "msg:user",
      "card:tool-prep:c1",
      "card:tool-prep:c-late",
      "tool_prep",
      "msg:assistant",
    ]);
  });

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
  it("adds a provisional running card as soon as tool_prep arrives", () => {
    const items: Item[] = [msg("user", "diagnose")];
    const out = upsertToolPrep(items, "run_command");
    const cards = out.filter((i) => i.kind === "card") as Extract<Item, { kind: "card" }>[];
    expect(cards).toHaveLength(1);
    expect(cards[0].card.id).toBe("tool-prep:run_command");
    expect(cards[0].card.running).toBe(true);
    expect(cards[0].card.kind).toBe("run_command");
    expect(out.some((i) => i.kind === "tool_prep")).toBe(true);
    expect(turnHasLiveInvestigation(out)).toBe(true);
  });

  it("keeps unrelated legacy prep cards instead of stealing their slot", () => {
    const once = upsertToolPrep([msg("user", "go")], "read_file");
    const twice = upsertToolPrep(once, "grep");
    const cards = twice.filter((i) => i.kind === "card") as Extract<Item, { kind: "card" }>[];
    expect(cards).toHaveLength(2);
    expect(cards.map((c) => c.card.id)).toEqual([
      "tool-prep:read_file",
      "tool-prep:grep",
    ]);
  });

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

  it("clears prep placeholders before a real action_start card", () => {
    const prepped = upsertToolPrep([msg("user", "go")], "read_file");
    const cleared = clearToolPrepPlaceholders(prepped);
    expect(cleared.some((i) => i.kind === "tool_prep")).toBe(false);
    expect(cleared.some((i) => i.kind === "card")).toBe(false);
    const withReal = [
      ...cleared,
      card("real-1", "src/a.ts", "read_file", true),
    ];
    expect(withReal.filter((i) => i.kind === "card")).toHaveLength(1);
  });
});

describe("formatBusyElapsed", () => {
  it("formats seconds and minutes", () => {
    expect(formatBusyElapsed(4_000)).toBe("4s");
    expect(formatBusyElapsed(65_000)).toBe("1m 5s");
  });
});

describe("latchWaitingPhaseStartedAt", () => {
  it("latches now when chrome enters waiting and keeps that stamp", () => {
    expect(latchWaitingPhaseStartedAt(null, "waiting", 1000)).toBe(1000);
    expect(latchWaitingPhaseStartedAt(1000, "waiting", 5000)).toBe(1000);
  });

  it("clears when chrome leaves waiting", () => {
    expect(latchWaitingPhaseStartedAt(1000, "thinking", 5000)).toBe(null);
    expect(latchWaitingPhaseStartedAt(null, "running", 5000)).toBe(null);
  });

  it("does not latch swarm-await as a provider-wait clock", () => {
    expect(latchWaitingPhaseStartedAt(null, "waiting", 1000, "awaiting_swarm")).toBe(null);
    expect(latchWaitingPhaseStartedAt(1000, "waiting", 5000, "awaiting_swarm")).toBe(null);
    expect(latchWaitingPhaseStartedAt(null, "waiting", 1000, "thinking")).toBe(1000);
  });

  it("does not keep a wait stamp from before this busy period", () => {
    // busyNow freezes at the last idle tick. A new send then latches that
    // stale now on frame 1; frame 2 must not treat it as "waiting 44s".
    const staleNow = 1_000;
    const sendAt = 45_000;
    const first = latchWaitingPhaseStartedAt(null, "waiting", staleNow, "thinking", null);
    expect(first).toBe(staleNow);
    expect(latchWaitingPhaseStartedAt(first, "waiting", sendAt, "thinking", sendAt)).toBe(sendAt);
  });
});

describe("quietWorkingCueVisible / turnHasVisibleBusySurface (no idle flicker)", () => {
  it("shows when busy with no investigation fold yet (pre-tool waiting)", () => {
    // User message only — Investigating fold has not appeared; quiet cue is
    // the sole under-transcript busy signal until tools/activity start.
    const items: Item[] = [msg("user", "audit")];
    expect(turnHasLiveInvestigation(items, true)).toBe(false);
    expect(turnHasVisibleBusySurface(items)).toBe(false);
    expect(quietWorkingCueVisible(items, "thinking", false, false, true)).toBe(true);
    expect(quietWorkingCueVisible(items, "executing", false, false, true)).toBe(true);
  });

  it("hides across tool gaps when Investigating fold is already live", () => {
    // Card finished, next tool not started, loop still open — Investigating
    // header stays sticky; under-fold "Still working…" must not blink in.
    const items: Item[] = [
      msg("user", "audit"),
      card("1", "server.py", "read_file", false),
    ];
    expect(turnHasLiveInvestigation(items, true)).toBe(true);
    expect(turnHasVisibleBusySurface(items)).toBe(false);
    expect(quietWorkingCueVisible(items, "thinking", false, false, true)).toBe(false);
    expect(quietWorkingCueVisible(items, "executing", false, false, true)).toBe(false);
  });

  it("hides while a running card owns the busy surface", () => {
    const items: Item[] = [
      msg("user", "audit"),
      card("1", "server.py", "read_file", true),
    ];
    expect(turnHasVisibleBusySurface(items)).toBe(true);
    expect(turnHasLiveInvestigation(items, true)).toBe(true);
    expect(quietWorkingCueVisible(items, "executing", false, false, true)).toBe(false);
  });

  it("hides while thinking or assistant text streams", () => {
    const thinkItems: Item[] = [
      msg("user", "go"),
      { kind: "thinking", text: "hm", streaming: true },
    ];
    expect(quietWorkingCueVisible(thinkItems, "thinking", false, false)).toBe(false);
    const streamItems: Item[] = [
      msg("user", "go"),
      msg("assistant", "partial…", true),
    ];
    expect(quietWorkingCueVisible(streamItems, "streaming", false, false)).toBe(false);
  });

  it("hides on tool_prep (Investigating placeholder already shows)", () => {
    const items: Item[] = [
      msg("user", "go"),
      { kind: "tool_prep", name: "grep" },
    ];
    expect(quietWorkingCueVisible(items, "thinking", false, false)).toBe(false);
  });

  it("hides when idle/done, compacting, or the busy footer is up", () => {
    const items: Item[] = [
      msg("user", "audit"),
      card("1", "server.py", "read_file", false),
    ];
    expect(quietWorkingCueVisible(items, "idle", false, false)).toBe(false);
    expect(quietWorkingCueVisible(items, "done", false, false)).toBe(false);
    expect(quietWorkingCueVisible(items, "thinking", true, false)).toBe(false);
    // Busy footer shown — cue stays off even with no live investigation /
    // visible surface (loop closed, finished cards only).
    expect(quietWorkingCueVisible(items, "thinking", false, true, false)).toBe(false);
  });

  it("only inspects the current turn (prior-turn cards do not suppress)", () => {
    const items: Item[] = [
      msg("user", "first"),
      card("old", "a.ts", "read_file", true),
      msg("assistant", "done"),
      msg("user", "second"),
    ];
    expect(turnHasVisibleBusySurface(items)).toBe(false);
    expect(turnHasLiveInvestigation(items, true)).toBe(false);
    expect(quietWorkingCueVisible(items, "thinking", false, false, true)).toBe(true);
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

  it("collapses a sealed finale onto a still-streaming prior with the same text", () => {
    const items: Item[] = [
      msg("user", "hi"),
      msg("assistant", "partial answer", true),
      msg("assistant", "partial answer done"),
    ];
    const out = deduplicateAssistantNarration(items);
    const assistants = out.filter((i) => i.kind === "msg" && i.msg.role === "assistant");
    expect(assistants).toHaveLength(1);
    if (assistants[0].kind === "msg") {
      expect(assistants[0].msg.text).toBe("partial answer done");
      expect(assistants[0].msg.streaming).toBeFalsy();
    }
  });

  it("does not collapse two open streaming bubbles", () => {
    const items: Item[] = [
      msg("user", "hi"),
      msg("assistant", "partial answer", true),
      msg("assistant", "partial answer done", true),
    ];
    const out = deduplicateAssistantNarration(items);
    expect(out.filter((i) => i.kind === "msg" && i.msg.role === "assistant")).toHaveLength(2);
  });
});

describe("tool card CLI input + stale running", () => {
  it("maps kinds to CLI field keys", () => {
    expect(toolInputFieldKey("read_file")).toBe("path");
    expect(toolInputFieldKey("run_command")).toBe("command");
    expect(toolInputFieldKey("search_codegraph")).toBe("query");
    expect(toolInputFieldKey("web_fetch")).toBe("url");
  });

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

  it("skips null/None placeholder goals when resolving CLI input", () => {
    expect(
      resolveCardCliInput({
        kind: "run_command",
        goal: "null",
        goals: ["None"],
      }),
    ).toBe("");
    expect(
      resolveCardCliInput({
        kind: "run_command",
        goal: "null",
        goals: ["rg TODO"],
      }),
    ).toBe("rg TODO");
  });

  it("treats running+result as settled for non-dispatch tools", () => {
    expect(
      cardEffectivelyRunning({
        running: true,
        result: { num: 1 } as { job_id?: string; status?: string },
      }),
    ).toBe(false);
    expect(
      cardEffectivelyRunning({
        running: true,
        result: { job_id: "j1", status: "pending" },
      }),
    ).toBe(true);
    expect(
      cardEffectivelyRunning({
        running: true,
        result: { job_id: "j1", status: "complete" },
      }),
    ).toBe(false);
    expect(
      cardEffectivelyRunning({
        running: true,
        result: { job_id: "j1", status: "timeout" },
      }),
    ).toBe(false);
    expect(
      cardEffectivelyRunning({
        running: true,
        result: { job_id: "j1", status: "ok" },
      }),
    ).toBe(false);
    expect(cardHasDurableJob({ result: { job_id: "j1", status: "pending" } })).toBe(true);
  });

  it("does not pin live investigation chrome on durable jobs after pilot closes", () => {
    const items: Item[] = [
      msg("user", "go"),
      {
        kind: "card",
        card: {
          id: "bg",
          goal: "pytest",
          cwd: null,
          kind: "run_command",
          running: true,
          open: false,
          result: { job_id: "local-cmd-1", status: "pending" },
        },
      },
    ];
    expect(turnHasLiveInvestigation(items, true)).toBe(true);
    expect(turnHasLiveInvestigation(items, false)).toBe(false);
    expect(turnHasVisibleBusySurface(items)).toBe(false);
  });

  it("deriveBusyProgress ignores stale running after result", () => {
    const items: Item[] = [
      msg("user", "audit"),
      {
        kind: "card",
        card: {
          id: "r1",
          goal: "a.py",
          cwd: null,
          kind: "read_file",
          running: true,
          open: false,
          result: {
            num: 1,
            types: ["READ"],
            artifacts: [{ type: "READ", headline: "Read 10 chars" }],
          },
        },
      },
    ];
    const p = deriveBusyProgress(items, "executing", 5_000);
    // Answer not complete, but no effectively-running card — not "running read file".
    expect(p.label.toLowerCase()).not.toContain("read file");
  });
});

describe("flat activity rows", () => {
  it("keeps one row per tool and joins only consecutive thoughts and finished swarms", () => {
    type Row = { k: "card" | "think" | "swarm_done" };
    const rows = partitionActivityRows<Row>(
      [{ k: "card" }, { k: "think" }, { k: "think" }, { k: "card" }, { k: "card" }, { k: "swarm_done" }, { k: "swarm_done" }],
      (r) => ({ isThinking: r.k === "think", isTerminalSwarmPending: r.k === "swarm_done" }),
    );
    expect(rows.map((r) => r.kind)).toEqual(["item", "thought", "item", "item", "swarms"]);
  });

  it("leaves a single finished swarm as its own row", () => {
    const rows = partitionActivityRows(["swarm"], () => ({ isThinking: false, isTerminalSwarmPending: true }));
    expect(rows).toEqual([{ kind: "item", item: "swarm", index: 0 }]);
  });
});

describe("joinThoughtFoldText", () => {
  const phrase =
    "The user is greeting me again. This is a simple greeting — no tool calls needed. I'll respond briefly and warmly.";

  it("collapses a Completions-replayed thought paragraph in the fold", () => {
    expect(joinThoughtFoldText([phrase, phrase])).toBe(phrase);
    expect(joinThoughtFoldText([`${phrase}\n\n${phrase}`])).toBe(phrase);
    expect(joinThoughtFoldText([phrase, `${phrase}\n`])).toBe(phrase);
  });

  it("keeps two different thought phases", () => {
    expect(joinThoughtFoldText(["phase-one", "phase-two"])).toBe(
      "phase-one\n\nphase-two",
    );
  });
});

describe("foldWorkDurationMs", () => {
  it("uses the live busy clock when it outruns recorded tool slices", () => {
    expect(foldWorkDurationMs({
      fromItems: 7_000,
      busyElapsedMs: 11 * 60_000 + 22_000,
      isLiveFold: true,
    })).toBe(11 * 60_000 + 22_000);
  });

  it("keeps prior-fold item sums off the current turn clock", () => {
    expect(foldWorkDurationMs({
      fromItems: 7_000,
      busyElapsedMs: 11 * 60_000,
      isLiveFold: false,
    })).toBe(7_000);
  });

  it("remembers the live wall-clock so a prior fold does not snap to a 1s slice", () => {
    const wall = 6 * 60_000 + 22_000;
    const live = resolveSealedWorkMs({
      fromItems: 1000,
      busyElapsedMs: wall,
      isLiveFold: true,
      rememberedMs: null,
      hasVisibleWork: true,
    });
    expect(live.durationMs).toBe(wall);
    expect(live.rememberMs).toBe(wall);

    const prior = resolveSealedWorkMs({
      fromItems: 1000,
      busyElapsedMs: 1000,
      isLiveFold: false,
      rememberedMs: live.rememberMs,
      hasVisibleWork: true,
    });
    expect(prior.durationMs).toBe(wall);
    expect(prior.rememberMs).toBe(wall);
  });

  it("falls back to item sums when the live clock is missing", () => {
    expect(activityWorkDurationMs([
      { kind: "thinking", duration_ms: 2_000 },
      { kind: "card", card: { result: { duration_ms: 5_000 } } },
    ])).toBe(7_000);
    expect(foldWorkDurationMs({
      fromItems: 7_000,
      busyElapsedMs: null,
      isLiveFold: true,
    })).toBe(7_000);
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

  it("keeps stream order when the turn was stopped", () => {
    // Regression: Stop moved the Thought row above the message the user saw first.
    expect(kinds(hoistCardsBeforeTrailingFinals(base(), { stopped: true }))).toEqual([
      "msg:user", "msg:assistant", "thinking",
    ]);
  });

  it("keeps stream order on reload of a stopped turn", () => {
    const items: Item[] = [...base(), { kind: "turn_terminal", cause: "user_stop", state: "stopped", text: "Stopped." }];
    expect(kinds(hoistCardsBeforeTrailingFinals(items))).toEqual([
      "msg:user", "msg:assistant", "thinking", "turn_terminal",
    ]);
  });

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
