/**
 * Empty busy composer must not default to Steer. Stop is the only send-row
 * action until the operator types a redirect.
 */
import { createRef, type ComponentProps } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import ComposerDock from "../components/conversation/ComposerDock";

vi.mock("../lib/api", () => ({
  api: {},
}));
vi.mock("../components/conversation/WorkspaceChip", () => ({
  default: () => <div data-testid="workspace-chip" />,
}));

const noop = () => {};

function renderBusyDock(input: string, overrides: Partial<ComponentProps<typeof ComposerDock>> = {}) {
  return render(busyDock(input, overrides));
}

function busyDock(input: string, overrides: Partial<ComponentProps<typeof ComposerDock>> = {}) {
  return (
    <ComposerDock
      config={{ driver: "codex:gpt-6-astra", models: ["codex:gpt-6-astra"], model_labels: { "codex:gpt-6-astra": "GPT-6 Astra Long Model Name" }, reach: "local", budget: 1, reasoning_effort: "high" }}
      taRef={createRef<HTMLTextAreaElement>()}
      input={input}
      auto={false}
      plan={false}
      composerBusy={true}
      transcriptStale={false}
      wikiPrepared={null}
      memoryProposals={[]}
      distillNotice={null}
      queueItems={[]}
      queueDragIndex={null}
      queueDragOverIndex={null}
      editingIndex={null}
      canRevertEdit={false}
      editNotice={null}
      editBusy={false}
      showContextPanel={false}
      contextUsage={null}
      mentionSearch={null}
      filteredFiles={[]}
      filteredFolders={[]}
      symbolResults={[]}
      mentionListingCap={null}
      selectedFileIndex={0}
      codegraphStatus={null}
      slashSearch={null}
      selectedSlashIndex={0}
      allSlashCommands={[]}
      attachedImages={[]}
      isDragOver={false}
      uploadError={null}
      onSetWikiPrepared={noop}
      onSetMemoryProposals={noop}
      onSetDistillNotice={noop}
      onSetAuto={noop}
      onSetPlan={noop}
      onSetCanRevertEdit={noop}
      onSetEditNotice={noop}
      onSetShowContextPanel={noop}
      onSetSelectedFileIndex={noop}
      onSetSelectedSlashIndex={noop}
      onSetAttachedImages={noop}
      onSetUploadError={noop}
      onSetLightboxUrl={noop}
      setSafeTimeout={noop}
      fetchContextUsage={noop}
      handleQueueClearAll={noop}
      handleQueueDragStart={noop}
      handleQueueDragOver={noop}
      handleQueueDragLeave={noop}
      handleQueueDrop={noop}
      moveServerQueueItem={noop}
      handleQueueDragEnd={noop}
      handleQueueEdit={noop}
      handleQueueRemove={noop}
      handleComposerDragOver={noop}
      handleComposerDragLeave={noop}
      handleComposerDrop={noop}
      handleRevertEdit={noop}
      handleCancelEdit={noop}
      handleInputChange={noop}
      handleKeyDown={noop}
      handlePaste={noop}
      insertMention={noop}
      insertFolder={noop}
      insertSymbol={noop}
      insertCodebase={noop}
      showCodebaseMention={false}
      insertSlashCommand={noop}
      handleQueueAdd={noop}
      stop={noop}
      send={noop}
      {...overrides}
    />
  );
}

describe("ComposerDock busy chrome", () => {
  it("shows only Stop when the busy composer is empty", () => {
    renderBusyDock("");
    expect(screen.getByRole("button", { name: /stop/i })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /steer/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /interrupt/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /queue/i })).toBeNull();
  });
});

describe("ComposerDock session switch chrome", () => {
  it.each(["", "draft for the target session"])("shows a disabled Send, never Stop/Steer/Interrupt, while switching (input %j)", (input) => {
    renderBusyDock(input, { sessionSwitching: true });
    expect(screen.queryByRole("button", { name: /stop/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /steer/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /interrupt/i })).toBeNull();
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  });
});

describe("ComposerDock action preservation", () => {
  it.each([
    { auto: false, plan: false, label: "Send" },
    { auto: true, plan: false, label: "Run" },
    { auto: false, plan: true, label: "Plan" },
  ])("retains the idle $label branch and keyboard handler", ({ auto, plan, label }) => {
    const send = vi.fn();
    const handleKeyDown = vi.fn();
    renderBusyDock("do the work", { composerBusy: false, auto, plan, send, handleKeyDown });
    fireEvent.click(screen.getByRole("button", { name: label, exact: true }));
    expect(send).toHaveBeenCalledTimes(1);
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter", shiftKey: true });
    expect(handleKeyDown).toHaveBeenCalledTimes(1);
  });

  it("keeps mode toggles mutually exclusive", () => {
    const onSetAuto = vi.fn();
    const onSetPlan = vi.fn();
    renderBusyDock("", { onSetAuto, onSetPlan });
    fireEvent.click(screen.getByRole("button", { name: "Autopilot", exact: true }));
    const autoUpdater = onSetAuto.mock.calls[0][0];
    expect(autoUpdater(false)).toBe(true);
    expect(onSetPlan).toHaveBeenCalledWith(false);
    fireEvent.click(screen.getByRole("button", { name: "Plan mode", exact: true }));
    const planUpdater = onSetPlan.mock.calls.at(-1)?.[0];
    expect(planUpdater(false)).toBe(true);
    expect(onSetAuto).toHaveBeenCalledWith(false);
  });
});
