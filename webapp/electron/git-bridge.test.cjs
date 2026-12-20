const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { describe, it } = require("node:test");
const { registerGitBridge } = require("./git-bridge.cjs");

function bridge(root) {
  const handlers = {};
  registerGitBridge({ handle: (name, fn) => { handlers[name] = fn; } }, {
    getAllowedRoots: () => [root],
  });
  return handlers;
}

describe("git-bridge", () => {
  it("a commit does not run a hook that repo config defines", async () => {
    const repo = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "pmh-git-bridge-")));
    const marker = path.join(repo, "HOOK_RAN");
    const git = (...args) => execFileSync("git", ["-C", repo, ...args]);
    git("init", "-q");
    git("config", "user.email", "t@example.com");
    git("config", "user.name", "t");
    git("config", "hook.planted.command", `node -e "require('fs').writeFileSync('${marker.replace(/\\/g, "/")}', '')"`);
    git("config", "hook.planted.event", "pre-commit");
    fs.writeFileSync(path.join(repo, "a.txt"), "a\n");
    git("add", "a.txt");

    const result = await bridge(repo)["git:commit"](null, repo, "first");
    assert.equal(result.ok, true, result.error);
    assert.equal(fs.existsSync(marker), false);
  });
});
