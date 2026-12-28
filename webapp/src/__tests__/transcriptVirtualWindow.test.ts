import { describe, expect, it } from "vitest";
import { restoreFeedScrollAfterFocus } from "../components/conversation/transcriptVirtualWindow";

describe("transcriptVirtualWindow", () => {

  it("restores saved offset when unpinned, bottom when pinned", () => {
    expect(
      restoreFeedScrollAfterFocus({
        savedScrollTop: 1400,
        pinned: false,
        settling: false,
        scrollHeight: 8000,
      }),
    ).toBe(1400);
    expect(
      restoreFeedScrollAfterFocus({
        savedScrollTop: 1400,
        pinned: true,
        settling: false,
        scrollHeight: 8000,
      }),
    ).toBe(8000);
    expect(
      restoreFeedScrollAfterFocus({
        savedScrollTop: 1400,
        pinned: false,
        settling: true,
        scrollHeight: 8000,
      }),
    ).toBe(8000);
  });
});
