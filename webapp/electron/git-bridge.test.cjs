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

  it("a new repository with no commit can unstage, and a file name is no pattern", async () => {
    const repo = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "pmh-git-bridge-")));
    const git = (...args) => execFileSync("git", ["-C", repo, ...args], { encoding: "utf8" });
    git("init", "-q", "-b", "first");
    for (const name of ["a[b].txt", "ab.txt"]) fs.writeFileSync(path.join(repo, name), "one\n");
    git("add", ".");
    const { branch, files } = await bridge(repo)["git:status"](null, repo);
    assert.equal(branch, "first");
    assert.deepEqual(files.map((f) => [f.status, f.path]), [["A ", "a[b].txt"], ["A ", "ab.txt"]]);
    const staged = await bridge(repo)["git:diffStaged"](null, repo, "a[b].txt");
    assert.equal(staged.out.split("diff --git").length, 2, staged.out);

    assert.equal((await bridge(repo)["git:unstageFile"](null, repo, "a[b].txt")).ok, true);
    assert.equal(git("diff", "--cached", "--name-only"), "ab.txt\n");
    git("rm", "-q", "--cached", "ab.txt");
    assert.equal((await bridge(repo)["git:stageFile"](null, repo, "a[b].txt")).ok, true);
    assert.equal(git("diff", "--cached", "--name-only"), "a[b].txt\n");

    const result = await bridge(repo)["git:unstageAll"](null, repo);
    assert.equal(result.ok, true, result.error);
    assert.equal(git("diff", "--cached", "--name-only"), "");
  });

  it("lists real branches only", async () => {
    const repo = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "pmh-git-bridge-")));
    const git = (...args) => execFileSync("git", ["-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.com", ...args]);
    git("init", "-q", "-b", "main");
    git("commit", "-q", "--allow-empty", "-m", "one");
    for (const ref of [["branch", "v1"], ["tag", "v1"], ["branch", "pmedit-1a2b3c4d"]]) git(...ref);
    const list = async () => (await bridge(repo)["git:branches"](null, repo)).branches;
    assert.deepEqual(await list(), [{ name: "main", active: true }, { name: "v1", active: false }]);
    git("checkout", "-q", "--detach");
    assert.deepEqual((await list()).map((b) => b.name), ["main", "v1"]);
  });
});
