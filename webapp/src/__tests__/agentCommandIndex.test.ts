import { describe, expect, it, beforeEach, vi } from "vitest";
import { listAgentCommandSessions, lookupAgentCommandSessionById, registerAgentCommandSession, _resetAgentCommandIndexForTests } from "../lib/agentCommandIndex";

describe("agentCommandIndex", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    _resetAgentCommandIndexForTests();
  });

  it("lists only the active chat when sessionId is passed", () => {
    registerAgentCommandSession({
      id: "old-chat",
      command: "git checkout -- tsconfig.json",
      state: "done",
      sessionId: "sess-old",
    });
    registerAgentCommandSession({
      id: "new-chat",
      command: "echo hi",
      state: "running",
      sessionId: "sess-new",
    });
    registerAgentCommandSession({
      id: "orphan",
      command: "git status",
      state: "done",
    });
    expect(listAgentCommandSessions("sess-new").map((s) => s.id)).toEqual(["new-chat"]);
    expect(listAgentCommandSessions("")).toEqual([]);
    expect(listAgentCommandSessions().map((s) => s.id).sort()).toEqual([
      "new-chat",
      "old-chat",
      "orphan",
    ]);
  });
});

describe("bounded command index", () => {
  beforeEach(() => _resetAgentCommandIndexForTests());

  it("keeps the newest commands and never evicts a running one", async () => {
    const { AGENT_COMMAND_INDEX_MAX, registerAgentCommandSession, lookupAgentCommandSessionById } = await import("../lib/agentCommandIndex");
    registerAgentCommandSession({ id: "live", command: "npm run dev" });
    for (let i = 0; i < AGENT_COMMAND_INDEX_MAX + 50; i++) {
      registerAgentCommandSession({ id: `c${i}`, command: `echo ${i}`, output: "x".repeat(100), state: "done" });
    }
    expect(lookupAgentCommandSessionById("live")?.state).toBe("running");
    expect(lookupAgentCommandSessionById("c0")).toBeNull();
    expect(lookupAgentCommandSessionById(`c${AGENT_COMMAND_INDEX_MAX + 49}`)).not.toBeNull();
  });
});
