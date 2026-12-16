import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import TranscriptEmptyState, { emptySessionContext } from "../components/conversation/TranscriptEmptyState";
import type { Session } from "../lib/api";
import { OPEN_ONBOARDING_EVENT, recentSessionRows, sessionAge, workspaceName } from "../lib/sessionNav";

function session(id: string, title: string, created: number, extra: Partial<Session> = {}): Session {
  return { id, title, created, ...extra };
}

afterEach(() => vi.restoreAllMocks());

describe("empty session context", () => {
  it("needs a model only when no key is ready and the pilot is not local", () => {
    expect(emptySessionContext({ driver: "qwen3-coder-30b", pilot_ready: false })).toEqual({ needsModel: true });
    expect(emptySessionContext({ driver: "local:qwen", pilot_ready: false }).needsModel).toBe(false);
    expect(emptySessionContext({ driver: "openrouter:x", pilot_ready: true }).needsModel).toBe(false);
    expect(emptySessionContext(null).needsModel).toBe(false);
  });

  it("calls the durable Home workspace Home, not its folder name", () => {
    expect(workspaceName("/Users/a/.pmharness/home")).toBe("Home");
    expect(workspaceName("C:\\code\\api\\")).toBe("api");
  });

  it("shows the Marionette tagline when a model can run", () => {
    render(<TranscriptEmptyState transcriptStale={false} itemCount={0} context={{ needsModel: false }} />);
    expect(screen.getByRole("heading", { name: "Marionette" })).toBeTruthy();
    expect(screen.getByText("Any model drives. Puppetmaster does the work.")).toBeTruthy();
  });

  it("shows Connect a model instead of the heading when no model can run", () => {
    const opened = vi.fn();
    window.addEventListener(OPEN_ONBOARDING_EVENT, opened);
    render(<TranscriptEmptyState transcriptStale={false} itemCount={0} context={{ needsModel: true }} />);
    fireEvent.click(screen.getByRole("button", { name: "Connect a model" }));
    expect(opened).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("heading", { name: "Marionette" })).toBeNull();
    window.removeEventListener(OPEN_ONBOARDING_EVENT, opened);
  });
});

describe("recentSessionRows", () => {
  it("keeps at most four reopenable rows, newest first", () => {
    const rows = Array.from({ length: 7 }, (_, i) => session(`s${i}`, `Task ${i}`, i));
    expect(recentSessionRows(rows, "s6", 4).map((r) => r.id)).toEqual(["s5", "s4", "s3", "s2"]);
  });

  it("orders by last activity, as the sidebar does", () => {
    const old = { ...session("old", "Old but active", 1), updated: 100 };
    const fresh = session("fresh", "New and idle", 50);
    expect(recentSessionRows([fresh, old], null, 4).map((r) => r.id)).toEqual(["old", "fresh"]);
  });

});

describe("sessionAge", () => {
  it("reads like a sidebar", () => {
    const now = 1_000_000_000_000;
    expect(sessionAge(now / 1000 - 10, now)).toBe("Just now");
    expect(sessionAge(now / 1000 - 3 * 3600, now)).toBe("3 h ago");
    expect(sessionAge(now / 1000 - 86400, now)).toBe("Yesterday");
  });
});
