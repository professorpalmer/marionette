// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api, type Session } from "../lib/api";
import { SessionFork } from "../components/SessionFork";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });
const source: Session = { id: "parent", title: "Source", created: 1 };
const child: Session = { id: "child", title: "Fork of Source", created: 2,
  forked_from: { parent_id: "parent", at_event_id: 2 } };
const preview = { revision: "a".repeat(64), boundaries: [{ event_id: 2, label: "Done", role: "assistant" }] };

it("previews explicit boundaries, blocks duplicate submission and opens the child", async () => {
  vi.spyOn(api, "previewSessionFork").mockResolvedValue(preview);
  let complete: (value: Session) => void = () => { throw new Error("not pending"); };
  const fork = vi.spyOn(api, "forkSession").mockImplementation(() => new Promise((resolve) => { complete = resolve; }));
  const onSelect = vi.fn();
  const onCreated = vi.fn();
  render(<SessionFork session={source} sessions={[source]} onSelect={onSelect} onCreated={onCreated} />);
  fireEvent.click(screen.getByRole("button", { name: "Fork session" }));
  await screen.findByLabelText("Fork after saved message");
  const create = screen.getByRole("button", { name: "Create fork" });
  fireEvent.click(create);
  fireEvent.click(create);
  expect(fork).toHaveBeenCalledTimes(1);
  expect(fork).toHaveBeenCalledWith({ session_id: "parent", event_id: 2, revision: preview.revision, request_id: expect.any(String) });
  complete(child);
  fireEvent.click(await screen.findByRole("button", { name: "Open Fork of Source" }));
  expect(onCreated).toHaveBeenCalledWith(child);
  expect(onSelect).toHaveBeenCalledWith("child");
});

it("retains retry identity after failure and exposes ancestry selection", async () => {
  vi.spyOn(api, "previewSessionFork").mockResolvedValue(preview);
  const fork = vi.spyOn(api, "forkSession").mockRejectedValue(new Error("Source changed. Refresh boundaries."));
  const onSelect = vi.fn();
  render(<SessionFork session={child} sessions={[source, child]} onSelect={onSelect} onCreated={vi.fn()} />);
  fireEvent.click(screen.getByRole("button", { name: "Source" }));
  expect(onSelect).toHaveBeenCalledWith("parent");
  fireEvent.click(screen.getByRole("button", { name: "Fork session" }));
  fireEvent.click(await screen.findByRole("button", { name: "Create fork" }));
  expect((await screen.findByRole("alert")).textContent).toContain("Source changed");
  fireEvent.click(screen.getByRole("button", { name: "Create fork" }));
  await waitFor(() => expect(fork).toHaveBeenCalledTimes(2));
  expect(fork.mock.calls[0]).toEqual(fork.mock.calls[1]);
});
