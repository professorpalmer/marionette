import { describe, expect, it } from "vitest";
import { commandTitle, commandTitleText, toolTitle } from "../lib/commandTitle";
import vectors from "./fixtures/commandTitle.vectors.json";

function text(command: string, running = false): string | null {
  const title = commandTitle(command, running);
  return title ? commandTitleText(title) : null;
}

describe("commandTitle", () => {
  it.each(vectors.map((v) => ({ ...v, running: "running" in v && v.running === true })))(
    "$title <- $command",
    ({ command, running, title }) => {
      expect(text(command, running)).toBe(title);
    },
  );

  it("splits the title into kind, verb and rest", () => {
    expect(commandTitle("rg -n foo src | head", false)).toEqual({ kind: "search", verb: "Searched", rest: "src for “foo”" });
    expect(commandTitle("git push", true)).toEqual({ kind: "git", verb: "Pushing", rest: "" });
  });

  // A step that changes something is in the title, however long the chain is.
  it("never hides a write", () => {
    const title = text("ls a; cat b; rg c d; ls e; rm -rf build && git push && cat f; pkill node; npm install") ?? "";
    for (const part of ["deleted build", "pushed", "stopped node", "installed packages"]) {
      expect(title.toLowerCase()).toContain(part);
    }
  });

  it("gives some title or null for broken input", () => {
    for (const cmd of ["", "   ", "'", "\"", "$(", "`", "<<", "cat <<EOF", "a | | b", "&&", ";;;", "((((", "x=1", "é \"ü", "\\", "for", "done", "git", "rm", "> out", "2>&1", "xargs", "sudo"]) {
      expect(() => text(cmd)).not.toThrow();
    }
  });

  it.each([
    ["$(", "$("],
    ["quoted $(", "bash -c \"$("],
    ["pipes", "a|"],
    ["xargs", "xargs "],
    ["uv run", "uv run "],
    ["sudo", "sudo "],
    ["here-documents", "cat <<E\n"],
    ["globs", "ls */"],
    ["slashes", "ls /"],
    ["finds", "find -name x "],
  ])("stays fast and does not fill the stack: %s", (_name, part) => {
    const start = performance.now();
    expect(() => text(part.repeat(20_000), true)).not.toThrow();
    expect(performance.now() - start).toBeLessThan(2000);
  });

  // Rules that no shared vector reaches. The Rust table is the reference.
  it.each([
    ["xargs -n 1 rm", "Deleted files"],
    ["find . -name '*.log' | xargs rm -f", "Looked for .log files, deleted files"],
    ["uv run python -m pytest -q", "Ran the tests"],
    ["uv pip install rich", "Installed rich"],
    ["sleep 0.5", "Waited 0.5 s"],
    ["sleep $n", "Waited"],
    ["wget -O a.zip https://www.example.com/a.zip", "Downloaded from example.com"],
    ["tar -xzf a.tgz", "Unpacked a.tgz"],
    ["ls 'src/**'", "Listed everything in src"],
    ["npm run", "Listed scripts"],
    ["node --version", "Checked the JavaScript version"],
    ["git checkout -b topic", "Made branch topic"],
    ["gh api repos/x -X PATCH", "Changed GitHub"],
    ["make constructor", "Ran make constructor"],
  ])("%s", (command, title) => {
    expect(text(command)).toBe(title);
  });
});

describe("toolTitle", () => {
  it("names a tool in plain words", () => {
    expect(toolTitle("query_wiki")).toEqual({ past: "Asked", now: "Asking", object: "the wiki" });
    expect(toolTitle("run_ipython")).toEqual({ past: "Ran", now: "Running", object: "some Python" });
  });

  it("gives null for a tool that the app names by its own words", () => {
    expect(toolTitle("read_file")).toBeNull();
    expect(toolTitle("constructor")).toBeNull();
  });
});
