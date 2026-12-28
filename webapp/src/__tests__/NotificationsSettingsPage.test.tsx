import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import NotificationsSettingsPage from "../components/NotificationsSettingsPage";
import {
  NOTIFY_PREF_KEY,
  SOUND_PREF_KEY,
  notifyPrefEnabled,
  soundPrefEnabled,
} from "../components/conversation/completionNotify";

function stubNotification(permission: NotificationPermission, next: NotificationPermission = permission) {
  const requestPermission = vi.fn().mockResolvedValue(next);
  vi.stubGlobal("Notification", { permission, requestPermission });
  return requestPermission;
}

describe("NotificationsSettingsPage", () => {
  beforeEach(() => {
    localStorage.removeItem(NOTIFY_PREF_KEY);
    localStorage.removeItem(SOUND_PREF_KEY);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("writes the keys that the turn-end code reads", () => {
    stubNotification("granted");
    render(<NotificationsSettingsPage />);
    fireEvent.click(screen.getByRole("switch", { name: "Desktop notification" }));
    expect(localStorage.getItem(NOTIFY_PREF_KEY)).toBe("false");
    expect(notifyPrefEnabled()).toBe(false);
    fireEvent.click(screen.getByRole("switch", { name: "Sound" }));
    expect(localStorage.getItem(SOUND_PREF_KEY)).toBe("true");
    expect(soundPrefEnabled()).toBe(true);
    expect(screen.getByRole("switch", { name: "Sound" })).toHaveAttribute("aria-checked", "true");
  });
});
