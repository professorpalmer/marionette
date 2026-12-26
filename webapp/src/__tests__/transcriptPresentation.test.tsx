import { normalizePlainTextNarration } from "../lib/plainNarration";
import { FEED_UNPIN_BUBBLE_EVENT } from "../components/conversation/feedScroll";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { getProcessSelection, selectProcess } from "../lib/processes";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  TranscriptList,
  activityGroupStableId,
  clearActivityFoldPrefs,
  groupAgentActivity,
  collapseDuplicateFailedRoutingItems,
  normalizeReasoningPreview,
  resolveActivityGroupOpen,
  type Item,
} from "../components/TranscriptList";
import { navigationFixture } from "./navigationProducer.fixtures";
import { clearPendingSwarmOpenJob, peekPendingSwarmNavigation } from "../lib/pendingSwarmOpenJob";
import type { SwarmNavigationTarget } from "../lib/pendingSwarmOpenJob";
import { _resetAgentCommandIndexForTests } from "../lib/agentCommandIndex";

let navigation: Awaited<ReturnType<typeof navigationFixture>> | undefined;
afterEach(() => {
  cleanup();
  navigation?.dispose();
  navigation = undefined;
  clearPendingSwarmOpenJob();
  vi.restoreAllMocks();
});

function listProps(items: Item[]) {
  return {
    items,
    status: "done" as const,
    compactingStatus: null as string | null,
    editingIndex: null as number | null,
    auto: false,
    plan: false,
    turnOpen: false,
    scrollContainerRef: { current: null },
    onEditMessage: vi.fn(),
    onExecuteSend: vi.fn(),
    onImageClick: vi.fn(),
    onSetCard: vi.fn(),
    onExecutePlan: vi.fn(),
    onCommandApproval: vi.fn(),
  };
}

describe("normalizeReasoningPreview", () => {
  it("strips markdown emphasis markers from the first line", () => {
    expect(normalizeReasoningPreview("**Plan:** check `auth.ts` next\nmore")).toBe(
      "Plan: check auth.ts next",
    );
    expect(normalizeReasoningPreview("*Investigating* __all handlers__")).toBe(
      "Investigating all handlers",
    );
    // snake_case paths must survive (no single-underscore emphasis strip).
    expect(normalizeReasoningPreview("open auth_handlers.ts")).toBe(
      "open auth_handlers.ts",
    );
  });

  it("preserves ordinary asterisk math/glob text and strips links/strike", () => {
    expect(normalizeReasoningPreview("compute 2*3*4 next")).toBe("compute 2*3*4 next");
    expect(normalizeReasoningPreview("a*b*c")).toBe("a*b*c");
    expect(normalizeReasoningPreview("see [auth.ts](./auth.ts) and ~~old~~")).toBe(
      "see auth.ts and old",
    );
    expect(normalizeReasoningPreview("![diagram](./diag.png) overview")).toBe(
      "diagram overview",
    );
  });

  it("bounds length and ignores later lines", () => {
    const long = `${"a".repeat(200)}\nsecond line`;
    expect(normalizeReasoningPreview(long, 40)).toBe("a".repeat(40));
    expect(normalizeReasoningPreview("first\n**second**")).toBe("first");
    expect(normalizeReasoningPreview("**Plan the\nwork** now")).toBe("Plan the");
  });
});

describe("normalizePlainTextNarration", () => {
  it("strips markdown presentation while preserving line breaks", () => {
    expect(normalizePlainTextNarration("**Plan:**\ncheck `auth.ts`")).toBe(
      "Plan:\ncheck auth.ts",
    );
    expect(normalizePlainTextNarration("## Heading\ncompute 2*3*4")).toBe(
      "Heading\ncompute 2*3*4",
    );
  });
});

