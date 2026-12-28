/**
 * Unit tests for marionette://wiki-connect parsing + trust checks.
 */
const { describe, it } = require("node:test");
const assert = require("node:assert/strict");
const {
  parseWikiConnectDeepLink,
  isLoopbackWikiConnectUrl,
  isTrustedWikiConnectApiBase,
} = require("./wiki-connect.cjs");

describe("parseWikiConnectDeepLink", () => {

  it("accepts api_base + token", () => {
    const parsed = parseWikiConnectDeepLink(
      "marionette://wiki-connect?api_base=https%3A%2F%2Fapi.portablellm.wiki%2Ft%2Facme&token=abc",
    );
    assert.equal(parsed.api_base, "https://api.portablellm.wiki/t/acme");
    assert.equal(parsed.owner_token, "abc");
  });
});

describe("isTrustedWikiConnectApiBase", () => {

  it("rejects arbitrary remote hosts (deep-link exfil surface)", () => {
    assert.equal(isTrustedWikiConnectApiBase("https://evil.example/wiki"), false);
    assert.equal(isTrustedWikiConnectApiBase("https://api.portablellm.wiki.evil.com/t/x"), false);
    assert.equal(isTrustedWikiConnectApiBase("ftp://portablellm.wiki/x"), false);
    assert.equal(isTrustedWikiConnectApiBase(""), false);
  });
});
