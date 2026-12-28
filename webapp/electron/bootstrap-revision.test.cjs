"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const vm = require("node:vm");
const { execFileSync } = require("node:child_process");
const git = (dir, ...args) => execFileSync("git", ["-C", dir, ...args], { encoding: "utf8" }).trim();
function fixture(t, packaged = false) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "bootstrap-revision-"));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const origin = path.join(root, "origin"); fs.mkdirSync(origin);
  git(origin, "init", "-b", "main"); git(origin, "config", "user.email", "test@example.invalid"); git(origin, "config", "user.name", "Test");
  fs.mkdirSync(path.join(origin, "webapp"));
  fs.writeFileSync(path.join(origin, ".gitignore"), ".venv/\nwebapp/node_modules/\nwebapp/dist/\n");
  fs.writeFileSync(path.join(origin, "webapp/package-lock.json"), '{"version":1}');
  fs.writeFileSync(path.join(origin, "webapp/package.json"), '{}');
  fs.writeFileSync(path.join(origin, "pyproject.toml"), "[project]\nname='test'\n");
  git(origin, "add", "."); git(origin, "commit", "-qm", "first");
  const revision = git(origin, "rev-parse", "HEAD");
  fs.writeFileSync(path.join(origin, "webapp/package-lock.json"), '{"version":2}');
  git(origin, "commit", "-qam", "second");
  const dest = path.join(root, "checkout");
  const packagedDir = path.join(root, "packaged"); fs.mkdirSync(packagedDir);
  const calls = []; let failBuild = false;
  const context = { require, module: { exports: {} }, __dirname: packagedDir, process: { ...process, env: { ...process.env, MARIONETTE_REPO_URL: origin, MARIONETTE_REVISION: revision } }, setImmediate, setTimeout, console,
    provision: async (dir) => { const py = process.platform === "win32" ? ".venv/Scripts/python.exe" : ".venv/bin/python"; fs.mkdirSync(path.dirname(path.join(dir, py)), { recursive: true }); fs.writeFileSync(path.join(dir, py), "python"); },
    npm: async (args, opts) => { calls.push(args.join(" ")); if (args[0] === "ci") fs.mkdirSync(path.join(opts.cwd, "node_modules"), { recursive: true }); else { if (failBuild) throw Error("interrupted build"); fs.mkdirSync(path.join(opts.cwd, "dist"), { recursive: true }); fs.writeFileSync(path.join(opts.cwd, "dist/index.html"), "built"); } },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "bootstrap.cjs"), "utf8") + '\nhydratePath = () => {}; ensurePortableGit = ensureUv = ensurePortableNode = async () => {}; provisionPython = provision; runNpmAsync = npm;', context);
  if (packaged) vm.runInNewContext(`bootstrapTarget = () => (${JSON.stringify({ mode: "packaged", repo: origin, revision })});`, context);
  return { origin, dest, revision, calls, packagedDir, api: context.module.exports,
    retarget: sha => vm.runInNewContext(`bootstrapTarget = () => (${JSON.stringify({ mode: "packaged", repo: origin, revision: sha })});`, context), fail: () => { failBuild = true; }, recover: () => { failBuild = false; } };
}
test("bootstrap pins the requested commit even when main has advanced", async t => {
  const f = fixture(t); await f.api.runBootstrap(f.dest);
  assert.equal(git(f.dest, "rev-parse", "HEAD"), f.revision);
  assert.equal(f.api.isInstallComplete(f.dest), true);
});
test("dirty checkout is refused without changing its files or HEAD", async t => {
  const f = fixture(t); await f.api.runBootstrap(f.dest);
  fs.writeFileSync(path.join(f.dest, "webapp/package-lock.json"), "user edit");
  const before = git(f.dest, "rev-parse", "HEAD");
  assert.equal(f.api.isInstallComplete(f.dest), false);
  await assert.rejects(f.api.runBootstrap(f.dest), /[Dd]irty|[Ll]ocal changes/);
  assert.equal(fs.readFileSync(path.join(f.dest, "webapp/package-lock.json"), "utf8"), "user edit");
  assert.equal(git(f.dest, "rev-parse", "HEAD"), before);
});

