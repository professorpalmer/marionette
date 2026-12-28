import { describe, expect, it, vi } from "vitest";
import { clearSettingsSnapshot, writeSettingsSnapshot } from "../components/settingsSnapshot";
import type { Settings } from "../lib/api";

vi.mock("../lib/api", () => ({
  api: {
    settings: vi.fn(),
    updateSettings: vi.fn(),
    getUsage: vi.fn().mockResolvedValue(null),
    getWikiConfig: vi.fn().mockResolvedValue({ api_base: "", has_token: false }),
    getHooks: vi.fn().mockResolvedValue({ hooks: [], events: [] }),
    archiveStatus: vi.fn().mockResolvedValue({ chats: 0, vault_present: false, backup_dir: "", archive_db: "" }),
    providers: vi.fn().mockResolvedValue([]),
    authPools: vi.fn().mockResolvedValue({ pools: [] }),
    bedrockStatus: vi.fn().mockResolvedValue(null),
    cursorCliStatus: vi.fn().mockResolvedValue(null),
    gitStatus: vi.fn().mockResolvedValue(null),
    platformAdapters: vi.fn().mockResolvedValue([]),
  },
}));

vi.mock("../components/SkillsPane", () => ({ default: () => <div /> }));
vi.mock("../components/MemoryPane", () => ({ default: () => <div /> }));
vi.mock("../components/SchedulesPane", () => ({ default: () => <div /> }));

const SETTINGS_SNAPSHOT_KEY = "pmharness.settings.snapshot";

const sampleSettings: Settings = {
  driver: "cursor",
  reach: "repo",
  budget: 100,
  models: ["anthropic/claude-sonnet"],
  auto_distill: false,
  state_dir: "/tmp/state",
  repo: "/tmp/repo",
  has_api_key: true,
  api_key_masked: "sk-…abcd",
};

describe("toSafeSettingsSnapshot", () => {

  it("writeSettingsSnapshot persists only safe fields to localStorage", () => {
    clearSettingsSnapshot();
    const raw = {
      ...sampleSettings,
      api_key: "raw-key-value",
    } as Settings & { api_key: string };

    writeSettingsSnapshot(raw);

    const stored = localStorage.getItem(SETTINGS_SNAPSHOT_KEY);
    expect(stored).toBeTruthy();
    expect(stored!).not.toContain("raw-key-value");
    expect(stored!).toContain("cursor");
  });
});
