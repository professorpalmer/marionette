import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import PlanCard, { PLAN_FULL_LIST_MAX } from "../components/conversation/PlanCard";
import { api, type Job, type SessionTodoSnapshot } from "../lib/api";
import { clearSessionTodos, publishSessionTodos } from "../lib/sessionTodos";

vi.mock("../lib/api", () => ({
  api: {
    getSessionState: vi.fn(async () => ({ todos: { phases: [] } })),
    sessionTodo: vi.fn(async () => ({ ok: true, todos: { phases: [] } })),
  },
}));

const card = () => document.querySelector("[data-slot=plan-card]");
const mode = () => card()?.getAttribute("data-plan-mode") ?? null;

function plan(...statuses: Array<"pending" | "in_progress" | "completed" | "blocked">): SessionTodoSnapshot {
  return {
    phases: [{ name: "Tasks", tasks: statuses.map((status, i) => ({ content: `step ${i + 1}`, status })) }],
  };
}

describe("PlanCard", () => {
  afterEach(() => {
    clearSessionTodos();
    vi.clearAllMocks();
  });

  it("marks an earlier plan with open steps as from before the last message, until the pilot updates it", () => {
    publishSessionTodos(plan("completed", "in_progress", "pending"), "s");
    const { rerender } = render(<PlanCard sessionId="s" active />);
    expect(mode()).toBe("live");

    rerender(<PlanCard sessionId="s" active={false} />);
    rerender(<PlanCard sessionId="s" active />);
    expect(mode()).toBe("stale");
    expect(screen.getByTestId("plan-card-header")).toHaveTextContent("Plan from before your last message");

    act(() => publishSessionTodos(plan("in_progress", "pending"), "s"));
    expect(mode()).toBe("live");
    expect(screen.queryByTestId("plan-card-header")).toBeNull();
  });

  it("does not bring back a finished plan on the next message", () => {
    publishSessionTodos(plan("completed", "completed"), "s");
    const { rerender } = render(<PlanCard sessionId="s" active />);
    expect(mode()).toBe("live");

    rerender(<PlanCard sessionId="s" active={false} />);
    expect(card()).toBeNull();
    rerender(<PlanCard sessionId="s" active />);
    expect(card()).toBeNull();
  });

  it("keeps the plan while an owned background job is live", () => {
    publishSessionTodos({
      phases: [{ name: "Release", tasks: [{ content: "finish installer", status: "in_progress" }] }],
    }, "sess-background");
    const job = {
      id: "j-background",
      goal: "finish installer",
      status: "running",
      session_id: "sess-background",
      tasks: [],
    } as Job;

    render(<PlanCard sessionId="sess-background" jobs={[job]} active={false} />);

    expect(mode()).toBe("live");
  });

  it("dismiss clears the plan of the owning session", () => {
    publishSessionTodos(plan("pending"), "sess-close");
    render(<PlanCard sessionId="sess-close" active />);
    fireEvent.click(screen.getByRole("button", { name: "Dismiss plan" }));

    expect(api.sessionTodo).toHaveBeenCalledWith({ command: "/todo clear", session_id: "sess-close" });
    expect(card()).toBeNull();
  });

  it("folds a long plan to its closed lead and next open steps, and opens on request", () => {
    const statuses = Array.from({ length: PLAN_FULL_LIST_MAX + 6 }, (_, i) => (
      i < 4 ? "completed" as const : i === 4 ? "in_progress" as const : "pending" as const
    ));
    publishSessionTodos(plan(...statuses), "s");
    render(<PlanCard sessionId="s" />);

    expect(document.querySelectorAll("[data-plan-status]")).toHaveLength(7);
    expect(screen.queryByText("step 1")).toBeNull();
    expect(screen.getByText("step 5")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Show all 14 steps \(7 more\)/ }));
    expect(document.querySelectorAll("[data-plan-status]")).toHaveLength(14);
    expect(screen.getByRole("button", { name: "Show fewer steps" })).toHaveAttribute("aria-expanded", "true");
  });

  it("hides a plan stamped for a different conversation", () => {
    publishSessionTodos(plan("pending"), "sess-arena");
    render(<PlanCard sessionId="sess-marionette" />);
    expect(card()).toBeNull();
  });
});
