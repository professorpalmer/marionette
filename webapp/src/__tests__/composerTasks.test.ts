import { describe, expect, it } from "vitest";
import { buildComposerTasks, taskProgress } from "../lib/composerTasks";
import type { Job } from "../lib/api";

const job = (id: string, status: string, session_id: string, tasks: Job["tasks"]): Job => ({
  id,
  goal: id,
  status,
  session_id,
  tasks,
});

describe("buildComposerTasks + progress", () => {

  it("shows the role and a short stem, not the shared swarm brief", () => {
    const brief = "Determine the exact current steps for configuring Marionette to use OrcaRouter's OpenAI-compatible API.";
    const tasks = buildComposerTasks(job("j", "running", "sess-1", [
      { id: "1", role: "explore", instruction: brief, status: "running", adapter: "x" },
      { id: "2", role: "decision-explainer", instruction: brief, status: "pending", adapter: "x" },
    ]));
    expect(tasks.map((t) => t.content)).toEqual(["explore", "decision explainer"]);
    expect(tasks.every((t) => !t.summary)).toBe(true);
    expect(tasks[0].detail).toBe(brief);
  });

  it("paints degraded workers instead of clean-green complete", () => {
    const tasks = buildComposerTasks({
      id: "j",
      goal: "audit",
      status: "complete",
      session_id: "sess-1",
      tasks: [
        { id: "ok", role: "impl", instruction: "ship", status: "complete", adapter: "x" },
        { id: "deg", role: "review", instruction: "review", status: "complete", adapter: "x" },
      ],
      artifacts: [
        { type: "verification", headline: "review", task_id: "deg", result: "degraded", failure: "capability" },
      ],
    } as Job);
    expect(tasks[0].state).toBe("completed");
    expect(tasks[1].state).toBe("degraded");
    expect(taskProgress(tasks)).toEqual({ done: 2, total: 2 });
  });

  it("prefers terminal_receipt child status when projecting workers", () => {
    const swarm = {
      ...job("job_receipt", "completed", "sess-1", [
        { id: "w1", role: "explore", instruction: "a", status: "pending", adapter: "x" },
        { id: "w2", role: "review", instruction: "b", status: "pending", adapter: "x" },
      ]),
      terminal_receipt: {
        status: "completed",
        children: [
          { id: "w1", status: "completed" },
          { id: "w2", status: "failed" },
        ],
      },
    } as Job;
    const tasks = buildComposerTasks(swarm);
    expect(tasks.map((t) => t.state)).toEqual(["completed", "failed"]);
  });
});
