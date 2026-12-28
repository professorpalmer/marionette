import { describe, expect, it } from "vitest";
import { publishTaskProfile, subscribeTaskProfile } from "../lib/taskProfileChrome";

describe("taskProfileChrome", () => {

  it("publishes only valid profiles to subscribers", () => {
    const seen: string[] = [];
    const unsub = subscribeTaskProfile((chip) => seen.push(chip.profile));
    publishTaskProfile({ profile: "deep", source: "escalation", escalated_from: "standard" });
    publishTaskProfile({ profile: "nope" });
    unsub();
    expect(seen).toEqual(["DEEP"]);
  });
});