describe("transcript presentation contract", () => {
  it("renders a complete verdict containing a bold status-like heading", () => {
    const text = "**Verdict: checks passed.**\n\n**Loading behavior is consistent**\n\nAll recorded results agree.";
    render(
      <TranscriptList {...listProps([{ kind: "msg", msg: { role: "assistant", text } }])} />,
    );

    expect(screen.getByText("Verdict: checks passed.").tagName).toBe("STRONG");
    expect(screen.getByText("Loading behavior is consistent").tagName).toBe("STRONG");
    expect(screen.getByText("All recorded results agree.")).toBeVisible();
  });

  it.each(["\n\n", " "])("renders substantive prose after an opening status with separator %j", (separator) => {
    const text = `Investigating...${separator}All recorded results agree.`;
    const { container } = render(
      <TranscriptList {...listProps([{ kind: "msg", msg: { role: "assistant", text } }])} />,
    );

    expect(container.textContent).toContain("Investigating...");
    expect(screen.getByText(/All recorded results agree\./)).toBeVisible();
  });

  it.each(["Investigating...", "**Investigating...**", "__Investigating...__"])(
    "preserves a separate paragraph after the opening status %s",
    (opening) => {
      const text = `${opening}\n\nLoading behavior is consistent`;
      render(
        <TranscriptList {...listProps([{ kind: "msg", msg: { role: "assistant", text } }])} />,
      );

      expect(screen.getByText("Investigating...")).toBeVisible();
      expect(screen.getByText("Loading behavior is consistent")).toBeVisible();
    },
  );

  it.each([
    "**Investigating...**",
    "\n\n**Investigating...**\n\n",
    "**Loading**",
    "**Creating concise manifest summaries****Preparing audit manifest files**",
    "****",
  ])("hides standalone assistant status or formatting chrome: %s", (text) => {
    const { container } = render(
      <TranscriptList {...listProps([{ kind: "msg", msg: { role: "assistant", text } }])} />,
    );

    expect(container.textContent).toBe("");
  });

  it("keeps collapsed reasoning sentence-case sans without mono/uppercase/bold chrome", () => {
    render(
      <TranscriptList
        {...listProps([
          { kind: "msg", msg: { role: "user", text: "look at auth", model: "anthropic:claude-opus-5-5" } },
          {
            kind: "thinking",
            text: "**Plan:** scan auth handlers",
            id: "th-present-1",
          },
        ])}
      />,
    );

    // A reasoning-only group is one flat Thought row.
    const thought = screen.getByRole("button", { name: /Thought/i });
    const classes = thought.className;
    expect(classes).not.toMatch(/uppercase/);
    expect(classes).not.toMatch(/font-mono/);
    expect(classes).not.toMatch(/tracking-wide/);
    expect(classes).toMatch(/font-sans/);
    expect(classes).toMatch(/font-normal/);
    expect(thought.textContent || "").not.toMatch(/\*\*/);
    // A shut thought is its own words; its label is only for a reader and the tooltip.
    expect(thought.textContent).toBe("Plan: scan auth handlers");
    expect(thought.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(thought);
    // The text takes the place of the line, and the arrow shuts it again.
    expect(screen.getAllByText(/Plan: scan auth handlers/i)).toHaveLength(1);
    const shut = screen.getByRole("button", { name: /^Thought$/ });
    expect(shut.getAttribute("aria-expanded")).toBe("true");
    // The same button, so a keyboard user keeps the place.
    expect(shut).toBe(thought);
    fireEvent.click(shut);
    expect(screen.getByRole("button", { name: /^Thought: Plan/ }).getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText(/REASONING/i)).toBeNull();
  });

  it("renders a quiet activity summary row without bordered pill chrome", () => {
    render(
      <TranscriptList
        {...listProps([
          { kind: "msg", msg: { role: "user", text: "explore" } },
          {
            kind: "thinking",
            text: "mapping files",
            id: "th-act-1",
          },
          {
            kind: "card",
            card: {
              id: "c1",
              goal: "auth.ts",
              cwd: null,
              kind: "read_file",
              running: false,
              open: false,
              result: { status: "ok" },
            },
          },
          {
            kind: "card",
            card: {
              id: "c2",
              goal: "session.ts",
              cwd: null,
              kind: "read_file",
              running: false,
              open: false,
              result: { status: "ok" },
            },
          },
          {
            kind: "codegraph_context",
            symbols: 3,
            query: "auth",
          },
        ])}
      />,
    );

    const summary = screen.getByRole("button", { name: /Explored 2 files/i });
    expect(summary.className).not.toMatch(/rounded-lg/);
    expect(summary.className).not.toMatch(/border-edge/);
    expect(summary.className).not.toMatch(/bg-panel2/);
    expect(summary.className).toMatch(/font-sans/);
    expect(summary.getAttribute("aria-expanded")).toBe("false");
    // Secondary CodeGraph badge stays muted and does not dominate the label.
    const cg = within(summary).getByText(/\+ CodeGraph/);
    expect(cg.className).toMatch(/text-faint/);
  });

  it("keeps closed tool rows compact sans normal-weight with aria-expanded", () => {
    const onSetCard = vi.fn();
    render(
      <TranscriptList
        {...listProps([
          { kind: "msg", msg: { role: "user", text: "inspect" } },
          {
            kind: "card",
            card: {
              id: "tool-1",
              goal: "auth.ts",
              cwd: null,
              kind: "read_file",
              running: false,
              open: false,
              result: { status: "ok" },
            },
          },
        ])}
        onSetCard={onSetCard}
      />,
    );

    // A group of one tool call is that call's row: nothing to open first.
    expect(screen.queryByTestId("activity-rows")).toBeNull();
    // Exactly one keyboard disclosure control per closed tool row.
    const toolDisclosures = screen
      .getAllByRole("button", { expanded: false })
      .filter((el) => /^Read\b/i.test((el.textContent || "").trim()));
    expect(toolDisclosures).toHaveLength(1);
    const toolToggle = toolDisclosures[0];
    expect(toolToggle.className).not.toMatch(/font-mono/);
    expect(toolToggle.className).not.toMatch(/font-medium/);
    expect(toolToggle.className).toMatch(/font-sans/);
    expect(toolToggle.className).toMatch(/font-normal/);
    expect(toolToggle.getAttribute("aria-expanded")).toBe("false");
    // Target link remains a sibling control (not nested inside the expand button).
    expect(screen.getByRole("button", { name: /auth\.ts/i })).toBeTruthy();

    fireEvent.click(toolToggle);
    expect(onSetCard).toHaveBeenCalled();
  });

  it("preserves chronological user → thinking → tools → answer order", () => {
    const { container } = render(
      <TranscriptList
        {...listProps([
          { kind: "msg", msg: { role: "user", text: "check billing", model: "anthropic:claude-opus-5-5" } },
          { kind: "thinking", text: "billing next", id: "th-order" },
          {
            kind: "card",
            card: {
              id: "card-order",
              goal: "billing.ts",
              cwd: null,
              kind: "read_file",
              running: false,
              open: false,
              result: { status: "ok" },
            },
          },
          { kind: "msg", msg: { role: "assistant", text: "Billing looks fine." } },
        ])}
      />,
    );

    const text = container.textContent || "";
    const userAt = text.indexOf("check billing");
    const thoughtAt = text.indexOf("billing next");
    const exploredAt = text.indexOf("billing.ts");
    expect(thoughtAt).toBeGreaterThan(userAt);
    expect(exploredAt).toBeGreaterThan(thoughtAt);
    const answerAt = text.indexOf("Billing looks fine.");
    expect(userAt).toBeGreaterThanOrEqual(0);
    expect(exploredAt).toBeGreaterThan(userAt);
    expect(answerAt).toBeGreaterThan(exploredAt);
  });

  it("expanded Thought with **Plan:** renders as regular text without strong/heading chrome", () => {
    render(
      <TranscriptList
        {...listProps([
          { kind: "msg", msg: { role: "user", text: "look at auth" } },
          {
            kind: "thinking",
            text: "**Plan:**\nscan auth handlers\n\n## Next\nopen session.ts",
            id: "th-plain-1",
          },
        ])}
      />,
    );

    const thought = screen.getByRole("button", { name: /Thought/i });
    fireEvent.click(thought);

    expect(screen.queryByRole("strong")).toBeNull();
    expect(document.querySelector("strong")).toBeNull();
    expect(document.querySelector("h1, h2, h3, h4, h5, h6")).toBeNull();
    // Expanded Thought strips Markdown chrome then renders via the shared
    // Markdown linker so paths/URLs stay clickable (no inert <pre>).
    const body = screen.getByTestId("thought-fold");
    expect(body?.textContent || "").toContain("Plan:");
    expect(body?.textContent || "").toContain("scan auth handlers");
    expect(body?.textContent || "").not.toMatch(/\*\*/);
  });

  it.each([[24, 0], [200, 1]])("a thought that opens to %i px tells the feed %i times to keep its place", (openHeight, told) => {
    const height = vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockImplementation(function (this: HTMLElement) {
      return this.querySelector("[aria-expanded='true']") ? openHeight : 24;
    });
    const onUnpin = vi.fn();
    window.addEventListener(FEED_UNPIN_BUBBLE_EVENT, onUnpin);
    render(<TranscriptList {...listProps([{ kind: "thinking", text: "look at the auth code", id: "th-grow" }])} />);
    fireEvent.click(screen.getByRole("button", { name: /^Thought$/ }));
    expect(onUnpin).toHaveBeenCalledTimes(told);
    fireEvent.click(screen.getByRole("button", { name: /^Thought$/ }));
    expect(onUnpin).toHaveBeenCalledTimes(told);
    window.removeEventListener(FEED_UNPIN_BUBBLE_EVENT, onUnpin);
    height.mockRestore();
  });

  it.each([
    ["anthropic:claude-opus-5-5", true],
    ["opencode-go:deepseek-v4.1-flash", true],
    ["opencode-go:deepseek-v4.1-flash", false],
  ])("a live thought is one calm row with the time, never its words: %s (streams: %s)", (model, streaming) => {
    const row = (text: string) => <TranscriptList {...listProps([
      { kind: "msg", msg: { role: "user", text: "go", model } },
      { kind: "thinking", text, id: `th-live-${model}-${streaming}`, streaming, started_at_ms: Date.now() - 12_000 },
    ])} turnOpen status="thinking" />;
    const { rerender } = render(row("Checking the repository first. Then"));
    expect(screen.getAllByTestId("thought-fold")).toHaveLength(1);
    const button = within(screen.getByTestId("thought-fold")).getByRole("button");
    expect(button.getAttribute("aria-label")).toBe("Thinking");
    expect(button.textContent).toMatch(/^Thinking 1[23]s$/);
    rerender(row("Checking the repository first. Then I read it. Then"));
    expect(button.textContent).toMatch(/^Thinking 1[23]s$/);
    // A press shows the text while the model still writes it.
    fireEvent.click(button);
    expect(screen.getByText(/Then I read it/)).toBeTruthy();
  });

  it("raw notes of a model stay off the shut row, a summary is its row", () => {
    const thought = "The user wants 5 cool code snippets. Let me think.";
    render(<TranscriptList {...listProps([
      { kind: "msg", msg: { role: "user", text: "five snippets", model: "opencode-go:deepseek-v4.1-flash" } },
      { kind: "thinking", text: thought, id: "th-raw", duration_ms: 12_000 },
      { kind: "msg", msg: { role: "assistant", text: "Here they are." } },
      { kind: "msg", msg: { role: "user", text: "check auth", model: "openai-codex:gpt-6.1-sol" } },
      { kind: "thinking", text: "Checking the auth handlers", id: "th-sum", duration_ms: 4_000 },
      { kind: "msg", msg: { role: "assistant", text: "Auth is fine." } },
    ])} />);
    const [raw, summary] = screen.getAllByTestId("thought-fold");
    expect(raw.textContent).toBe("Thought for 12s");
    expect(summary.textContent).toBe("Checking the auth handlers");
    // The row stays while the text shows, so the same button shuts it.
    const button = within(raw).getByRole("button");
    fireEvent.click(button);
    expect(raw.textContent).toContain(thought);
    expect(button.textContent).toBe("Thought for 12s");
    fireEvent.click(button);
    expect(raw.textContent).toBe("Thought for 12s");
  });

  it("isPlan narration is a top-level plain-text row above the tools of its step", () => {
    const planMsg: Item = {
      kind: "msg",
      msg: {
        role: "assistant",
        text: "**Plan:** retry routing after vision fix",
        isPlan: true,
      },
    };
    render(
      <TranscriptList
        {...listProps([
          { kind: "msg", msg: { role: "user", text: "fix swarm" } },
          planMsg,
          {
            kind: "thinking",
            text: "checking registry aliases",
            id: "th-plan-fold",
          },
          {
            kind: "card",
            card: {
              id: "card-plan-fold",
              goal: "marionette_registry.py",
              cwd: null,
              kind: "read_file",
              running: false,
              open: false,
              result: { status: "ok" },
            },
          },
          { kind: "msg", msg: { role: "assistant", text: "Routing is fixed." } },
        ])}
      />,
    );

    // The plan line shows with nothing to open, as plain text (not Markdown).
    expect(document.querySelector("strong")).toBeNull();
    const plan = screen.getByText(/Plan: retry routing after vision fix/i);
    expect(plan.tagName.toLowerCase()).toBe("pre");
    expect(plan.textContent || "").not.toMatch(/\*\*/);
    const tool = screen.getByText("marionette_registry.py");
    expect(plan.compareDocumentPosition(tool) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByText(/Routing is fixed/i)).toBeTruthy();
  });

  it("standalone isPlan Bubble uses plain-text narration (not Markdown strong)", () => {
    render(
      <TranscriptList
        {...listProps([
          { kind: "msg", msg: { role: "user", text: "plan the fix" } },
          {
            kind: "msg",
            msg: {
              role: "assistant",
              text: "**Plan:**\n1. tag vision\n2. retry swarm",
              isPlan: true,
            },
          },
        ])}
      />,
    );

    expect(document.querySelector("strong")).toBeNull();
    const planBody = screen.getByText(/Plan:/i);
    expect(planBody.tagName.toLowerCase()).toBe("pre");
    expect(planBody.className).toMatch(/font-normal/);
    expect(planBody.textContent || "").toContain("1. tag vision");
    expect(planBody.textContent || "").not.toMatch(/\*\*/);
    // User bubble stays plain whitespace-pre-wrap (unchanged path).
    expect(screen.getByText("plan the fix")).toBeTruthy();
  });

  it("collapses paired failed run_swarm card + swarm_result and keeps a distinct failure", () => {
    const routingError =
      "auto-route failed: No model in registry has all required tags ['vision']";
    const objective = "Audit the failure shown in the latest screenshot";
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "audit screenshot" } },
      {
        kind: "card",
        card: {
          id: "swarm-a",
          goal: objective,
          cwd: null,
          kind: "run_swarm",
          running: false,
          open: false,
          result: { error: routingError },
        },
      },
      {
        kind: "card",
        card: {
          id: "swarm-b",
          goal: objective,
          cwd: null,
          kind: "run_swarm",
          running: false,
          open: false,
          result: { error: routingError },
        },
      },
      {
        kind: "card",
        card: {
          id: "swarm-c",
          goal: objective,
          cwd: null,
          kind: "run_swarm",
          running: false,
          open: false,
          result: { error: routingError },
        },
      },
      {
        kind: "swarm_result",
        job_id: "job-dup-1",
        applied: false,
        files: [],
        summary: "",
        error: routingError,
        objective,
      },
      {
        kind: "swarm_result",
        job_id: "job-dup-2",
        applied: false,
        files: [],
        summary: "",
        error: routingError,
        objective,
      },
      {
        kind: "swarm_result",
        job_id: "job-distinct",
        applied: false,
        files: [],
        summary: "",
        error: "worker timed out after 30s",
        objective: "Distinct timeout failure",
      },
    ];

    const activity = items.filter(
      (it): it is Extract<Item, { kind: "card" | "swarm_result" }> =>
        it.kind === "card" || it.kind === "swarm_result",
    );
    const collapsed = collapseDuplicateFailedRoutingItems(activity);
    // Paired ActionCard + terminal swarm_result share one fingerprint.
    expect(collapsed.items).toHaveLength(2); // 1 routing cluster + 1 distinct
    expect(collapsed.duplicateCounts[0]).toBe(5);
    expect(collapsed.duplicateCounts[1]).toBe(1);
    expect(collapsed.items[0]).toMatchObject({
      kind: "swarm_result",
      error: routingError,
      objective,
    });
    expect(collapsed.items[1]).toMatchObject({
      kind: "swarm_result",
      error: "worker timed out after 30s",
    });

    render(<TranscriptList {...listProps(items)} />);

    fireEvent.click(screen.getByRole("button", { name: /Worked for|Swarm/i }));

    expect(screen.getByText(/worker timed out after 30s/i)).toBeTruthy();
    // Swarm receipts live in the activity strip; duplicate routing failures collapse inside it.
    const failedLabels = screen.getAllByText(/swarm failed/i);
    expect(failedLabels).toHaveLength(2);
    expect(screen.getAllByText(/No model in registry has all required tags/i)).toHaveLength(1);
  });

  it("paints held_for_review and analysis_ok badges without applied/failed chrome", () => {
    render(
      <TranscriptList
        {...listProps([
          {
            kind: "swarm_result",
            job_id: "job_heldabcdef01",
            applied: false,
            files: ["a.ts"],
            summary: "Patch held for review",
            error: null,
            objective: "ship patch",
            held_for_review: true,
          },
          {
            kind: "swarm_result",
            job_id: "job_analysisok02",
            applied: false,
            files: [],
            summary: "FINDING: race",
            error: null,
            objective: "audit auth",
            analysis_ok: true,
          },
          {
            kind: "swarm_result",
            job_id: "job_appliedok003",
            applied: true,
            files: ["b.ts"],
            summary: "ok",
            error: null,
            objective: "landed",
          },
          {
            kind: "pending_review",
            id: "rev-deadbeef",
            summary: "Held 1 files for review",
          },
        ])}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /Ran 3 swarms/i }));

    const cards = screen.getAllByTestId("swarm-result-card");
    const byOutcome = Object.fromEntries(
      cards.map((el) => [el.getAttribute("data-outcome"), el]),
    );
    expect(byOutcome.held).toBeTruthy();
    expect(byOutcome.held).toHaveTextContent(/held for review/i);
    expect(byOutcome.analysis).toBeTruthy();
    expect(byOutcome.analysis).toHaveTextContent(/analysis done/i);
    expect(byOutcome.applied).toBeTruthy();
    expect(byOutcome.applied).toHaveTextContent(/swarm done/i);
    expect(byOutcome.failed).toBeUndefined();

    expect(screen.getByTestId("pending-review-receipt")).toHaveTextContent(/review ready/i);
  });

  it("does not repeat findings and artifact counts in the chat result body", () => {
    const summary = "8 findings via agentic (18 artifacts)";
    render(
      <TranscriptList
        {...listProps([{
          kind: "swarm_result",
          job_id: "job_countcopy01",
          applied: true,
          files: [],
          summary,
          error: null,
          objective: "review count semantics",
        }])}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /Ran 1 swarm/i }));

    const card = screen.getByTestId("swarm-result-card");
    fireEvent.click(within(card).getByRole("button", { name: /swarm done/i }));
    expect(screen.queryByText(summary)).toBeNull();
  });

  it("pending_review receipt click focuses Review tab and refreshes", () => {
    const focusSpy = vi.fn();
    const refreshSpy = vi.fn();
    window.addEventListener("harness-focus-tab", focusSpy as EventListener);
    window.addEventListener("harness-reviews-refresh", refreshSpy);

    render(
      <TranscriptList
        {...listProps([
          {
            kind: "pending_review",
            id: "rev-clickme01",
            summary: "Held 2 files for review",
          },
        ])}
      />,
    );

    fireEvent.click(screen.getByTestId("pending-review-receipt"));
    expect(focusSpy).toHaveBeenCalled();
    expect((focusSpy.mock.calls[0][0] as CustomEvent).detail).toBe("review");
    expect(refreshSpy).toHaveBeenCalled();

    window.removeEventListener("harness-focus-tab", focusSpy as EventListener);
    window.removeEventListener("harness-reviews-refresh", refreshSpy);
  });

  it("held_for_review SwarmResultCard click focuses Review tab and refreshes", () => {
    const focusSpy = vi.fn();
    const refreshSpy = vi.fn();
    window.addEventListener("harness-focus-tab", focusSpy as EventListener);
    window.addEventListener("harness-reviews-refresh", refreshSpy);

    render(
      <TranscriptList
        {...listProps([
          {
            kind: "swarm_result",
            job_id: "job_heldreentry01",
            applied: false,
            files: ["a.ts"],
            summary: "Patch held for review",
            error: null,
            objective: "ship patch",
            held_for_review: true,
          },
        ])}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /Ran 1 swarm/i }));

    const heldCard = screen.getByTestId("swarm-result-card");
    expect(heldCard).toHaveAttribute("data-outcome", "held");
    fireEvent.click(within(heldCard).getByRole("button", { name: /held for review/i }));

    expect(focusSpy).toHaveBeenCalled();
    expect((focusSpy.mock.calls[0][0] as CustomEvent).detail).toBe("review");
    expect(refreshSpy).toHaveBeenCalled();

    window.removeEventListener("harness-focus-tab", focusSpy as EventListener);
    window.removeEventListener("harness-reviews-refresh", refreshSpy);
  });
});

