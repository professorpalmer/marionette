import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import TranscriptEmptyState from "../components/conversation/TranscriptEmptyState";
import { OPEN_ONBOARDING_EVENT } from "../lib/sessionNav";

afterEach(() => vi.restoreAllMocks());

describe("empty session context", () => {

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
