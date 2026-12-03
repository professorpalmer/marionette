import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { matchSettingsPages } from "../components/settingsNav";

/** Each settings page file and the sidebar page that shows it. */
const PAGE_FILES: Record<string, string[]> = {
  "local-models": ["LocalModelsSettingsPage.tsx"],
  general: ["GeneralSettingsPage.tsx"],
  safety: ["SafetySettingsPage.tsx"],
  notifications: ["NotificationsSettingsPage.tsx"],
  advanced: ["AdvancedSettingsPage.tsx"],
  about: ["AboutSettingsPage.tsx"],
};

function rowLabels(file: string): string[] {
  const source = readFileSync(resolve(__dirname, "../components", file), "utf8");
  const found = [...source.matchAll(/(?<![-\w])label(?:=|: )"([^"{}]+)"/g)].map((m) => m[1]!);
  // A row label starts with a capital letter. Lower-case matches are type unions.
  return [...new Set(found)].filter((label) => /^[A-Z]/.test(label));
}

function searchText(label: string): string {
  return label.replace(/[^A-Za-z0-9\- ]+/g, " ").trim();
}

describe("settings search finds each row by its label", () => {
  for (const [page, files] of Object.entries(PAGE_FILES)) {
    for (const file of files) {
      for (const label of rowLabels(file)) {
        it(`${page}: "${label}"`, () => {
          const pages = matchSettingsPages(searchText(label)).map((item) => item.id);
          expect(pages).toContain(page);
        });
      }
    }
  }

  it("reads labels from every listed page", () => {
    for (const files of Object.values(PAGE_FILES)) {
      for (const file of files) expect(rowLabels(file).length).toBeGreaterThan(0);
    }
  });
});