describe("investigation UX residual debts (nested / fold prefs / workerStream)", () => {
  afterEach(() => {
    clearActivityFoldPrefs();
  });

  it("shows nested worker actions when ActivityGroup is open without expanding the parent card", () => {
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "implement the fix" } },
      {
        kind: "card",
        card: {
          id: "run-impl-1",
          goal: "ship nested tools",
          cwd: null,
          kind: "run_implement",
          running: false,
          open: false,
          actions: [
            {
              action_id: "nested-read-1",
              kind: "read_file",
              goal: "webapp/src/App.tsx",
              status: "complete",
            },
            {
              action_id: "nested-edit-1",
              kind: "edit_file",
              goal: "webapp/src/App.tsx",
              status: "complete",
            },
          ],
          result: { status: "ok" },
        },
      },
      { kind: "msg", msg: { role: "assistant", text: "Done." } },
    ];

    render(<TranscriptList {...listProps(items)} />);
    // A worker card keeps its fold. Nested worker rows stay unmounted until
    // the fold is opened.
    const foldBtn = screen.getByRole("button", { name: /Edited 1 file, ran 1 swarm, explored 1 file/i });
    expect(screen.queryAllByTestId("nested-worker-action")).toHaveLength(0);

    fireEvent.click(foldBtn);
    // Opening the fold reveals nested tools even though the parent
    // run_implement card stays open:false.
    const nested = screen.getAllByTestId("nested-worker-action");
    expect(nested).toHaveLength(2);
    expect(nested[0]).toHaveAttribute("data-action-id", "nested-read-1");
    expect(nested[1]).toHaveAttribute("data-action-id", "nested-edit-1");
  });

  it("marks failed nested worker rows with visible failed chrome", () => {
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "implement the fix" } },
      {
        kind: "card",
        card: {
          id: "run-impl-fail",
          goal: "ship nested tools",
          cwd: null,
          kind: "run_implement",
          running: false,
          open: false,
          actions: [
            {
              action_id: "nested-fail-1",
              kind: "read_file",
              goal: "missing.ts",
              status: "failed",
            },
          ],
          result: { status: "error", error: "worker failed" },
        },
      },
      { kind: "msg", msg: { role: "assistant", text: "Stopped." } },
    ];

    render(<TranscriptList {...listProps(items)} />);
    fireEvent.click(within(screen.getByTestId("activity-fold")).getAllByRole("button")[0]);
    expect(screen.getAllByLabelText("failed").length).toBeGreaterThan(0);
    expect(screen.getAllByText("failed", { selector: ".sr-only" }).length).toBeGreaterThan(0);
  });

  it("clearActivityFoldPrefs drops sticky open state after a user toggle", () => {
    const card: Extract<Item, { kind: "card" }> = {
      kind: "card",
      card: {
        id: "fold-pref-card",
        goal: "auth.ts",
        cwd: null,
        kind: "read_file",
        running: false,
        open: false,
        result: { status: "ok" },
      },
    };
    const second: Extract<Item, { kind: "card" }> = {
      kind: "card",
      card: { ...card.card, id: "fold-pref-card-2", goal: "session.ts" },
    };
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "check auth" } },
      card,
      second,
    ];
    const groupId = activityGroupStableId([card, second], 0);

    render(<TranscriptList {...listProps(items)} />);
    fireEvent.click(screen.getByRole("button", { name: /Explored 2 files/i }));
    expect(resolveActivityGroupOpen(groupId)).toBe(true);

    clearActivityFoldPrefs();
    expect(resolveActivityGroupOpen(groupId)).toBe(false);
  });

  it("open fold renders absorbed workerStream via Bubble ticker, not muted pre", () => {
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "implement" } },
      {
        kind: "card",
        card: {
          id: "c-worker-preview",
          goal: "run implement",
          cwd: null,
          kind: "run_implement",
          running: true,
          open: false,
        },
      },
      {
        kind: "msg",
        msg: {
          role: "assistant",
          text: "worker live tokens line one\nworker live tokens line two",
          streaming: true,
          workerStream: true,
        },
      },
    ];

    expect(
      groupAgentActivity(items).some(
        (row) => row.kind === "activity_group"
          && row.items.some((it) => it.kind === "msg" && it.msg.workerStream === true),
      ),
    ).toBe(true);

    render(
      <TranscriptList
        {...listProps(items)}
        status="awaiting_swarm"
        turnOpen
      />,
    );
    // Fold stays default-closed — do not force-open for workerStream.
    expect(screen.queryByText(/worker streaming/i)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /Running/i }));
    // Bubble capped ticker chrome (label + tokens), not a muted narration <pre>.
    expect(screen.getByText(/worker streaming/i)).toBeTruthy();
    expect(screen.getByText(/worker live tokens line one/i)).toBeTruthy();
    const mutedPres = document.querySelectorAll("pre.text-muted\\/90");
    for (const pre of mutedPres) {
      expect(pre.textContent || "").not.toMatch(/worker live tokens/);
    }
  });
});

