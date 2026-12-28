import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { getOnboardingState, resetOnboardingForTests, shouldAutoOpenOnboardingWizard, skipFirstRun } from "./onboardingStore";

describe("onboardingStore", () => {
  beforeEach(() => {
    localStorage.clear();
    resetOnboardingForTests(false);
  });

  afterEach(() => {
    delete (window as Window & { __HARNESS_INSPECT__?: boolean }).__HARNESS_INSPECT__;
    resetOnboardingForTests(true);
  });

  it("migrates legacy pmharness.wizardSeen into configured and firstRunSkipped", () => {
    localStorage.setItem("pmharness.wizardSeen", "1");
    resetOnboardingForTests(false);
    const state = getOnboardingState();
    expect(state.configured).toBe(true);
    expect(state.firstRunSkipped).toBe(true);
  });

  it("persists skipFirstRun and blocks auto-open", () => {
    skipFirstRun();
    expect(getOnboardingState().firstRunSkipped).toBe(true);
    expect(localStorage.getItem("pmharness.onboarding.firstRunSkipped")).toBe("1");
    expect(localStorage.getItem("pmharness.wizardSeen")).toBe("1");
    expect(shouldAutoOpenOnboardingWizard()).toBe(false);
  });

  it("auto-opens when unconfigured and not skipped", () => {
    expect(shouldAutoOpenOnboardingWizard()).toBe(true);
  });
});
