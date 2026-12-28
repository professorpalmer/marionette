import { describe, expect, it } from "vitest";
import { render } from "@testing-library/react";
import { Markdown } from "../components/TranscriptList";

function caretOf(container: HTMLElement): HTMLElement {
  const carets = container.querySelectorAll(".transcript-stream-caret");
  expect(carets).toHaveLength(1);
  return carets[0] as HTMLElement;
}

// A caret beside a block element gets a line box of its own, so the bubble
// shrinks a line when streaming stops and everything below it jumps.
describe("streaming caret", () => {

  it("sits inside an open code fence", () => {
    const { container } = render(<Markdown streaming text={"Run:\n```bash\necho hi\n"} />);
    expect(caretOf(container).parentElement?.tagName).toBe("PRE");
  });
});
