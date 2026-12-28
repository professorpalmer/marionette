import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { activateTerminalLink, registerTerminalPathLinks } from "../lib/terminalPathLinks";

describe("activateTerminalLink", () => {
  beforeEach(() => {
    vi.spyOn(window, "dispatchEvent").mockImplementation(() => true);
  });
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("opens file paths via harness-open-file", () => {
    activateTerminalLink("harness/review_memory.py:30");
    const ev = (window.dispatchEvent as ReturnType<typeof vi.fn>).mock.calls
      .map((c) => c[0] as CustomEvent)
      .find((e) => e.type === "harness-open-file");
    expect(ev).toBeTruthy();
    expect((ev as CustomEvent).detail.path).toBe("harness/review_memory.py");
    expect((ev as CustomEvent).detail.line).toBe(30);
  });
});

describe("registerTerminalPathLinks", () => {
  it("registers an ILinkProvider that surfaces path matches", () => {
    const providers: Array<{ provideLinks: Function }> = [];
    const lineText = "trace harness/foo.py:12";
    const term = {
      buffer: {
        active: {
          getLine: () => ({
            translateToString: () => lineText,
          }),
        },
      },
      registerLinkProvider: (provider: { provideLinks: Function }) => {
        providers.push(provider);
        return { dispose: () => undefined };
      },
    };

    registerTerminalPathLinks(term as any);
    expect(providers).toHaveLength(1);

    let links: Array<{ text: string }> | undefined;
    providers[0].provideLinks(1, (result: Array<{ text: string }> | undefined) => {
      links = result;
    });
    expect(links?.map((l) => l.text)).toEqual(["harness/foo.py:12"]);
  });
});
