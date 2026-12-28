import { afterEach, describe, expect, it } from "vitest";
import { appendMemoryProposal } from "../components/conversation/swarmPoll";
import { rememberResolvedMemoryProposal, setActiveMemoryProposalSession } from "../lib/memoryProposalResolution";

describe("memoryProposalResolution", () => {
  afterEach(() => {
    sessionStorage.clear();
    setActiveMemoryProposalSession("");
  });

  it("appendMemoryProposal ignores a saved id after session switch replay", () => {
    setActiveMemoryProposalSession("sess-a");
    rememberResolvedMemoryProposal("sess-a", "memprop_1");
    expect(appendMemoryProposal([], { id: "memprop_1", text: " demo kit", category: "fact" })).toEqual([]);
  });
});
