import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import {
  TranscriptList,
  type CommandApprovalItem,
} from "../components/TranscriptList";

function pendingApproval(overrides: Partial<CommandApprovalItem> = {}): CommandApprovalItem {
  return {
    kind: "command_approval",
    id: "call-1",
    actionId: "call-1",
    approvalId: "approval-1",
    command: "ssh prod reboot",
    commandHash: "a".repeat(64),
    sessionId: "session-a",
    workspaceRoot: "/workspace/a",
    category: "remote-shell",
    reason: "remote command execution",
    matched: "ssh",
    status: "pending",
    ...overrides,
  };
}

function renderApproval(
  item: CommandApprovalItem = pendingApproval(),
  onCommandApproval = vi.fn(),
) {
  render(
    <TranscriptList
      items={[item]}
      status="done"
      compactingStatus={null}
      editingIndex={null}
      auto
      plan={false}
      turnOpen={false}
      scrollContainerRef={{ current: null }}
      onEditMessage={vi.fn()}
      onExecuteSend={vi.fn()}
      onImageClick={vi.fn()}
      onSetCard={vi.fn()}
      onExecutePlan={vi.fn()}
      onCommandApproval={onCommandApproval}
    />,
  );
  return onCommandApproval;
}

describe("full-auto command approval card", () => {

  it("shows hidden code points in the command it asks about", () => {
    const decide = renderApproval(pendingApproval({
      command: "ssh prod\u202E reboot",
      suggestedAmendment: "ssh\u200b prod uptime",
    }));

    expect(screen.getByText("ssh prod\\u{202E} reboot")).toBeTruthy();
    expect(screen.getByText("ssh\\u{200B} prod uptime")).toBeTruthy();
    expect(decide).not.toHaveBeenCalled();
  });

  it("sends the exact pending item for approval", () => {
    const decide = renderApproval();

    fireEvent.click(screen.getByRole("button", { name: "Approve once and retry" }));

    expect(decide).toHaveBeenCalledWith(
      expect.objectContaining({
        commandHash: "a".repeat(64),
        sessionId: "session-a",
        workspaceRoot: "/workspace/a",
      }),
      true,
    );
  });

  it("supports rejection without retrying", () => {
    const decide = renderApproval();

    fireEvent.click(screen.getByRole("button", { name: "Reject" }));

    expect(decide).toHaveBeenCalledWith(expect.any(Object), false);
  });
});
