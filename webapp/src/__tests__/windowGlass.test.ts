import { afterEach, describe, expect, it } from "vitest";
import { beginTranslucencyPeek, TRANSLUCENCY_STORAGE_KEY, endTranslucencyPeek, resetTranslucencyPeek } from "../lib/windowGlass";

afterEach(() => {
  resetTranslucencyPeek(document.documentElement);
  document.documentElement.removeAttribute("data-marionette-glass");
  document.documentElement.style.removeProperty("--translucency-frame-keep");
  document.documentElement.style.removeProperty("background-color");
  localStorage.removeItem(TRANSLUCENCY_STORAGE_KEY);
});

describe("translucency peek", () => {
  it("holds the peek attribute across overlapping begins", () => {
    beginTranslucencyPeek();
    beginTranslucencyPeek();
    expect(document.documentElement.hasAttribute("data-marionette-glass-peek")).toBe(true);
    endTranslucencyPeek();
    expect(document.documentElement.hasAttribute("data-marionette-glass-peek")).toBe(true);
    endTranslucencyPeek();
    expect(document.documentElement.hasAttribute("data-marionette-glass-peek")).toBe(false);
  });
});
