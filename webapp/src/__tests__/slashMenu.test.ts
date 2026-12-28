import { afterEach, describe, expect, it } from "vitest";
import { SLASH_MENU_LIMIT, mergeSlashCommands, slashMenu } from "../components/conversation/slashCommands";
import { readSlashMenuPrefs, resetSlashMenuPrefsForTests } from "../components/conversation/slashMenuPrefs";
const all = mergeSlashCommands([
  { name: "example", description: "Example custom command", scope: "global" },
  { name: "ship", description: "Ship it", scope: "user" },
]);
const names = (items: { cmd: string }[]) => items.map((c) => c.cmd);

describe("slashMenu", () => {

  it("ranks by use, then by the default order", () => {
    const uses = { "/ship": 3, "/images-strip": 1 };
    const menu = slashMenu(all, "", { expert: false, uses });
    expect(names(menu.items).slice(0, 3)).toEqual(["/ship", "/images-strip", "/new"]);
    expect(menu.items).toHaveLength(SLASH_MENU_LIMIT);
    expect(names(slashMenu(all, "c", { expert: false, uses: { "/clear": 2 } }).items)).toEqual(["/clear", "/compact"]);
  });
});

describe("slashMenuPrefs", () => {
  afterEach(() => resetSlashMenuPrefsForTests());

  it("falls back to defaults for a corrupt store and drops bad fields", () => {
    window.localStorage.setItem("marionette.slashMenu.v1", "{not json");
    expect(readSlashMenuPrefs()).toEqual({ expert: false, uses: {} });
    resetSlashMenuPrefsForTests();
    window.localStorage.setItem("marionette.slashMenu.v1", JSON.stringify({ expert: "yes", uses: { "/x": -1, bad: 2, "/ok": 2 } }));
    expect(readSlashMenuPrefs()).toEqual({ expert: false, uses: { "/ok": 2 } });
  });
});
