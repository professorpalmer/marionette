import { beforeEach, describe, expect, it, vi } from "vitest";

const getJSON = vi.fn();
vi.mock("../lib/transport", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../lib/transport")>()),
  getJSON: (...args: unknown[]) => getJSON(...args),
}));

import { api } from "../lib/api";

describe("identical concurrent reads share one request", () => {
  beforeEach(() => { getJSON.mockReset(); });

  it("does not merge different sessions or state-changing reads", () => {
    getJSON.mockImplementation(() => new Promise(() => {}));
    void api.getSessionState({ sessionId: "a" });
    void api.getSessionState({ sessionId: "b" });
    void api.getSessionState({ sessionId: "a", consumeResume: true });
    void api.getSessionState({ sessionId: "a", consumeResume: true });
    expect(getJSON).toHaveBeenCalledTimes(4);
  });
});
