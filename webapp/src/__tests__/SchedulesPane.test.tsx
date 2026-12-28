import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import SchedulesPane from "../components/SchedulesPane";
import { api } from "../lib/api";

vi.mock("../lib/api", () => ({
  api: {
    getSchedules: vi.fn(),
    enableSchedule: vi.fn(),
    disableSchedule: vi.fn(),
    runScheduleNow: vi.fn(),
    getScheduleHistory: vi.fn(),
  },
}));

const getSchedules = vi.mocked(api.getSchedules);
const disableSchedule = vi.mocked(api.disableSchedule);
const getScheduleHistory = vi.mocked(api.getScheduleHistory);

describe("SchedulesPane", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("expands history via poll", async () => {
    getSchedules.mockResolvedValue({
      schedules: [
        {
          id: "abc",
          name: "nightly",
          objective: "audit",
          cron: "0 2 * * *",
          enabled: true,
          display_status: "ok",
        },
      ],
    });
    getScheduleHistory.mockResolvedValue({
      id: "abc",
      runs: [{ id: "r1", status: "ok", halt_reason: "objective met and verified" }],
    });

    render(<SchedulesPane />);
    await waitFor(() => expect(screen.getByText("nightly")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "History for nightly" }));
    await waitFor(() => {
      expect(getScheduleHistory).toHaveBeenCalledWith("abc", 20);
      expect(screen.getByText(/objective met and verified/)).toBeInTheDocument();
    });
  });
});
