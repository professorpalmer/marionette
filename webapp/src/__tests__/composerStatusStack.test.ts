import { describe, expect, it } from "vitest";
import { buildComposerStatusStackRows } from "../components/conversation/composerStatusStackData";
import type { Job } from "../lib/api";

describe("composerStatusStack", () => {
  it("filters to owned jobs and ignores session-only commands", () => {
    const now = Date.parse("2026-08-23T12:00:00Z");
    const rows = buildComposerStatusStackRows({
      nowMs: now,
      swarmJobs: [
        {
          id: "job_abc123def456",
          goal: "Audit composer stack",
          source: "harness",
          status: "running",
          updated_at: now - 1000,
        } as any,
        {
          id: "job_zzz999yyy888",
          goal: "CLI noise",
          source: "cli",
          status: "running",
          updated_at: now - 1000,
        } as any,
        {
          id: "job_failed000001",
          goal: "Old failed job",
          source: "harness",
          status: "failed",
          updated_at: now - 13_000,
        } as any,
      ],
      commandSessions: [
        {
          id: "cmd-1",
          command: "pytest -q",
          output: "running...",
          state: "running",
          updatedAt: now - 500,
        },
        {
          id: "cmd-2",
          command: "npm test",
          output: "done",
          state: "done",
          updatedAt: now - 5_000,
        },
        {
          id: "cmd-3",
          command: "pnpm lint",
          output: "failed",
          state: "failed",
          updatedAt: now - 13_000,
        },
      ],
    });

    expect(rows.map((row) => row.id)).toEqual(["job_abc123def456"]);
    expect(rows[0]).toMatchObject({
      kind: "swarm",
      state: "running",
      label: "Audit composer stack",
    });
  });

  it("hides leftover Term rows from another chat on a New session", () => {
    const now = Date.parse("2026-08-23T12:00:00Z");
    const rows = buildComposerStatusStackRows({
      nowMs: now,
      sessionId: "sess-new",
      swarmJobs: [
        {
          id: "local-cmd-foreign",
          goal: "git checkout -- tsconfig.json",
          source: "harness",
          status: "completed",
          session_id: "sess-old",
          updated_at: now - 1000,
          job_kind: "run_command",
          command_preview: "git checkout -- tsconfig.json",
        } as any,
        {
          id: "local-cmd-here",
          goal: "echo hi",
          source: "harness",
          status: "running",
          session_id: "sess-new",
          updated_at: now - 1000,
          job_kind: "run_command",
          command_preview: "echo hi",
        } as any,
        {
          id: "local-cmd-cli",
          goal: "cursor leftover",
          source: "cli",
          status: "running",
          session_id: "sess-new",
          updated_at: now - 1000,
          job_kind: "run_command",
          command_preview: "cursor leftover",
        } as any,
      ],
      commandSessions: [
        {
          id: "leftover-index",
          command: "sqliteTable tournaments slug",
          output: "done",
          state: "done",
          updatedAt: now - 500,
          sessionId: "sess-old",
        },
        {
          id: "orphan-index",
          command: "git status --short",
          output: "done",
          state: "done",
          updatedAt: now - 500,
        },
      ],
    });
    expect(rows.map((row) => row.id)).toEqual(["local-cmd-here"]);
    expect(rows[0]).toMatchObject({ kind: "terminal", command: "echo hi" });
  });

  it("lets a matching running session overlay a recent blank command job", () => {
    const now = Date.parse("2026-08-23T12:00:00Z");
    const rows = buildComposerStatusStackRows({
      nowMs: now,
      swarmJobs: [{
        id: "local-cmd-blank-live",
        goal: "sleep 999",
        source: "harness",
        status: "",
        updated_at: now - 1000,
        job_kind: "run_command",
        command_preview: "sleep 999",
      } satisfies Job],
      commandSessions: [{
        id: "local-cmd-blank-live",
        command: "sleep 999",
        output: "still going",
        state: "running",
        updatedAt: now - 200,
      }],
    });
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({
      id: "local-cmd-blank-live",
      state: "running",
      output: "still going",
    });
  });
});
