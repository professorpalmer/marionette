import { describe, expect, it } from "vitest";
import { repoPathsEqual } from "../lib/pathNormalize";

describe("pathNormalize", () => {
  it("matches Windows slash and drive-letter case drift", () => {
    expect(repoPathsEqual("C:\\Foo\\Bar", "c:/foo/bar")).toBe(true);
    expect(repoPathsEqual("C:/Foo/Bar/", "c:\\foo\\bar")).toBe(true);
  });
});
