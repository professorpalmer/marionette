import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import ConversationHeader from "../components/conversation/ConversationHeader";

describe("titlebar-safe clearance", () => {

  it("ConversationHeader owns the project: a click opens the folder menu", () => {
    render(
      <ConversationHeader
        pillStatus="done"
        heading={{ title: "Fix the calc bug", project: "proj", branch: "master" }}
      />,
    );
    const project = screen.getByTestId("header-project");
    expect(project).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(project);
    expect(project).toHaveAttribute("aria-expanded", "true");
    // jsdom has no width, so the narrow-header rule hides the chip from role queries.
    expect(screen.getByText(/Open Folder/).closest('[role="menuitem"]')).toBeInTheDocument();
    expect(screen.queryByText("Local")).toBeNull();
    expect(screen.getAllByText("master")).toHaveLength(1);
  });
});
