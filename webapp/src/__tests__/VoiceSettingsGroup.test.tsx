import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import VoiceSettingsGroup from "../components/VoiceSettingsGroup";
import { readVoiceSettings, resetVoiceSettingsCache, VOICE_SETTINGS_KEY, writeVoiceSettings } from "../lib/voiceSettings";

const transport = vi.hoisted(() => ({ getJSON: vi.fn() }));
vi.mock("../lib/transport", () => ({ getJSON: transport.getJSON, postJSON: vi.fn() }));

type VoiceIpcStub = {
  status: ReturnType<typeof vi.fn>;
  openMicrophoneSettings: ReturnType<typeof vi.fn>;
};

function installIpc(status: { available: boolean; reason: string | null; microphone: string }): VoiceIpcStub {
  const voice = { status: vi.fn().mockResolvedValue(status), openMicrophoneSettings: vi.fn().mockResolvedValue(true) };
  (window as unknown as { harnessIPC: unknown }).harnessIPC = { voice };
  return voice;
}

beforeEach(() => {
  localStorage.removeItem(VOICE_SETTINGS_KEY);
  resetVoiceSettingsCache();
  writeVoiceSettings({ engine: "macos" });
  transport.getJSON.mockReset();
});
afterEach(() => {
  delete (window as unknown as { harnessIPC?: unknown }).harnessIPC;
});

describe("VoiceSettingsGroup", () => {

  it("stores each choice in Voice settings", async () => {
    installIpc({ available: true, reason: null, microphone: "granted" });
    transport.getJSON.mockResolvedValue({ whisper: { available: true, reason: null, model: "ggml-small.en.bin" } });
    render(<VoiceSettingsGroup />);
    fireEvent.change(screen.getByRole("combobox", { name: "Dictation language" }), { target: { value: "en-GB" } });
    fireEvent.click(screen.getByRole("switch", { name: "Send when I say send" }));
    fireEvent.change(screen.getByRole("combobox", { name: "Dictation engine" }), { target: { value: "whisper" } });
    expect(readVoiceSettings()).toEqual({ engine: "whisper", language: "en-GB", sendOnPhrase: true });
    expect(JSON.parse(localStorage.getItem(VOICE_SETTINGS_KEY) || "{}").engine).toBe("whisper");
    await waitFor(() => expect(screen.getByTestId("voice-row-engine")).toHaveTextContent("ggml-small.en.bin"));
    expect(transport.getJSON).toHaveBeenCalledWith("/api/voice/status");
  });
});
