import { describe, expect, it } from "vitest";
import {
  tokenizeClickableOutput,
  pathTokenInCodeLine,
  isSingleShellCommandFence,
} from "../lib/clickableOutput";

describe("tokenizeClickableOutput", () => {
  it("tokenizes https URLs and file paths with line numbers", () => {
    const segs = tokenizeClickableOutput(
      "see https://example.com/docs and harness/foo.py:12 next\nplain",
    );
    const kinds = segs.map((s) => s.kind);
    expect(kinds).toContain("url");
    expect(kinds).toContain("file");
    expect(kinds).toContain("text");
    const url = segs.find((s) => s.kind === "url");
    expect(url && url.kind === "url" ? url.href : null).toBe("https://example.com/docs");
    const file = segs.find((s) => s.kind === "file");
    expect(file && file.kind === "file" ? file.path : null).toBe("harness/foo.py:12");
  });

  it("keeps ~/ in a path and leaves the period after a spill address", () => {
    const segs = tokenizeClickableOutput("at ~/dir/file.ts:12, saved to spill://s1/call_a.");
    expect(segs.find((s) => s.kind === "file")).toMatchObject({ path: "~/dir/file.ts:12" });
    expect(segs.find((s) => s.kind === "spill")).toMatchObject({ uri: "spill://s1/call_a" });
  });

  it("keeps the parentheses of an address, and an email is no file", () => {
    const segs = tokenizeClickableOutput("(see https://en.wikipedia.org/wiki/Foo_(bar)). Mail me@example.com or john.doe@example.com");
    expect(segs.find((s) => s.kind === "url")).toMatchObject({ href: "https://en.wikipedia.org/wiki/Foo_(bar)" });
    expect(segs.some((s) => s.kind === "file")).toBe(false);
  });

  it("takes a whole path, and never a part of a name", () => {
    const paths = (line: string) => tokenizeClickableOutput(line).flatMap((s) => (s.kind === "file" ? [s.path] : []));
    expect(paths("error: /tmp/build/foo.py:12")).toEqual(["/tmp/build/foo.py:12"]);
    // The whole name, not "src/config.properti".
    expect(paths("see src/config.properties")).toEqual(["src/config.properties"]);
    expect(paths("/a/app.ts and more/x.txt")).toEqual(["/a/app.ts", "more/x.txt"]);
    expect(paths("at /Users/dev/My Projects/app.test.ts:12 now")).toEqual(["/Users/dev/My Projects/app.test.ts:12"]);
    expect(paths("mail john.doe+tag@example.com")).toEqual([]);
    expect(paths("cd /tmp/work then run app.py")).toEqual(["app.py"]);
    expect(paths("in node_modules/@types/node/index.d.ts")).toEqual(["node_modules/@types/node/index.d.ts"]);
    expect(paths("in node_modules/.pnpm/a@1.2.0/b.js")).toEqual(["node_modules/.pnpm/a@1.2.0/b.js"]);
    expect(paths("@scope/pkg.js and git@github.com/a/b.ts")).toEqual([]);
    expect(paths("+src/a.ts")).toEqual(["src/a.ts"]);
    expect(paths("+a.ts and src/foo+bar.ts:3")).toEqual(["a.ts", "src/foo+bar.ts:3"]);
    expect(paths("from bob@2x.com")).toEqual([]);
    expect(paths("{logo@2x.png}")).toEqual(["logo@2x.png"]);
    expect(paths("logo@2x.png\u2014done, src/application.properties")).toEqual(["logo@2x.png", "src/application.properties"]);
    expect(tokenizeClickableOutput("spill://sess1/evil/extra").some((x) => x.kind === "spill")).toBe(false);
    expect(tokenizeClickableOutput("See spill://sess1/call_1.").some((x) => x.kind === "spill")).toBe(true);
    expect(paths("I drew `logo@2x.png`.")).toEqual(["logo@2x.png"]);
    expect(paths("wrote logo@2x.png and assets/logo@3x.png")).toEqual(["logo@2x.png", "assets/logo@3x.png"]);
    expect(tokenizeClickableOutput("see HTTPS://EXAMPLE.COM/docs").some((x) => x.kind === "url")).toBe(true);
  });

  it("tokenizes spill:// URIs", () => {
    const segs = tokenizeClickableOutput(
      "saved to spill://sess1/call_a — read_file works\n",
    );
    const spill = segs.find((s) => s.kind === "spill");
    expect(spill && spill.kind === "spill" ? spill.uri : null).toBe("spill://sess1/call_a");
  });

  it("leaves non-path text alone", () => {
    const segs = tokenizeClickableOutput("ok\nexit 0\n");
    expect(segs.every((s) => s.kind === "text")).toBe(true);
    expect(segs.map((s) => (s.kind === "text" ? s.text : "")).join("")).toBe("ok\nexit 0\n");
  });

  it("does not treat shell launchers as file paths", () => {
    const segs = tokenizeClickableOutput("running npm.cmd\n");
    expect(segs.every((s) => s.kind === "text")).toBe(true);
  });

  it("does not treat npm package specs as file paths", () => {
    const segs = tokenizeClickableOutput(
      "critical tar@6.2.1 and @anysphere/ui plus @cursor/july@0.1.40\n",
    );
    expect(segs.every((s) => s.kind === "text")).toBe(true);
  });

  it("tokenizes quoted and unquoted spaced paths without prose spam", () => {
    const spaced = tokenizeClickableOutput(
      "boom /Users/me/My Projects/app.ts:3\n",
    );
    const spacedFile = spaced.find((s) => s.kind === "file");
    expect(spacedFile && spacedFile.kind === "file" ? spacedFile.path : null).toBe(
      "/Users/me/My Projects/app.ts:3",
    );

    const quoted = tokenizeClickableOutput(
      'open "/Users/me/My Projects/app.ts" ok\n',
    );
    const quotedFile = quoted.find((s) => s.kind === "file");
    expect(quotedFile && quotedFile.kind === "file" ? quotedFile.path : null).toBe(
      "/Users/me/My Projects/app.ts",
    );

    const prose = tokenizeClickableOutput("see my file please\n");
    expect(prose.every((s) => s.kind === "text")).toBe(true);
  });
});

describe("pathTokenInCodeLine", () => {
  it("extracts tree listing paths", () => {
    expect(pathTokenInCodeLine("├── poll_loop.py:12  # note")).toEqual({
      before: "├── ",
      path: "poll_loop.py:12",
      after: "  # note",
    });
  });
});

describe("isSingleShellCommandFence", () => {
  it("accepts shell language single lines", () => {
    expect(isSingleShellCommandFence("pytest -q", "language-bash")).toBe(true);
    expect(isSingleShellCommandFence("ls", "language-sh")).toBe(true);
  });

  it("accepts shell-like text without language", () => {
    expect(isSingleShellCommandFence("git status")).toBe(true);
  });

  it("rejects multi-line or non-shell fences", () => {
    expect(isSingleShellCommandFence("a\nb", "language-bash")).toBe(false);
    expect(isSingleShellCommandFence("const x = 1", "language-ts")).toBe(false);
  });
});
