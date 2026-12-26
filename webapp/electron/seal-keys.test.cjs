const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const seal = require("./seal-keys.cjs");

function tmpDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "seal-"));
}

function fakeSafe({ available = true, backend = "keychain" } = {}) {
  return {
    isEncryptionAvailable: () => available,
    getSelectedStorageBackend: () => backend,
    encryptString: (s) => Buffer.from(`os:${s}`),
    decryptString: (b) => Buffer.from(b).toString("utf8").slice(3),
  };
}

test("key id matches harness/seal.py key_id", () => {
  // Python: seal.key_id(bytes(range(32))).hex()
  assert.equal(seal.keyId(Buffer.from([...Array(32).keys()])), "6460fb87eee866bd");
});

test("enable creates the key once and writes config last", () => {
  const stateDir = tmpDir();
  const safeStorage = fakeSafe();
  const first = seal.enable({ stateDir, safeStorage, platform: "darwin" });
  assert.equal(first.masterKey.length, 32);
  assert.match(first.recoveryCode, /^([A-HJ-NP-Z2-9]{4}-){5}[A-HJ-NP-Z2-9]{4}$/);
  const config = seal.readConfig(stateDir);
  assert.equal(config.enabled, true);
  assert.equal(config.key_id, seal.keyId(first.masterKey));
  const paths = seal.sealPaths(stateDir);
  const onDisk = Buffer.concat([fs.readFileSync(paths.recovery), fs.readFileSync(paths.config)]);
  assert.equal(onDisk.includes(first.masterKey), false);
  assert.equal(onDisk.includes(first.masterKey.toString("base64")), false);

  seal.disable({ stateDir });
  assert.equal(seal.readConfig(stateDir).enabled, false);
  const again = seal.enable({ stateDir, safeStorage, platform: "darwin" });
  assert.equal(again.recoveryCode, null);
  assert.deepEqual(again.masterKey, first.masterKey);
});

test("no OS key store refuses enable and gives no spawn key", () => {
  const stateDir = tmpDir();
  for (const safeStorage of [fakeSafe({ available: false }), fakeSafe({ backend: "basic_text" })]) {
    assert.throws(() => seal.enable({ stateDir, safeStorage, platform: "linux" }),
      { code: "SEAL_NO_OS_PROTECTION" });
  }
  assert.equal(seal.spawnLine({ stateDir, safeStorage: fakeSafe(), platform: "darwin" }), null);
});

test("spawn line carries the key, or an empty object when the key store lost it", () => {
  const stateDir = tmpDir();
  const safeStorage = fakeSafe();
  const { masterKey } = seal.enable({ stateDir, safeStorage, platform: "darwin" });
  const line = seal.spawnLine({ stateDir, safeStorage, platform: "darwin" });
  assert.ok(line.endsWith("\n"));
  assert.equal(JSON.parse(line).master_key, masterKey.toString("base64"));
  fs.rmSync(seal.sealPaths(stateDir).os);
  assert.equal(seal.spawnLine({ stateDir, safeStorage, platform: "darwin" }), "{}\n");
  assert.throws(() => seal.enable({ stateDir, safeStorage, platform: "darwin" }),
    { code: "SEAL_KEY_UNAVAILABLE" });
});

test("recovery code restores the key into the key store", () => {
  const stateDir = tmpDir();
  const safeStorage = fakeSafe();
  const { masterKey, recoveryCode } = seal.enable({ stateDir, safeStorage, platform: "darwin" });
  fs.rmSync(seal.sealPaths(stateDir).os);
  assert.throws(() => seal.recover({ stateDir, safeStorage, platform: "darwin", code: "AAAA-AAAA" }),
    { code: "SEAL_RECOVERY_REJECTED" });
  const loose = ` ${recoveryCode.toLowerCase().replace(/-/g, " ")} `;
  assert.deepEqual(seal.recover({ stateDir, safeStorage, platform: "darwin", code: loose }), masterKey);
  assert.deepEqual(seal.loadMasterKey({ stateDir, safeStorage, platform: "darwin" }), masterKey);
});

