import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import SkillsPane from "../components/SkillsPane";
import { api } from "../lib/api";

beforeEach(() => vi.restoreAllMocks());

it("says that the read failed, not that there are no skills", async () => {
  vi.spyOn(api, "skills").mockRejectedValue(new Error("backend restart"));
  vi.spyOn(api, "rules").mockResolvedValue([]);
  render(<SkillsPane />);
  expect(await screen.findByText("Could not read skills. The next try is in a few seconds.")).toBeInTheDocument();
  expect(screen.queryByText(/No active skills yet/)).toBeNull();
});

it("reports a Distill that did not finish", async () => {
  vi.spyOn(api, "skills").mockResolvedValue([]);
  vi.spyOn(api, "rules").mockResolvedValue([]);
  vi.spyOn(api, "skillDistill").mockRejectedValue(new Error("no finished session"));
  render(<SkillsPane />);
  fireEvent.click(await screen.findByRole("button", { name: /Distill/i }));
  expect(await screen.findByText("Distill did not finish. Try again.")).toBeInTheDocument();
});