test("failed rebuild cannot reuse old dist or a previous success receipt", async t => {
  const f = fixture(t); await f.api.runBootstrap(f.dest);
  const receipt = path.join(f.dest, ".git", "marionette-bootstrap.json");
  const stale = JSON.parse(fs.readFileSync(receipt)); stale.inputs = "obsolete lock";
  fs.writeFileSync(receipt, JSON.stringify(stale));
  assert.equal(f.api.isInstallComplete(f.dest), false);
  f.fail(); await assert.rejects(f.api.runBootstrap(f.dest), /interrupted build/);
  assert.equal(fs.existsSync(path.join(f.dest, "webapp/dist/index.html")), true);
  assert.equal(f.api.isInstallComplete(f.dest), false);
  f.recover(); await f.api.runBootstrap(f.dest);
  assert.equal(f.calls.filter(x => x === "ci").length, 3);
  assert.equal(f.api.isInstallComplete(f.dest), true);
});

for (const dirty of ['untracked', 'tracked', 'origin']) {
}

test('packaged release leftover tracked edits are preserved then the pin checkout proceeds', async t => {
  const f = fixture(t, true);
  const selected = f.api.selectPackagedCheckout({ home: path.dirname(f.dest), env: {} });
  await f.api.runBootstrap(selected);
  fs.writeFileSync(path.join(selected, 'webapp/package-lock.json'), 'leftover product dirt\n');
  const next = git(f.origin, 'rev-parse', 'HEAD');
  f.retarget(next);
  await f.api.runBootstrap(selected);
  assert.equal(git(selected, 'rev-parse', 'HEAD'), next);
  assert.equal(fs.readFileSync(path.join(selected, 'webapp/package-lock.json'), 'utf8'), '{"version":2}');
  const stashRoot = path.join(path.dirname(selected), 'hotfix-stash');
  let preserved = '';
  let status = '';
  for (const stamp of fs.readdirSync(stashRoot)) {
    const candidate = path.join(stashRoot, stamp, 'webapp/package-lock.json');
    if (fs.existsSync(candidate)) preserved = fs.readFileSync(candidate, 'utf8');
    const statusPath = path.join(stashRoot, stamp, 'STATUS.txt');
    if (fs.existsSync(statusPath)) status += fs.readFileSync(statusPath, 'utf8');
  }
  assert.equal(preserved, 'leftover product dirt\n');
  assert.match(status, /package-lock\.json/);
});

test("a .venv without its interpreter is made again", async t => {
  const dest = fs.mkdtempSync(path.join(os.tmpdir(), "bootstrap-venv-"));
  t.after(() => fs.rmSync(dest, { recursive: true, force: true }));
  fs.mkdirSync(path.join(dest, ".venv", "lib"), { recursive: true });
  fs.writeFileSync(path.join(dest, ".venv", "lib", "partial"), "x");
  const calls = [];
  const context = { require, module: { exports: {} }, __dirname, process, setImmediate, setTimeout, console,
    run: async (cmd, args) => { calls.push([cmd, ...args].join(" ")); } };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "bootstrap.cjs"), "utf8") +
    "\nrunAsync = run; module.exports.provisionPython = provisionPython;", context);
  await context.module.exports.provisionPython(dest, () => {});
  assert.ok(calls.includes("uv venv .venv"), calls.join("; "));
  assert.equal(fs.existsSync(path.join(dest, ".venv", "lib", "partial")), false);
  // A .venv with its interpreter is kept.
  const py = process.platform === "win32" ? ".venv/Scripts/python.exe" : ".venv/bin/python";
  fs.mkdirSync(path.dirname(path.join(dest, py)), { recursive: true }); fs.writeFileSync(path.join(dest, py), "python");
  calls.length = 0;
  await context.module.exports.provisionPython(dest, () => {});
  assert.equal(calls.includes("uv venv .venv"), false, calls.join("; "));
  assert.equal(fs.existsSync(path.join(dest, py)), true);
});
