import { describe, expect, it } from "vitest";
import { formatContextWindow, formatPrice } from "../lib/pilotModelFacts";

describe("modelFactParts", () => {

  it("formats prices and windows", () => {
    expect(formatPrice(0)).toBe("$0");
    expect(formatPrice(2)).toBe("$2.00");
    expect(formatPrice(0.09999999999999999)).toBe("$0.10");
    expect(formatPrice(0.435)).toBe("$0.44");
    expect(formatPrice(0.0399)).toBe("$0.04");
    expect(formatPrice(15)).toBe("$15");
    expect(formatPrice(12.5)).toBe("$12.5");
    expect(formatPrice(150)).toBe("$150");
    expect(formatContextWindow(262144)).toBe("262k");
    expect(formatContextWindow(1_000_000)).toBe("1M");
  });
});
