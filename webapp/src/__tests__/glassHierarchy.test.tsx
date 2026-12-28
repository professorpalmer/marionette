import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import ProviderKeyBanner from "../components/ProviderKeyBanner";
import { TITLEBAR_CHROME_PAD_X_PX, TITLEBAR_TRAFFIC_PAD_PX } from "../lib/titlebarSafe";

describe("top strip clearance", () => {
  it("drops the traffic-light pad for a strip right of the open rail", () => {
    const rect = vi
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockReturnValue({ left: 260, top: 0, right: 900, bottom: 30, width: 640, height: 30, x: 260, y: 0, toJSON: () => ({}) });
    render(<ProviderKeyBanner onAddKey={vi.fn()} />);
    const strip = screen.getByTestId("provider-key-banner");
    // A strip right of an open left rail does not need the traffic-light pad.
    expect(strip.style.paddingLeft).toBe(`${TITLEBAR_CHROME_PAD_X_PX}px`);
    expect(TITLEBAR_CHROME_PAD_X_PX).toBeLessThan(TITLEBAR_TRAFFIC_PAD_PX);
    rect.mockRestore();
  });
});
