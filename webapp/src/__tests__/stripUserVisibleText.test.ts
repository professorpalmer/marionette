import { describe, expect, it } from "vitest";
import { transcriptResponseToItems } from "../components/Conversation";

const TRAILER =
  "\n\n[context for this turn]\n" +
  "CODEGRAPH HAS ALREADY BEEN QUERIED FOR THIS TASK. The relevant " +
  "symbols are below.\n\n## CodeGraph\n- **Foo**\n";

describe("transcriptResponseToItems strips trailers", () => {
  it("scrubs user text on the display mapping path", () => {
    const items = transcriptResponseToItems({
      display: [
        { type: "message", role: "user", text: "hello" + TRAILER },
        { type: "message", role: "assistant", text: "ok" + TRAILER },
      ],
    });
    const user = items.find((i) => i.kind === "msg" && i.msg.role === "user");
    const assistant = items.find(
      (i) => i.kind === "msg" && i.msg.role === "assistant",
    );
    expect(user && user.kind === "msg" ? user.msg.text : null).toBe("hello");
    // Assistant text is not scrubbed — only user-visible user turns.
    expect(assistant && assistant.kind === "msg" ? assistant.msg.text : null).toBe(
      "ok" + TRAILER,
    );
  });
});
