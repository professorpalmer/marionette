import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import StatePane from "../components/StatePane";
import { api } from "../lib/api";
import { dispatchProjectSelected } from "../lib/panelTransition";
import {
  DEFAULT_STATE_PANE_VISIBLE_CARDS,
  STATE_PANE_VISIBLE_CARDS_KEY,
} from "../lib/statePaneVisibility";
import { clearSWRCache } from "../lib/useStaleWhileRevalidate";

vi.mock("../lib/api", () => ({
  api: {
    getCodegraph: vi.fn().mockResolvedValue({ status: "none" }),
    getWikiStatus: vi.fn().mockResolvedValue({ status: "not_configured", configured: false }),
    getWikiGraph: vi.fn().mockResolvedValue({ status: "not_configured", nodes: [], edges: [] }),
    mcp: vi.fn().mockResolvedValue({ servers: [], tools: [] }),
    environmentReadiness: vi.fn().mockResolvedValue({
      browser: { available: false, path: null, remedy: "" },
      python_analyzer: { available: false, path: null, remedy: "" },
      typescript_analyzer: { available: false, path: null, remedy: "" },
      workspace_root: "",
    }),
  },
}));

vi.mock("../components/McpPane", () => ({
  default: () => <div data-testid="mcp-pane" />,
}));

describe("StatePane card visibility selector", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    clearSWRCache();
  });

  it("says why a folder has no CodeGraph index", async () => {
    const reason = "CodeGraph does not index your home folder. Open a project folder.";
    vi.mocked(api.getCodegraph).mockResolvedValueOnce({ status: "none", reason } as Awaited<ReturnType<typeof api.getCodegraph>>);
    dispatchProjectSelected("/Users/me");
    render(<StatePane artifacts={[]} />);
    expect(await screen.findByText("not indexed")).toBeInTheDocument();
    if (!screen.queryByText(reason)) fireEvent.click(screen.getByText("CodeGraph"));
    expect(screen.getByText(reason)).toBeInTheDocument();
    expect(screen.queryByText("no workspace")).toBeNull();
    dispatchProjectSelected("");
  });

  it("toggles a card and persists the choice under the versioned key", async () => {
    render(<StatePane artifacts={[]} />);

    fireEvent.click(screen.getByRole("button", { name: "Show Environment" }));
    expect(screen.getByTestId("state-card-environment")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Hide Environment" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    const stored = JSON.parse(localStorage.getItem(STATE_PANE_VISIBLE_CARDS_KEY) || "{}");
    expect(stored).toMatchObject({
      ...DEFAULT_STATE_PANE_VISIBLE_CARDS,
      environment: true,
    });

    fireEvent.click(screen.getByRole("button", { name: "Hide Wiki" }));
    expect(screen.queryByTestId("state-card-wiki")).toBeNull();
  });
});
