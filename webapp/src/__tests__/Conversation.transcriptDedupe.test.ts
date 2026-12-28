import { describe, expect, it } from "vitest";
import { dedupeDisplayItems, mergeTranscriptItems, shouldPreferLocalTranscript, transcriptFingerprint, transcriptResponseToItems } from "../components/Conversation";
import type { Item } from "../components/TranscriptList";

function card(id: string, goal = "g"): Item {
  return {
    kind: "card",
    card: { id, goal, cwd: null, kind: "write_file", running: false, open: false },
  };
}

function msg(role: "user" | "assistant", text: string): Item {
  return { kind: "msg", msg: { role, text } };
}

describe("dedupeDisplayItems", () => {

  it("collapses interleaved poll/SSE duplicate tool rows by tool call id", () => {
    // Abnormal re-render churn: SSE running card, poll completed card, then
    // another SSE echo of the same id — must be one row, preferring completed.
    const items: Item[] = [
      msg("user", "go"),
      {
        kind: "card",
        card: {
          id: "tool-42",
          goal: "pytest",
          cwd: null,
          kind: "run_command",
          running: true,
          open: false,
        },
      },
      msg("assistant", "running tests"),
      {
        kind: "card",
        card: {
          id: "tool-42",
          goal: "pytest",
          cwd: null,
          kind: "run_command",
          running: false,
          open: false,
          result: { adapter: "local", duration_ms: 40 },
        },
      },
      {
        kind: "card",
        card: {
          id: "tool-42",
          goal: "pytest",
          cwd: null,
          kind: "run_command",
          running: true,
          open: false,
        },
      },
    ];
    const out = dedupeDisplayItems(items);
    const cards = out.filter((i) => i.kind === "card") as Extract<Item, { kind: "card" }>[];
    expect(cards).toHaveLength(1);
    expect(cards[0].card.id).toBe("tool-42");
    expect(cards[0].card.running).toBe(false);
    expect(cards[0].card.result?.duration_ms).toBe(40);
  });

  it("mergeTranscriptItems takes the longer stored text of a message that does not stream", () => {
    const reply = (text: string, streaming = false): Item => ({ kind: "msg", msg: { role: "assistant", id: "m1", text, streaming } });
    const text = (local: Item) => {
      const merged = mergeTranscriptItems([msg("user", "go"), local, card("c1")], [msg("user", "go"), reply("part and end")]);
      return merged.flatMap((i) => (i.kind === "msg" ? [i.msg.text] : []))[1];
    };
    expect(text(reply("part"))).toBe("part and end");
    expect(text(reply("part", true))).toBe("part");
  });

  it("mergeTranscriptItems keeps each call of a model that repeats one call id", () => {
    const call = (id: string): Item => {
      const it = card(id) as Extract<Item, { kind: "card" }>;
      return { ...it, card: { ...it.card, call_id: "read_file:0" } };
    };
    const only = (items: Item[]) => items.flatMap((i) => (i.kind === "card" ? [i.card.id] : []));
    const local: Item[] = [msg("user", "go"), call("read_file:0"), card("x1"), card("x2"), card("x3")];
    const remote: Item[] = [msg("user", "go"), call("read_file:0"), call("read_file:0~2"), call("read_file:0~3")];
    expect(shouldPreferLocalTranscript(local, remote)).toBe(true);
    expect(only(mergeTranscriptItems(local, remote))).toEqual(
      expect.arrayContaining(["read_file:0", "read_file:0~2", "read_file:0~3", "x3"]),
    );
  });
});

describe("transcriptFingerprint", () => {

  it("keeps bounded deterministic ordering for path and job id lists", () => {
    const a: Item[] = [{
      kind: "swarm_result",
      job_id: "local-1",
      applied: true,
      files: ["b.py", "a.py"],
      summary: "ok",
      error: null,
      invalidated_paths: ["z.py", "a.py"],
    }, {
      kind: "swarm_pending",
      job_ids: ["j2", "j1"],
      objective: "ship",
      status: "running",
      terminal_job_ids: ["j2", "j1"],
    }];
    const b: Item[] = [{
      kind: "swarm_result",
      job_id: "local-1",
      applied: true,
      files: ["a.py", "b.py"],
      summary: "ok",
      error: null,
      invalidated_paths: ["a.py", "z.py"],
    }, {
      kind: "swarm_pending",
      job_ids: ["j1", "j2"],
      objective: "ship",
      status: "running",
      terminal_job_ids: ["j1", "j2"],
    }];
    expect(transcriptFingerprint(a)).toBe(transcriptFingerprint(b));
  });
});

describe("transcriptResponseToItems", () => {

  it("hydrate+dedupe: later environment_fingerprint/acceptance_criteria clear prior", () => {
    const items = transcriptResponseToItems({
      display: [
        {
          type: "swarm_result",
          job_id: "local-1",
          applied: true,
          files: [],
          summary: "reused",
          error: null,
          reuse_status: "reused",
          source_job_id: "local-src",
          reuse_reason: "fingerprint_match",
          environment_fingerprint: "env-old",
          acceptance_criteria: ["old criterion"],
          validation_fingerprint: "fp-old",
        },
        {
          type: "swarm_result",
          job_id: "local-1",
          applied: false,
          files: [],
          summary: "fresh after environment_changed",
          error: null,
          reuse_status: "fresh",
          source_job_id: "",
          reuse_reason: "environment_changed",
          environment_fingerprint: "",
          acceptance_criteria: [],
          validation_fingerprint: "",
        },
      ],
    });
    expect(items).toHaveLength(1);
    const row = items[0] as Extract<Item, { kind: "swarm_result" }>;
    expect(row).toMatchObject({
      reuse_status: "fresh",
      reuse_reason: "environment_changed",
      environment_fingerprint: "",
      acceptance_criteria: [],
      validation_fingerprint: "",
      source_job_id: "",
    });
  });
});

