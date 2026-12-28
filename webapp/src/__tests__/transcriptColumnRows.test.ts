import { describe, expect, it } from "vitest";
import { columnRowKinds, type TranscriptColumnRowKind } from "../components/conversation/transcriptColumnRows";
import {
  groupAgentActivity,
  type GroupedItem,
  type Item,
} from "../components/TranscriptList";

const card: Item = {
  kind: "card",
  card: { id: "read-1", goal: "read file", running: false, open: false },
};

describe("columnRowKind presentation union (v0.9.319)", () => {
  it("maps grouped rows to the four main-column kinds", () => {
    const rows: GroupedItem[] = [
      { kind: "msg", msg: { role: "user", text: "hi" } },
      { kind: "activity_group", items: [card] },
      { kind: "command_approval", id: "a", command: "x", commandHash: "h", sessionId: "s", workspaceRoot: "/", category: "c", reason: "r", matched: "m", status: "pending" },
      { kind: "secret_request", id: "sr", label: "key", connector: "openai", field: "api_key", description: "", sessionId: "s", status: "pending" },
      { kind: "pending_review", id: "pr", summary: "held" },
      { kind: "steer", text: "try again" },
      { kind: "auth_failure", message: "denied", id: "af" },
      { kind: "turn_terminal", cause: "halt", state: "done", text: "stopped" },
    ];
    expect(columnRowKinds(rows)).toEqual([
      "msg",
      "activity",
      "question",
      "question",
      "file",
      "msg",
      "activity",
      "activity",
    ] satisfies TranscriptColumnRowKind[]);
  });
});

describe("groupAgentActivity union collapse (v0.9.319)", () => {

  it("keeps command_approval and secret_request as question rows", () => {
    const items: Item[] = [
      card,
      {
        kind: "command_approval",
        id: "appr-1",
        command: "rm -rf /",
        commandHash: "h",
        sessionId: "s",
        workspaceRoot: "/tmp",
        category: "destructive",
        reason: "needs a decision",
        matched: "rm",
        status: "pending",
      },
      {
        kind: "secret_request",
        id: "sec-1",
        label: "OpenAI key",
        connector: "openai",
        field: "api_key",
        description: "required",
        sessionId: "s",
        status: "pending",
      },
    ];
    const grouped = groupAgentActivity(items);
    expect(columnRowKinds(grouped)).toEqual(["activity", "question", "question"]);
  });
});