test("a key that does not match config.json is never used", () => {
  const stateDir = tmpDir();
  const safeStorage = fakeSafe();
  seal.enable({ stateDir, safeStorage, platform: "darwin" });
  const other = Buffer.alloc(32, 7);
  fs.writeFileSync(seal.sealPaths(stateDir).os, safeStorage.encryptString(other.toString("base64")));
  assert.equal(seal.loadMasterKey({ stateDir, safeStorage, platform: "darwin" }), null);
  assert.equal(seal.status({ stateDir, safeStorage, platform: "darwin" }).keyAvailable, false);
});

test("the first start makes a key with the chat switch on, and a later one keeps it", () => {
  const stateDir = tmpDir();
  const safeStorage = fakeSafe();
  assert.equal(seal.ensureKey({ stateDir, safeStorage, platform: "darwin" }), true);
  const key = seal.loadMasterKey({ stateDir, safeStorage, platform: "darwin" });
  assert.equal(key.length, 32);
  assert.equal(seal.readConfig(stateDir).enabled, true);
  assert.equal(seal.status({ stateDir, safeStorage, platform: "darwin" }).recoverable, false);
  assert.equal(seal.status({ stateDir, safeStorage, platform: "darwin" }).strict, false);
  assert.equal(seal.ensureKey({ stateDir, safeStorage, platform: "darwin" }), false);
  assert.deepEqual(seal.loadMasterKey({ stateDir, safeStorage, platform: "darwin" }), key);
  assert.equal(JSON.parse(seal.spawnLine({ stateDir, safeStorage, platform: "darwin" })).master_key, key.toString("base64"));

  const on = seal.enable({ stateDir, safeStorage, platform: "darwin" });
  assert.deepEqual(on.masterKey, key);
  assert.equal(on.recoveryCode.length, 29);
  fs.rmSync(seal.sealPaths(stateDir).os);
  assert.deepEqual(seal.recover({ stateDir, safeStorage, platform: "darwin", code: on.recoveryCode }), key);
});

test("only an installed app in a real home makes the key at the start", () => {
  const stateDir = tmpDir();
  const home = tmpDir();
  const options = { stateDir, safeStorage: fakeSafe(), platform: "darwin", home };
  assert.equal(seal.spawnLine(options), null);
  assert.equal(seal.spawnLine({ ...options, installed: true }), null);
  fs.mkdirSync(path.join(home, "Library", "Keychains"), { recursive: true });
  assert.equal(seal.spawnLine(options), null);
  assert.equal(Buffer.from(JSON.parse(seal.spawnLine({ ...options, installed: true })).master_key, "base64").length, 32);
});

test("a failed enable keeps the key and forgets the code that nobody saw", () => {
  const stateDir = tmpDir();
  const safeStorage = fakeSafe();
  const { masterKey, recoveryCode } = seal.enable({ stateDir, safeStorage, platform: "darwin" });
  seal.undoEnable({ stateDir, recoveryCode });
  assert.equal(seal.readConfig(stateDir).enabled, false);
  assert.deepEqual(seal.loadMasterKey({ stateDir, safeStorage, platform: "darwin" }), masterKey);
  const again = seal.enable({ stateDir, safeStorage, platform: "darwin" });
  assert.equal(again.recoveryCode.length, 29);
  seal.undoEnable({ stateDir, recoveryCode: null });
  assert.equal(fs.existsSync(seal.sealPaths(stateDir).recovery), true);
});

test("no key is made without an OS key store", () => {
  const stateDir = tmpDir();
  assert.equal(seal.ensureKey({ stateDir, safeStorage: fakeSafe({ available: false }), platform: "darwin" }), false);
  assert.equal(seal.ensureKey({ stateDir, safeStorage: fakeSafe({ backend: "basic_text" }), platform: "linux" }), false);
  assert.deepEqual(fs.readdirSync(stateDir), []);
});

