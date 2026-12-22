import { describe, expect, it } from "vitest";
import { commandTitle, titleText, toolTitle } from "../lib/commandTitle";

const ran = (command: string, note?: string) => titleText(commandTitle(command, note, false));

describe("commandTitle", () => {
  it("shows the note of the model as it is", () => {
    expect(commandTitle("rg -n login src | head", "Find login code\n in src", true)).toEqual({ verb: "Find", rest: "login code in src" });
    expect(ran("rm -rf build", "Tidy")).toBe("Tidy");
  });

  // The native client has the same examples in `crates/command-title`.
  it.each([
    ["git status", "Ran git status"],
    ["cd ~/app && npm test", "Ran npm test"],
    ["cd ~/app", "Ran cd ~/app"],
    ["cd a&&cd 'b c' && ls", "Ran ls"],
    ["cd ~/app; sed -n 730,800p harness/send_loop.py; grep -n x harness/send_loop.py | head -80", "Ran sed … send_loop.py"],
    ["FOO=1 /usr/bin/python3 'tools/build it.py' --out \"dist/app.json\" --level 3 --quiet", "Ran python3 … app.json"],
    ["curl -s http://127.0.0.1:8000/api/state | jq '.sessions | length' | tr -d ' '", "Ran curl …"],
    ["NAME='Jo Smith' ./deploy --with \"my notes.txt\" --and more words here", "Ran deploy … my notes.txt"],
    ["npx eslint --no-eslintrc --config config/.eslintrc.json --fix src", "Ran npx … .eslintrc.json"],
    ["git add --force --verbose -- .gitignore && git status --short", "Ran git … .gitignore"],
    ["wc -l docs/résumé.txt archive/backup.7z 2>&1 | tail -n 3 > /dev/null", "Ran wc … backup.7z"],
    ["curl -fsSL --retry 3 --max-time 20 https://example.com -o -", "Ran curl …"],
    ["AAAAAAAAAA=11111111111 BBBBBBBBBB=2222222222222 ./deploy.sh --now", "Ran deploy.sh …"],
    ["  ls \n  -la ", "Ran ls -la"],
    ["command batch (4 commands)", "Ran 4 commands"],
    ["", "Ran a command"],
  ])("without a note %j is %j", (command, title) => {
    expect(ran(command, " ")).toBe(title);
  });

  it("says Running while the command runs", () => {
    expect(titleText(commandTitle("npm test", undefined, true))).toBe("Running npm test");
  });
});

describe("toolTitle", () => {
  it("names a known tool and no other one", () => {
    expect(toolTitle("query_wiki")).toEqual({ past: "Asked", now: "Asking", object: "the wiki" });
    expect(toolTitle("constructor")).toBeNull();
  });
});