describe("job_id → Jobs deep-link chrome", () => {
  it("renders swarm_pending job ids as clickable chips that open the tracker", async () => {
    navigation = await navigationFixture(["job_abcdef012345"]);
    const spy = vi.spyOn(window, "dispatchEvent");
    render(
      <navigation.Provider><TranscriptList
        sessionId="session-A"
        {...listProps([
          {
            kind: "swarm_pending",
            job_ids: ["job_abcdef012345", "local-swarm-a1"],
            objective: "audit auth",
            status: "running",
          },
        ])}
      /></navigation.Provider>,
    );
    fireEvent.click(screen.getByRole("button", { name: /Swarm|Investigating/i }));
    const chips = screen.getAllByTestId("swarm-pending-job-chip");
    expect(chips).toHaveLength(2);
    fireEvent.click(chips[0]!);
    const kinds = spy.mock.calls.map((c) => (c[0] as CustomEvent).type);
    expect(kinds).toContain("harness-focus-tab");
    expect(kinds).toContain("harness-open-swarm-job");
    const openEv = spy.mock.calls
      .map((c) => c[0] as CustomEvent)
      .find((e) => e.type === "harness-open-swarm-job");
    expect(openEv?.detail).toEqual({ jobId: "job_abcdef012345", target: {
      kind: "pm", jobId: "job_abcdef012345", context: navigation.context(),
      selection: navigation.selection("job_abcdef012345"),
    } satisfies SwarmNavigationTarget });
    expect(chips[0]).toHaveTextContent("job_abcdef012345");
    const captured = peekPendingSwarmNavigation();
    await navigation.switchOwner({ repo: "/other", session_id: "session-B" });
    expect(peekPendingSwarmNavigation()).toBe(captured);
    spy.mockClear();
    fireEvent.click(screen.getAllByTestId("swarm-pending-job-chip")[0]);
    expect(peekPendingSwarmNavigation()).toEqual({
      kind: "unresolved", jobId: "job_abcdef012345", context: null,
    } satisfies SwarmNavigationTarget);
    expect(spy.mock.calls.some(([event]) => event.type === "harness-focus-tab")).toBe(true);
    spy.mockRestore();
  });

  it("surfaces ActionCard spill peek CTA and opens harness-open-spill", () => {
    const spy = vi.spyOn(window, "dispatchEvent");
    render(
      <TranscriptList
        {...listProps([
          {
            kind: "card",
            card: {
              id: "spill-card",
              kind: "run_command",
              goal: "pytest -q",
              running: false,
              open: true,
              result: {
                command: "pytest -q",
                exit_code: 0,
                output: "…truncated…",
                spill_uri: "spill://sess1/call_a",
                output_spilled: true,
                output_chars: 9000,
              },
            },
          },
        ])}
      />,
    );
    const cta = screen.getByTestId("spill-output-peek");
    expect(cta).toHaveTextContent(/Full output \(9,?000 chars\)/);
    fireEvent.click(cta);
    expect(
      spy.mock.calls
        .map((c) => c[0] as CustomEvent)
        .some((e) => e.type === "harness-open-spill" && e.detail?.uri === "spill://sess1/call_a"),
    ).toBe(true);
    const spillKv = screen.getByTestId("spill-uri-link");
    expect(spillKv).toHaveTextContent("spill://sess1/call_a");
    spy.mockRestore();
  });

  it("makes ActionCard job KV and SwarmResultCard job ids open the tracker", () => {
    const spy = vi.spyOn(window, "dispatchEvent");
    render(
      <TranscriptList
        {...listProps([
          {
            kind: "card",
            card: {
              id: "c1",
              kind: "run_swarm",
              goal: "audit",
              running: false,
              open: true,
              result: { job_id: "job_abcdef012345", status: "pending" },
            },
          },
          {
            kind: "swarm_result",
            job_id: "job_deadbeef1234",
            applied: true,
            files: [],
            summary: "ok",
            error: null,
            objective: "audit",
            reuse_status: "reused",
            source_job_id: "local-bf1b30f4",
          },
        ])}
      />,
    );
    fireEvent.click(within(screen.getByTestId("activity-fold")).getAllByRole("button")[0]);

    const kvLink = screen.getByTestId("job-id-link");
    expect(kvLink).toHaveTextContent("job_abcdef012345");
    fireEvent.click(kvLink);
    expect(
      spy.mock.calls
        .map((c) => c[0] as CustomEvent)
        .some((e) => e.type === "harness-open-swarm-job" && e.detail?.jobId === "job_abcdef012345"),
    ).toBe(true);

    fireEvent.click(screen.getByText(/swarm done/i));
    const resultLinks = screen.getAllByTestId("swarm-result-job-link");
    expect(resultLinks.map((el) => el.textContent)).toEqual(
      expect.arrayContaining(["job_deadbeef1234", "local-bf1b30f4"]),
    );
    fireEvent.click(resultLinks.find((el) => el.textContent === "local-bf1b30f4")!);
    expect(
      spy.mock.calls
        .map((c) => c[0] as CustomEvent)
        .some((e) => e.type === "harness-open-swarm-job" && e.detail?.jobId === "local-bf1b30f4"),
    ).toBe(true);
    spy.mockRestore();
  });

  it("renders complete and partial machine-owned swarm delivery receipts", async () => {
    navigation = await navigationFixture(["job_111111111111"]);
    const spy = vi.spyOn(window, "dispatchEvent");
    const completeArtifacts = Array.from({ length: 17 }, (_, i) => ({
      id: `artifact-${i}`,
      task_id: `task-${i % 5}`,
      sha256: `sha-${i}`,
      type: i % 2 ? "risk" : "finding",
      headline: `Evidence ${i}`,
    }));
    const missing = [{ id: "artifact-16", task_id: "task-4" }];
    const persistedItems: Item[] = [
      {
        kind: "swarm_result",
        job_id: "job_111111111111",
        applied: true,
        files: [],
        summary: "17 findings via agentic (17 artifacts)",
        error: null,
        objective: "complete audit",
        cwd: "/repo/complete",
        reuse_status: "fresh",
        reuse_reason: "first_pass",
        artifacts: completeArtifacts,
        artifact_delivery: {
          pm_artifacts: 17,
          available_to_inspect: 17,
          complete: true,
          missing: [],
        },
      },
      {
        kind: "swarm_result",
        job_id: "job_222222222222",
        applied: true,
        files: [],
        summary: "16 findings via agentic (17 PM artifacts)",
        error: null,
        objective: "partial audit",
        cwd: "/repo/partial",
        reuse_status: "fresh",
        artifacts: completeArtifacts.slice(0, 16),
        artifact_delivery: {
          pm_artifacts: 17,
          available_to_inspect: 16,
          complete: false,
          missing,
        },
      },
    ];
    // Hydration/reload must retain the machine-owned receipt and warning.
    const hydratedItems = JSON.parse(JSON.stringify(persistedItems)) as Item[];

    render(<navigation.Provider><TranscriptList {...listProps(hydratedItems)} sessionId="session-A" /></navigation.Provider>);

    fireEvent.click(screen.getByRole("button", { name: /Ran 2 swarms/i }));

    screen.getAllByText("swarm done").forEach((label) => {
      fireEvent.click(label.closest("button")!);
    });
    screen.getAllByTestId("swarm-delivery-toggle").forEach((toggle) => {
      expect(toggle).toHaveAttribute("aria-expanded", "false");
      fireEvent.click(toggle);
    });
    expect(screen.getAllByText("Artifacts").map((el) => el.parentElement?.textContent)).toEqual([
      expect.stringContaining("17"),
      expect.stringContaining("17"),
    ]);
    expect(screen.getByText("17/17")).toBeInTheDocument();
    expect(screen.getByText("16/17")).toBeInTheDocument();
    expect(screen.queryByText(/Delivered to Mari/i)).not.toBeInTheDocument();
    expect(screen.queryByText("fresh")).not.toBeInTheDocument();
    expect(screen.queryByText(/first_pass/)).not.toBeInTheDocument();
    expect(screen.getByText(/Synthesis continued with incomplete PM evidence/i)).toBeInTheDocument();
    expect(screen.getByText(/artifact-16.*task-4/i)).toBeInTheDocument();
    const artifactLinks = screen.getAllByTestId("swarm-artifact-link");
    expect(artifactLinks).toHaveLength(33);
    expect(screen.getAllByText("complete audit").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("/repo/complete")).toBeInTheDocument();
    fireEvent.click(artifactLinks[0]);
    const openEvent = spy.mock.calls
      .map((call) => call[0] as CustomEvent)
      .find((event) => event.type === "harness-open-swarm-job");
    expect(openEvent?.detail).toEqual({ jobId: "job_111111111111", artifactId: "artifact-0", target: {
      kind: "pm", jobId: "job_111111111111", artifactId: "artifact-0",
      context: navigation.context(), selection: navigation.selection("job_111111111111"),
    } satisfies SwarmNavigationTarget });
    spy.mockClear();
    fireEvent.click(artifactLinks[17]);
    const unresolvedEvent = spy.mock.calls.map(([event]) => event)
      .find((event) => event.type === "harness-open-swarm-job");
    expect(unresolvedEvent instanceof CustomEvent && unresolvedEvent.detail).toEqual({
      jobId: "job_222222222222", artifactId: "artifact-0", target: {
        kind: "unresolved", jobId: "job_222222222222", artifactId: "artifact-0", context: navigation.context(),
      } satisfies SwarmNavigationTarget,
    });
    const captured = peekPendingSwarmNavigation();
    await navigation.switchOwner({ repo: "/other", session_id: "session-B" }, ["job_222222222222"]);
    expect(peekPendingSwarmNavigation()).toBe(captured);
    spy.mockRestore();
  });
});

