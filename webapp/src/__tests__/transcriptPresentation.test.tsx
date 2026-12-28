import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { getProcessSelection } from "../lib/processes";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TranscriptList, clearActivityFoldPrefs, groupAgentActivity, collapseDuplicateFailedRoutingItems, type Item } from "../components/TranscriptList";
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

describe("transcript presentation contract", () => {

  it.each(["\n\n", " "])("renders substantive prose after an opening status with separator %j", (separator) => {
    const text = `Investigating...${separator}All recorded results agree.`;
    const { container } = render(
      <TranscriptList {...listProps([{ kind: "msg", msg: { role: "assistant", text } }])} />,
    );

    expect(container.textContent).toContain("Investigating...");
    expect(screen.getByText(/All recorded results agree\./)).toBeVisible();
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
});

describe("steer clamp", () => {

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
});
