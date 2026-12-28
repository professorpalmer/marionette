import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import ArchivedChatsPane from "../components/ArchivedChatsPane";
import { api, type Session } from "../lib/api";
import { SESSION_UNARCHIVED_EVENT } from "../lib/sessionNav";

vi.mock("../lib/api", () => ({ api: { sessionsBank: vi.fn(), archiveSession: vi.fn() } }));

const live: Session = { id: "live", title: "Live chat", created: 3, workspace_root: "/w/site" };
const older: Session = { id: "older", title: "Older idea", created: 1, archived: true, workspace_root: "/w/marionette" };
const newer: Session = { id: "newer", title: "Newer idea", created: 2, archived: true, workspace_root: "/w/marionette" };

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.sessionsBank).mockResolvedValue([live, older, newer]);
  vi.mocked(api.archiveSession).mockResolvedValue({ ok: true });
});
afterEach(cleanup);

it("unarchives a chat, drops its row and tells the rail", async () => {
  const unarchived = vi.fn();
  window.addEventListener(SESSION_UNARCHIVED_EVENT, unarchived);
  render(<ArchivedChatsPane onOpenSession={() => {}} />);
  await screen.findAllByTestId("archived-chat-row");
  await act(async () => { fireEvent.click(screen.getAllByRole("button", { name: "Unarchive" })[0]); });
  window.removeEventListener(SESSION_UNARCHIVED_EVENT, unarchived);
  expect(api.archiveSession).toHaveBeenCalledWith("newer", false);
  expect(screen.getAllByTestId("archived-chat-row")).toHaveLength(1);
  expect(unarchived).toHaveBeenCalledOnce();
});

it("reads again after a failed read", async () => {
  vi.mocked(api.sessionsBank).mockRejectedValueOnce(new Error("backend restart"));
  vi.mocked(api.sessionsBank).mockResolvedValueOnce([]);
  render(<ArchivedChatsPane onOpenSession={() => {}} />);
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  expect(await screen.findByTestId("archived-chats-empty")).toBeInTheDocument();
  expect(api.sessionsBank).toHaveBeenCalledTimes(2);
});