describe("live command token clicks", () => {
  afterEach(() => {
    _resetAgentCommandIndexForTests();
  });

  it("clicks a registered `git pull` token into that agent terminal", () => {
    const spy = vi.spyOn(window, "dispatchEvent");
    render(
      <TranscriptList
        {...listProps([
          { kind: "msg", msg: { role: "user", text: "pull latest" } },
          {
            kind: "card",
            card: {
              id: "card-git-pull",
              goal: "git pull",
              cwd: null,
              kind: "run_command",
              running: false,
              open: false,
              result: { status: "ok", command: "git pull", output: "Already up to date.\n" },
            },
          },
          {
            kind: "msg",
            msg: { role: "assistant", text: "Ran `git pull` and it was already up to date." },
          },
        ])}
      />,
    );

    const token = screen.getByTitle("Reveal running command");
    expect(token).toHaveTextContent("git pull");
    fireEvent.click(token);

    expect(getProcessSelection()).toEqual({
      id: "card-git-pull",
      command: "git pull",
      output: "Already up to date.\n",
    });
    expect(spy.mock.calls.map((c) => (c[0] as CustomEvent).type)).not.toContain("harness-run-command");
    spy.mockRestore();
  });

  it("leaves an unregistered command token as muted code", () => {
    render(
      <TranscriptList
        {...listProps([
          { kind: "msg", msg: { role: "assistant", text: "You can run `git status` next." } },
        ])}
      />,
    );

    expect(screen.queryByRole("button", { name: "git status" })).toBeNull();
    const code = screen.getByText("git status");
    expect(code.tagName).toBe("CODE");
    expect(code).toHaveClass("text-txt/90");
  });

  it("keeps a tool-free live answer outside the collapsed ActivityGroup", () => {
    const live: Item = {
      kind: "msg",
      msg: { role: "assistant", text: "I will patch auth next.", streaming: true },
    };
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "fix auth" } },
      live,
    ];
    expect(groupAgentActivity(items).map((row) => row.kind)).toEqual(["msg", "msg"]);
    render(
      <TranscriptList
        {...listProps(items)}
        status="streaming"
        turnOpen
      />,
    );
    expect(screen.getByText(/I will patch auth next/i)).toBeTruthy();
    expect(screen.queryByTestId("activity-fold")).toBeNull();
  });

  it("keeps mid-turn narration between its tool rows, live and after the turn ends", () => {
    const spoken: Item = {
      kind: "msg",
      msg: { role: "assistant", text: "I will patch auth next." },
    };
    const card = (id: string, goal: string, kind: string): Item => ({
      kind: "card",
      card: { id, goal, cwd: null, kind, running: false, open: false, result: { status: "ok" } },
    });
    const items: Item[] = [
      { kind: "msg", msg: { role: "user", text: "fix auth" } },
      card("c-pre", "auth.ts", "read_file"),
      spoken,
      card("c-post", "apply patch", "edit_file"),
    ];
    const { rerender } = render(<TranscriptList {...listProps(items)} status="executing" turnOpen />);
    const prose = () => screen.getByText(/I will patch auth next/i);
    expect(prose()).toBeVisible();
    const inOrder = () => {
      const folds = screen.getAllByTestId("activity-fold");
      expect(folds).toHaveLength(2);
      expect(folds[0].compareDocumentPosition(prose()) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(prose().compareDocumentPosition(folds[1]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      return folds;
    };
    inOrder();

    rerender(<TranscriptList {...listProps(items)} />);
    // After the turn ends the rows keep their place, and each group of one
    // tool call is the row of that call.
    const sealed = inOrder();
    expect(prose()).toBeVisible();
    expect(sealed[0].textContent).toContain("auth.ts");
    expect(sealed[1].textContent).toContain("apply patch");
    expect(screen.queryByText(/Worked for/i)).toBeNull();
  });

  it("paints each tool of an open fold as one flat row", () => {
    render(
      <TranscriptList
        {...listProps([
          { kind: "msg", msg: { role: "user", text: "look around" } },
          {
            kind: "card",
            card: { id: "r1", goal: "auth.ts", cwd: null, kind: "read_file", running: false, open: false, result: { status: "ok" } },
          },
          {
            kind: "card",
            card: { id: "g1", goal: "login", cwd: null, kind: "grep", running: false, open: false, result: { status: "ok" } },
          },
        ])}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Explored 1 file, 1 search/i }));
    const rows = screen.getByTestId("activity-rows");
    expect(within(rows).getByText("Read")).toBeTruthy();
    expect(within(rows).getByText("auth.ts")).toBeTruthy();
    expect(within(rows).getByText("Grepped")).toBeTruthy();
    expect(within(rows).getByText("login")).toBeTruthy();
    expect(screen.queryByTestId("exploration-shelf")).toBeNull();
  });

  it("keeps a live fold open and the same node when a card appends", () => {
    const card = (id: string, running = false): Item => ({
      kind: "card",
      card: {
        id,
        goal: `${id}.ts`,
        cwd: null,
        kind: "read_file",
        running,
        open: false,
        result: running ? undefined : { status: "ok" },
      },
    });
    const user: Item = { kind: "msg", msg: { role: "user", text: "look around" } };
    const { rerender } = render(
      <TranscriptList
        {...listProps([user, card("lr1"), card("lg1", true)])}
        status="executing"
        turnOpen
      />,
    );
    const toggle = screen.getByRole("button", { name: /Exploring 2 files/i });
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const fold = screen.getByTestId("activity-fold");
    rerender(
      <TranscriptList
        {...listProps([user, card("lr1"), card("lg1"), card("lr2", true)])}
        status="executing"
        turnOpen
      />,
    );
    expect(screen.getByTestId("activity-fold")).toBe(fold);
    expect(screen.getByRole("button", { name: /Exploring 3 files/i })).toHaveAttribute("aria-expanded", "true");
    // The newest step is the live line only. lg1 rolled out of the wheel
    // into the rows; it is not painted twice.
    const rows = within(screen.getByTestId("activity-rows"));
    expect(rows.getAllByText(/^Read/)).toHaveLength(2);
    expect(rows.getByText("lg1.ts")).toBeTruthy();
    expect(rows.queryByText("lr2.ts")).toBeNull();
    // The wheel: the new line rolls in while the old one rolls out, hidden
    // from assistive tech.
    const line = screen.getByTestId("live-activity-line");
    expect(line.lastElementChild?.textContent).toBe("Reading lr2.ts");
    expect(line.lastElementChild?.className).toMatch(/live-wheel-in/);
    expect(line.firstElementChild?.textContent).toBe("Reading lg1.ts");
    expect(line.firstElementChild).toHaveAttribute("aria-hidden", "true");
  });

  it("opens the running command from the live line", () => {
    // The newest step shows only as the live line, so the line itself must
    // open the command's terminal view, like a row click does.
    _resetAgentCommandIndexForTests();
    selectProcess(null);
    try {
      const user: Item = { kind: "msg", msg: { role: "user", text: "check git" } };
      const read: Item = {
        kind: "card",
        card: { id: "r1", goal: "a.ts", cwd: null, kind: "read_file", running: false, open: false,
          result: { status: "ok" } },
      };
      const run: Item = {
        kind: "card",
        card: { id: "c1", goal: "cd ~/Projects/marionette && git status --short", cwd: null,
          kind: "run_command", running: true, open: false },
      };
      render(<TranscriptList {...listProps([user, read, run])} status="executing" turnOpen />);
      const line = screen.getByTestId("live-activity-line");
      fireEvent.click(within(line).getByRole("button", { name: "Running git status --short" }));
      expect(getProcessSelection()?.id).toBe("c1");
      expect(getProcessSelection()?.command).toBe("cd ~/Projects/marionette && git status --short");
    } finally {
      selectProcess(null);
    }
  });

  it("offers Run in background only for a running command on the live line", () => {
    _resetAgentCommandIndexForTests();
    const user: Item = { kind: "msg", msg: { role: "user", text: "test it" } };
    const read: Item = {
      kind: "card",
      card: { id: "r1", goal: "a.ts", cwd: null, kind: "read_file", running: false, open: false, result: { status: "ok" } },
    };
    const run: Item = {
      kind: "card",
      card: { id: "c9", goal: "npm test", cwd: null, kind: "run_command", running: true, open: false },
    };
    const { rerender } = render(<TranscriptList {...listProps([user, read, run])} status="executing" turnOpen />);
    expect(screen.getByTestId("live-activity-background")).toHaveTextContent("Run in background");
    const reading: Item = {
      kind: "card",
      card: { id: "r2", goal: "b.ts", cwd: null, kind: "read_file", running: true, open: false },
    };
    rerender(<TranscriptList {...listProps([user, read, reading])} status="executing" turnOpen />);
    expect(screen.queryByTestId("live-activity-background")).toBeNull();
  });

  it("swaps the live line without motion while the window is unfocused", () => {
    // index.css pauses every animation under html.app-idle. A swap paused at
    // its first frame sat below the box at opacity 0: an empty live line.
    const card = (id: string, running = false): Item => ({
      kind: "card",
      card: { id, goal: `${id}.ts`, cwd: null, kind: "read_file", running, open: false,
        result: running ? undefined : { status: "ok" } },
    });
    const user: Item = { kind: "msg", msg: { role: "user", text: "look around" } };
    const { rerender } = render(
      <TranscriptList {...listProps([user, card("lr1"), card("lg1", true)])} status="executing" turnOpen />,
    );
    document.documentElement.classList.add("app-idle");
    try {
      rerender(
        <TranscriptList {...listProps([user, card("lr1"), card("lg1"), card("lr2", true)])} status="executing" turnOpen />,
      );
      const line = screen.getByTestId("live-activity-line");
      expect(line.children).toHaveLength(1);
      expect(line.textContent).toBe("Reading lr2.ts");
      expect(line.firstElementChild?.className).not.toMatch(/live-wheel/);
    } finally {
      document.documentElement.classList.remove("app-idle");
    }
  });

  it("drops the swap classes when the swap ends", () => {
    vi.useFakeTimers();
    try {
      const card = (id: string, running = false): Item => ({
        kind: "card",
        card: { id, goal: `${id}.ts`, cwd: null, kind: "read_file", running, open: false,
          result: running ? undefined : { status: "ok" } },
      });
      const user: Item = { kind: "msg", msg: { role: "user", text: "look around" } };
      const { rerender } = render(
        <TranscriptList {...listProps([user, card("lr1"), card("lg1", true)])} status="executing" turnOpen />,
      );
      rerender(
        <TranscriptList {...listProps([user, card("lr1"), card("lg1"), card("lr2", true)])} status="executing" turnOpen />,
      );
      expect(screen.getByTestId("live-activity-line").lastElementChild?.className).toMatch(/live-wheel-in/);
      act(() => { vi.advanceTimersByTime(300); });
      const line = screen.getByTestId("live-activity-line");
      expect(line.children).toHaveLength(1);
      expect(line.firstElementChild?.className).not.toMatch(/live-wheel/);
    } finally {
      vi.useRealTimers();
    }
  });
});

