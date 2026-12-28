const { describe, it } = require("node:test");
const assert = require("node:assert/strict");
const { isAllowedBrowserUrl, isAllowedExternalUrl, hardenWebPreferences } = require("./browser-url.cjs");

describe("isAllowedBrowserUrl", () => {

  it("rejects file and custom schemes", () => {
    assert.equal(isAllowedBrowserUrl("file:///etc/passwd"), false);
    assert.equal(isAllowedBrowserUrl("marionette://wiki-connect"), false);
    assert.equal(isAllowedBrowserUrl("javascript:alert(1)"), false);
    assert.equal(isAllowedBrowserUrl(""), false);
  });
});
