// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import BrowserPane from "../components/BrowserPane";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it("names each tab close button and shows it for keyboard focus", () => {
  vi.stubGlobal("harnessIPC", {
    setBrowserContext: vi.fn().mockResolvedValue({ ok: true }),
    onActivateBrowserTab: () => () => {},
  });
  render(<BrowserPane sessionId="s" />);
  fireEvent.click(screen.getByTitle("New Tab"));
  const closes = screen.getAllByRole("button", { name: /^Close / });
  expect(closes).toHaveLength(2);
  for (const close of closes) expect(close).toHaveAttribute("title", "Close tab");
  expect(closes.some((close) => close.className.includes("focus-visible:opacity-100"))).toBe(true);
});