function withClampBodyScrollHeight(px: number, run: () => void) {
  const proto = HTMLElement.prototype;
  const prev = Object.getOwnPropertyDescriptor(proto, "scrollHeight");
  Object.defineProperty(proto, "scrollHeight", {
    configurable: true,
    get() {
      if (this instanceof HTMLElement && this.dataset.testid === "transcript-clamp-body") {
        return px;
      }
      if (prev && typeof prev.get === "function") return prev.get.call(this);
      return 0;
    },
  });
  try {
    run();
  } finally {
    if (prev) Object.defineProperty(proto, "scrollHeight", prev);
    else Reflect.deleteProperty(proto, "scrollHeight");
  }
}

describe("steer clamp", () => {
  it("collapses a long steer the same way as a long user message", () => {
    const wall = "probe ".repeat(80);
    withClampBodyScrollHeight(400, () => {
      render(
        <TranscriptList
          {...listProps([
            { kind: "steer", text: wall },
            { kind: "msg", msg: { role: "user", text: wall } },
          ])}
        />,
      );
      const clamps = screen.getAllByTestId("transcript-clamp");
      expect(clamps).toHaveLength(2);
      for (const clamp of clamps) {
        expect(clamp).toHaveAttribute("data-collapsed", "1");
      }
      const more = screen.getAllByRole("button", { name: "Show more" });
      expect(more).toHaveLength(2);
      fireEvent.click(more[0]!);
      expect(screen.getByRole("button", { name: "Show less" })).toBeTruthy();
      expect(screen.getByTestId("steer-tag")).toHaveAttribute("data-label", "sent while working");
      const bodies = screen.getAllByTestId("transcript-clamp-body");
      expect(bodies).toHaveLength(2);
      expect(bodies.every((el) => (el.textContent || "").includes("probe probe"))).toBe(true);
    });
  });

  it("leaves a short steer open", () => {
    withClampBodyScrollHeight(24, () => {
      render(
        <TranscriptList
          {...listProps([{ kind: "steer", text: "try the other file", mode: "steer" }])}
        />,
      );
      expect(screen.getByTestId("transcript-clamp")).toHaveAttribute("data-collapsed", "0");
      expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
      expect(screen.getByTestId("steer-tag")).toHaveAttribute("data-label", "sent while working");
    });
  });

  it("labels an interrupt the same way", () => {
    withClampBodyScrollHeight(400, () => {
      render(
        <TranscriptList
          {...listProps([{ kind: "steer", text: "probe ".repeat(40), mode: "interrupt" }])}
        />,
      );
      expect(screen.getByTestId("steer-tag")).toHaveAttribute("data-label", "stopped the turn and sent");
      expect(screen.getByRole("button", { name: "Show more" })).toBeTruthy();
    });
  });

  it("shows the images and files a steer was sent with", () => {
    render(
      <TranscriptList
        {...listProps([{
          kind: "steer",
          text: "look at this",
          images: [{ path: "input:abc", name: "shot.png", previewUrl: "" }],
          documents: [{ name: "notes.txt" }],
        }])}
      />,
    );
    const note = screen.getByTestId("steer-note");
    expect(note.querySelectorAll("img")).toHaveLength(1);
    expect(note.querySelector("img")).toHaveAttribute("alt", "shot.png");
    expect(screen.getByTestId("message-document")).toHaveTextContent("notes.txt");
  });

  it("is selectable as a whole, with the label kept out of the copied text", () => {
    render(<TranscriptList {...listProps([{ kind: "steer", text: "copy me" }])} />);
    const note = screen.getByTestId("steer-note");
    // .transcript-msg-body is the feed's user-select:text surface (index.css).
    expect(note.classList.contains("transcript-msg-body")).toBe(true);
    expect(note.textContent).toBe("copy me");
  });
});
