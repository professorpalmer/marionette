import { describe, expect, it } from "vitest";
import { hostHasLayout, safePtyDims } from "../components/terminalDims";

describe("safePtyDims", () => {

  it("falls back when FitAddon reports 0x0", () => {
    expect(safePtyDims(0, 0)).toEqual({ cols: 80, rows: 24 });
  });
});

describe("hostHasLayout", () => {
  it("is false for null or zero-size hosts", () => {
    expect(hostHasLayout(null)).toBe(false);
    expect(hostHasLayout({ clientWidth: 0, clientHeight: 40 } as HTMLElement)).toBe(false);
  });
});
