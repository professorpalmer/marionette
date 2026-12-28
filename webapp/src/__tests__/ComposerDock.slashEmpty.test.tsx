/**
 * Regression: slash picker must show an empty-state when slashSearch is open
 * but slashMenu returns zero hits (parity with @mention no-matches).
 */
import { createRef } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import ComposerDock from "../components/conversation/ComposerDock";
import { OPEN_ONBOARDING_EVENT } from "../lib/sessionNav";
import type { Config } from "../lib/api";

vi.mock("../lib/api", () => ({
  api: {},
}));
vi.mock("../components/PilotPicker", () => ({
  default: () => <div data-testid="pilot-picker" />,
}));
vi.mock("../components/conversation/WorkspaceChip", () => ({
  default: () => <div data-testid="workspace-chip" />,
}));

const noop = () => {};

function renderDock(slashSearch: string | null, config: Config | null = null, handleComposerBlur: () => void = noop) {
  return render(
    <ComposerDock
      config={config}
      taRef={createRef<HTMLTextAreaElement>()}
      input={slashSearch !== null ? `/${slashSearch}` : ""}
      auto={false}
      plan={false}
      composerBusy={false}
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
      slashSearch={slashSearch}
      selectedSlashIndex={0}
      allSlashCommands={[
        { cmd: "/help", desc: "Show help" },
        { cmd: "/clear", desc: "Clear transcript" },
        { cmd: "/refine", desc: "Propose a refine", visibility: "expert" },
      ]}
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
      handleComposerBlur={handleComposerBlur}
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
    />,
  );
}

describe("ComposerDock with no model", () => {
  const noKey = { driver: "qwen3-coder-30b", reach: "openrouter", budget: 0, pilot_ready: false } as Config;

  it("shows Connect a model in place of a fallback model name", () => {
    const onboarding = vi.fn();
    window.addEventListener(OPEN_ONBOARDING_EVENT, onboarding);
    renderDock(null, noKey);
    expect(screen.queryByTestId("pilot-picker")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Connect a model" }));
    expect(onboarding).toHaveBeenCalledTimes(1);
    window.removeEventListener(OPEN_ONBOARDING_EVENT, onboarding);
  });
});