describe("shouldPreferLocalTranscript / mergeTranscriptItems", () => {

  it("equal card counts take remote but keep a still-pending approval card", () => {
    const hash = "c".repeat(64);
    const local: Item[] = [
      card("run-1"),
      {
        kind: "command_approval",
        id: "call-1",
        command: "ssh prod reboot",
        commandHash: hash,
        sessionId: "s1",
        workspaceRoot: "/repo",
        category: "remote",
        reason: "ssh",
        matched: "ssh",
        status: "pending",
      },
    ];
    const remote: Item[] = [
      {
        kind: "card",
        card: {
          id: "run-1",
          goal: "g-run-1",
          cwd: null,
          kind: "read_file",
          running: false,
          open: false,
          result: { adapter: "local", duration_ms: 3 },
        },
      },
    ];
    expect(shouldPreferLocalTranscript(local, remote)).toBe(false);
    const merged = mergeTranscriptItems(local, remote);
    expect(merged.some((i) => i.kind === "command_approval" && i.status === "pending")).toBe(true);
    const c = merged.find((i) => i.kind === "card") as Extract<Item, { kind: "card" }>;
    expect(c.card.result?.duration_ms).toBe(3);
  });

  it("prefer-local splice preserves pre-tool narration before missing call_id cards", () => {
    const local: Item[] = [
      msg("user", "prior"),
      card("prior-extra", "x"),
      card("prior-extra-2", "y"),
      msg("assistant", "prior done"),
      msg("user", "now"),
      msg("assistant", "Checking next."),
      msg("assistant", "Done."),
    ];
    const remote: Item[] = [
      msg("user", "prior"),
      msg("assistant", "prior done"),
      msg("user", "now"),
      msg("assistant", "Checking next."),
      {
        kind: "card",
        card: {
          id: "call-n",
          goal: "n.ts",
          cwd: null,
          kind: "Read",
          running: false,
          open: false,
          call_id: "call-n",
          result: { status: "complete" },
        },
      },
      msg("assistant", "Done."),
    ];
    expect(shouldPreferLocalTranscript(local, remote)).toBe(true);
    const merged = mergeTranscriptItems(local, remote);
    const current = merged.slice(
      merged.findIndex((i) => i.kind === "msg" && i.msg.role === "user" && i.msg.text === "now"),
    );
    const surface = current.map((i) => {
      if (i.kind === "card") return `card:${i.card.call_id || i.card.id}`;
      if (i.kind === "msg") return `msg:${i.msg.role}:${i.msg.text}`;
      return i.kind;
    });
    expect(surface).toEqual([
      "msg:user:now",
      "msg:assistant:Checking next.",
      "card:call-n",
      "msg:assistant:Done.",
    ]);
  });

  it("prefer-local still corrects remote authoritative swarm_result provenance", () => {
    // Extra local cards force prefer-local; remote must still correct reuse fields.
    const local: Item[] = [
      msg("user", "go"),
      card("extra-a", "local-only"),
      card("extra-b", "local-only-2"),
      {
        kind: "swarm_result",
        job_id: "local-1",
        applied: true,
        files: [],
        summary: "partial reuse",
        error: null,
        reuse_status: "partial",
        source_job_id: "local-src",
        reuse_reason: "subset_invalidated",
        invalidated_paths: ["harness/auth.py"],
        validation_fingerprint: "fp-old",
      },
    ];
    const remote: Item[] = [
      msg("user", "go"),
      {
        kind: "swarm_result",
        job_id: "local-1",
        applied: false,
        files: [],
        summary: "corrected fresh failure",
        error: "swarm findings are thin",
        reuse_status: "fresh",
        source_job_id: "",
        reuse_reason: "",
        invalidated_paths: [],
        validation_fingerprint: "",
      },
    ];
    expect(shouldPreferLocalTranscript(local, remote)).toBe(true);
    const merged = mergeTranscriptItems(local, remote);
    expect(merged.filter((i) => i.kind === "card")).toHaveLength(2);
    const result = merged.find((i) => i.kind === "swarm_result") as Extract<
      Item,
      { kind: "swarm_result" }
    >;
    expect(result).toMatchObject({
      job_id: "local-1",
      applied: false,
      reuse_status: "fresh",
      source_job_id: "",
      reuse_reason: "",
      invalidated_paths: [],
      validation_fingerprint: "",
      error: "swarm findings are thin",
    });
  });

  it("prefer-local terminalizes remote authoritative swarm_pending by identity", () => {
    const local: Item[] = [
      msg("user", "go"),
      card("extra-1", "x"),
      card("extra-2", "y"),
      {
        kind: "swarm_pending",
        job_ids: ["a", "b"],
        objective: "wave",
        status: "running",
        resolved: false,
        terminal_job_ids: [],
      },
    ];
    const remote: Item[] = [
      msg("user", "go"),
      {
        kind: "swarm_pending",
        job_ids: ["b", "a"],
        objective: "wave",
        status: "failed",
        resolved: true,
        terminal_job_ids: ["a", "b"],
      },
    ];
    expect(shouldPreferLocalTranscript(local, remote)).toBe(true);
    const merged = mergeTranscriptItems(local, remote);
    expect(merged.filter((i) => i.kind === "card")).toHaveLength(2);
    const pending = merged.filter((i) => i.kind === "swarm_pending");
    expect(pending).toHaveLength(1);
    expect(pending[0]).toMatchObject({
      job_ids: ["a", "b"],
      status: "failed",
      resolved: true,
      terminal_job_ids: ["a", "b"],
    });
  });
});