test("a lost key gives a new one only when no recovery copy exists", () => {
  const stateDir = tmpDir();
  const safeStorage = fakeSafe();
  const options = { stateDir, safeStorage, platform: "darwin" };
  seal.ensureKey(options);
  const oldId = seal.readConfig(stateDir).key_id;
  const denied = { ...safeStorage, isEncryptionAvailable: () => false };
  assert.equal(seal.ensureKey({ ...options, safeStorage: denied }), false);
  const other = { ...safeStorage, decryptString: () => { throw new Error("wrong key"); } };
  const broken = { ...other, encryptString: () => { throw new Error("no store"); } };
  assert.equal(seal.ensureKey({ ...options, safeStorage: broken }), false);
  assert.equal(fs.existsSync(seal.sealPaths(stateDir).os), true);
  assert.equal(seal.ensureKey({ ...options, safeStorage: other }), true);
  assert.notEqual(seal.readConfig(stateDir).key_id, oldId);
  assert.equal(fs.existsSync(`${seal.sealPaths(stateDir).os}.${oldId}`), true);

  seal.enable(options);
  fs.rmSync(seal.sealPaths(stateDir).os);
  assert.equal(seal.ensureKey(options), false);
});

test("a switch that the user set stays, and an old profile stays strict", () => {
  const stateDir = tmpDir();
  const options = { stateDir, safeStorage: fakeSafe(), platform: "darwin" };
  const paths = seal.sealPaths(stateDir);
  seal.enable(options);
  const { strict, ...old } = seal.readConfig(stateDir);
  assert.equal(strict, false);
  fs.writeFileSync(paths.config, JSON.stringify(old));
  assert.equal(seal.ensureKey(options), false);
  assert.equal(seal.status(options).strict, true);
  seal.enable(options);
  assert.equal(seal.status(options).strict, true);
  seal.setStrict({ stateDir, strict: true });
  seal.disable(options);
  seal.enable(options);
  assert.equal(seal.status(options).strict, true);
  seal.setStrict({ stateDir, strict: false });
  assert.equal(seal.status(options).strict, false);
  assert.equal(seal.status(options).enabled, true);

  seal.disable(options);
  fs.rmSync(paths.recovery);
  fs.rmSync(paths.os);
  assert.equal(seal.ensureKey(options), true);
  assert.equal(seal.status(options).enabled, false);
});

test("an earlier key comes back when the key store opens it again", () => {
  const stateDir = tmpDir();
  const store = (name) => ({
    ...fakeSafe(),
    encryptString: (s) => Buffer.from(`${name}:${s}`),
    decryptString: (b) => {
      if (!b.toString().startsWith(`${name}:`)) throw new Error("other store");
      return b.toString().slice(name.length + 1);
    },
  });
  const start = (safeStorage) => {
    const options = { stateDir, safeStorage, platform: "linux" };
    seal.ensureKey(options);
    return seal.loadMasterKey(options);
  };
  const first = start(store("gnome"));
  const second = start(store("kde"));
  assert.notDeepEqual(second, first);
  assert.deepEqual(start(store("gnome")), first);
  assert.deepEqual(start(store("kde")), second);
});

test("two apps that start together make one key", () => {
  const stateDir = tmpDir();
  const lock = path.join(seal.sealPaths(stateDir).dir, ".creating");
  fs.mkdirSync(lock, { recursive: true });
  const options = { stateDir, safeStorage: fakeSafe(), platform: "darwin" };
  assert.equal(seal.ensureKey(options), false);
  assert.equal(seal.readConfig(stateDir), null);
  const old = new Date(Date.now() - 120_000);
  fs.utimesSync(lock, old, old);
  assert.equal(seal.ensureKey(options), true);
  assert.equal(fs.existsSync(lock), false);
});

test("a recovery copy of another key does not count", () => {
  const stateDir = tmpDir();
  const options = { stateDir, safeStorage: fakeSafe(), platform: "darwin" };
  seal.enable(options);
  fs.rmSync(seal.sealPaths(stateDir).config);
  assert.equal(seal.ensureKey(options), true);
  assert.equal(seal.status(options).recoverable, false);
  assert.equal(seal.enable(options).recoveryCode.length, 29);
  assert.equal(seal.status(options).recoverable, true);
});
