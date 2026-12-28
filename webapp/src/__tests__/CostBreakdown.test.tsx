import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import CostBreakdown, { cacheHitDisplay, delegationSavingsCredited, listPriceValueHeading, listPriceValueTotal, listPriceValueWeakestBasis, routingSavingsCredited, type CostBreakdownData } from "../components/CostBreakdown";

const baseData: CostBreakdownData = {
  tokens_used: 12_000,
  est_cost_usd: 0.12,
  cache_savings_usd: 0.04,
  cache_savings_basis: "catalog",
  tool_output_tokens_saved: 736_100,
  tool_output_savings_usd: 0.02,
};

describe("CostBreakdown receipt", () => {

  it("can omit the app-run hero and keep why-you-saved rows", () => {
    render(<CostBreakdown data={baseData} hero={false} />);

    expect(screen.queryByText("Spend")).toBeNull();
    expect(screen.queryByText("At list price")).toBeNull();
    expect(screen.queryByText("Less than list price")).toBeNull();
    expect(screen.getByText("Why list-price is lower")).toBeTruthy();
    expect(screen.getByText("Prompt-cache value")).toBeTruthy();
    expect(screen.getByText("Compact tool outputs")).toBeTruthy();
    expect(screen.getByText(/since you opened Marionette/)).toBeTruthy();
  });
});

describe("CostBreakdown accounting helpers", () => {
  it("credits only supported routing and delegation bases", () => {
    expect(routingSavingsCredited("actual_usage", 1.2)).toBe(1.2);
    expect(routingSavingsCredited("estimated", 1.2)).toBe(1.2);
    expect(routingSavingsCredited("unknown", 1.2)).toBe(0);
    expect(delegationSavingsCredited("actual_usage", 1.2)).toBe(1.2);
    expect(delegationSavingsCredited("estimated", 1.2)).toBe(0);
    expect(delegationSavingsCredited("unknown", 1.2)).toBe(0);
  });

  it("keeps additive value mechanisms separate and labels the weakest basis", () => {
    const data: CostBreakdownData = {
      tokens_used: 1_000,
      est_cost_usd: 0.10,
      cache_savings_gross_usd: 2.50,
      cache_savings_basis: "catalog",
      cache_saved_usd_swarm: 0.90,
      swarm_cache_savings_basis: "actual_usage",
      delegation_saved_usd: 0.42,
      delegation_savings_basis: "actual_usage",
      routing_saved_usd: 9,
      routing_savings_basis: "estimated",
      tool_output_savings_usd: 0.76,
    };

    expect(listPriceValueTotal(data)).toBeCloseTo(4.58, 8);
    expect(listPriceValueWeakestBasis(data)).toBe("estimated");
    expect(listPriceValueHeading("estimated")).toBe("List-price value (est.)");
    expect(listPriceValueHeading("partial")).toBe("List-price value (partial)");
  });
});

describe("cache hit helpers", () => {

  it("prefers the combined prompt ratio, then a priced lane with reads", () => {
    expect(cacheHitDisplay({
      prompt_cache_hit_ratio: 0.92,
      prompt_cache_read_tokens: 92_000,
      pilot_cache_hit_ratio: 0.70,
      pilot_cache_read_tokens: 7_000,
    }).percent).toBe("92%");

    expect(cacheHitDisplay({
      prompt_cache_hit_ratio: null,
      prompt_cache_read_tokens: 0,
      pilot_cache_hit_ratio: 0.75,
      pilot_cache_read_tokens: 7_500,
    }).percent).toBe("75%");

    expect(cacheHitDisplay({
      prompt_cache_hit_ratio: 0,
      prompt_cache_read_tokens: 0,
      tokens_cached: 0,
    }).percent).toBeNull();
  });
});
