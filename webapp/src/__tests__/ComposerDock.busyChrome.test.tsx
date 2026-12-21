/**
 * Empty busy composer must not default to Steer. Stop is the only send-row
 * action until the operator types a redirect.
 */
import { createRef, type ComponentProps } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import css from "../index.css?raw";
import postcss from "postcss";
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

  it("reveals Steer, Interrupt, and Queue once a redirect is typed", () => {
    renderBusyDock("pivot to auth");
    expect(screen.getByRole("button", { name: /steer/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /interrupt/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /queue/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /stop/i })).toBeInTheDocument();
  });

  it("keeps the composer as a solid panel island", () => {
    const { container } = renderBusyDock("");
    const dock = container.querySelector(".composer-dock");
    expect(dock).toHaveClass("bg-panel2/80");
    expect(dock?.className).not.toMatch(/shell-inset-glass/);
  });

  it("keeps send actions in a non-shrinking cluster so the picker can truncate", () => {
    const { container } = renderBusyDock("pivot to auth");
    expect(container.querySelector(".composer-toolbar")).toBeTruthy();
    expect(container.querySelector(".composer-toolbar-actions")).toBeTruthy();
    expect(container.querySelector(".composer-toolbar-send")).toBeTruthy();
    expect(container.querySelector(".pilot-picker-slot")).toBeTruthy();
    expect(screen.getByRole("button", { name: /queue/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /interrupt/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /steer/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /stop/i })).toBeInTheDocument();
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

describe("ComposerDock attached image thumbnails", () => {
  it("keeps the remaining thumbnail's DOM node when an earlier image is removed", () => {
    const a = { path: "input:s:a", name: "a.png", previewUrl: "blob:a" };
    const b = { path: "input:s:b", name: "b.png", previewUrl: "blob:b" };
    const view = renderBusyDock("", { attachedImages: [a, b] });
    const before = screen.getByRole("button", { name: "Preview b.png" });
    view.rerender(busyDock("", { attachedImages: [b] }));
    expect(screen.getByRole("button", { name: "Preview b.png" })).toBe(before);
  });
});

describe("ComposerDock picker layout and accessibility", () => {
  it.each([false, true])("shows mode pills with a visible label and on/off state %s", (pressed) => {
    renderBusyDock("", { auto: pressed, plan: pressed });
    for (const [name, label] of [["Autopilot", "Auto"], ["Plan mode", "Plan"]]) {
      const button = screen.getByRole("button", { name, exact: true });
      expect(button).toHaveAttribute("aria-pressed", String(pressed));
      expect(button).toHaveAttribute("data-state", pressed ? "on" : "off");
      expect(button.getAttribute("title")).toContain(pressed ? "is on" : "is off");
      expect(button.textContent).toBe(label);
      expect(button.querySelector("svg")).toBeTruthy();
    }
  });

  it("shows the pilot effort as its level only, with no worker control", () => {
    renderBusyDock("");
    fireEvent.click(screen.getByRole("button", { name: /GPT-6 Astra Long Model Name/ }));
    expect(screen.getByRole("dialog", { name: "Pilot model picker" })).toBeInTheDocument();
    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    const effort = screen.getByRole("button", { name: "Pilot reasoning: High" });
    expect(effort.textContent).toBe("High");
    fireEvent.click(effort);
    expect(screen.getByRole("menu", { name: "Reasoning effort picker" })).toBeInTheDocument();
    expect(screen.queryByText("Workers")).toBeNull();
  });

  it("keeps the picker content-sized so Queue/Interrupt/Steer stay on one row", () => {
    const root = postcss.parse(css);
    const declarations = (selector: string) => {
      const result: Record<string, string> = {};
      root.walkRules(selector, rule => { rule.walkDecls(decl => { result[decl.prop] = decl.value; }); });
      return result;
    };
    expect(declarations(".composer-dock")["container-type"]).toBe("inline-size");
    expect(declarations(".pilot-picker-slot")["max-width"]).toBeUndefined();
    expect(declarations(".pilot-picker-slot").flex).toBe("0 1 auto");
    expect(declarations(".composer-toolbar-actions")["flex-wrap"]).toBe("nowrap");
    expect(declarations(".pilot-picker-controls")["flex-wrap"]).toBe("nowrap");
    expect(declarations(".pilot-model-slot").flex).toBe("0 1 auto");
    const { container } = renderBusyDock("pivot to auth");
    expect(container.querySelector(".pilot-picker-slot .pilot-picker-controls .pilot-model-slot button")).toHaveTextContent("GPT-6 Astra Long Model Name");
    expect(screen.getByRole("button", { name: /queue/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /interrupt/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /steer/i })).toBeInTheDocument();
  });
});

describe("ComposerDock crowded send row", () => {
  it("marks the send row crowded only while a turn runs with a draft", () => {
    const crowded = (container: HTMLElement) =>
      container.querySelector(".composer-toolbar-send")?.hasAttribute("data-crowded");
    expect(crowded(renderBusyDock("pivot to auth").container)).toBe(true);
    expect(crowded(renderBusyDock("").container)).toBe(false);
    expect(crowded(renderBusyDock("pivot", { composerBusy: false }).container)).toBe(false);
  });

  it("drops crowded send labels to icons at 760px and every busy action keeps a name and icon", () => {
    const root = postcss.parse(css);
    const hidden: string[] = [];
    root.walkAtRules("container", at => {
      if (!at.params.includes("max-width: 760px")) return;
      at.walkRules(".composer-toolbar-send[data-crowded] .composer-toolbar-send-label", rule => {
        rule.walkDecls("display", decl => { hidden.push(decl.value); });
      });
    });
    expect(hidden).toEqual(["none"]);
    renderBusyDock("pivot to auth");
    for (const name of ["Queue", "Interrupt", "Steer", "Stop"]) {
      const button = screen.getByRole("button", { name });
      expect(button.querySelector("svg")).not.toBeNull();
    }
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

it("says why Send is disabled while the session loads", () => {
  renderBusyDock("hello", { composerBusy: false, transcriptStale: true });
  const send = screen.getByRole("button", { name: "Send", exact: true });
  expect(send).toBeDisabled();
  expect(send).toHaveAttribute("title", "Loading this session…");
});
