import { describe, expect, it } from "vitest";
import { litTodoContents, liveJobTodoLabels } from "../lib/composerTodos";
import type { Job } from "../lib/api";
import type { SessionTodoItem, SessionTodoSnapshot } from "../lib/api";

const task = (content: string, status: SessionTodoItem["status"]): SessionTodoItem => ({
  content,
  status,
});

describe("composerTodos", () => {

  it("lights only the running wave when one implement job is live", () => {
    const jobs = [
      {
        id: "j-wave-1b",
        goal: "WAVE 1B (Part 1 - Actions only)",
        status: "running",
        session_id: "sess-1",
        role: "implement",
        tasks: [
          { id: "t1", role: "implement", instruction: "Implement station management server actions", status: "running" },
          { id: "t2", role: "implement", instruction: "Implement dedicated live spectator TV", status: "pending" },
          { id: "t3", role: "implement", instruction: "Implement versioned ruleset validator", status: "pending" },
        ],
      },
    ] as Job[];
    const snapshot: SessionTodoSnapshot = {
      phases: [
        {
          name: "Wave 1 — Station & Stadium Operations",
          tasks: [
            task("Ship station inventory read path", "completed"),
            task("Implement station management server actions", "in_progress"),
            task("Validate station ops", "pending"),
          ],
        },
        {
          name: "Wave 2 — Live Spectator",
          tasks: [
            task("Implement dedicated live spectator TV", "pending"),
            task("Validate spectator display", "pending"),
          ],
        },
        {
          name: "Wave 3 — Ruleset",
          tasks: [task("Implement versioned ruleset validator", "pending")],
        },
        {
          name: "Tasks",
          tasks: [task("implement (agentic) WAVE 1B (Part 1 - Actions only):", "pending")],
        },
      ],
    };
    expect(liveJobTodoLabels(jobs, "sess-1")).toEqual([
      "WAVE 1B (Part 1 - Actions only)",
      "Implement station management server actions",
    ]);
    expect([...litTodoContents(snapshot, liveJobTodoLabels(jobs, "sess-1"))]).toEqual([
      "Implement station management server actions",
    ]);
  });
});
