import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import RegistryWizard from "../components/RegistryWizard";
import { api } from "../lib/api";

vi.mock("../lib/api", () => ({
  api: {
    providers: vi.fn(),
    setProviderKey: vi.fn(),
  },
}));

vi.mock("../components/ModelsSettingsPage", () => ({
  default: () => <div data-testid="models-page" />,
}));

const providers = [
  {
    name: "openrouter",
    display_name: "OpenRouter",
    env_var: "OPENROUTER_API_KEY",
    base_url: "https://openrouter.ai/api/v1",
    has_key: false,
    api_mode: "chat_completions",
    worker_capability: "full_stack" as const,
  },
  {
    name: "anthropic",
    display_name: "Anthropic",
    env_var: "ANTHROPIC_API_KEY",
    base_url: "https://api.anthropic.com",
    has_key: false,
    api_mode: "anthropic_messages",
    worker_capability: "full_stack" as const,
  },
  {
    name: "cursor-cli",
    display_name: "Cursor CLI (plan)",
    env_var: "CURSOR_CLI_LOGIN",
    base_url: "",
    has_key: false,
    api_mode: "cursor_cli",
    worker_capability: "pilot_only" as const,
  },
];

describe("RegistryWizard first-run connect", () => {
  beforeEach(() => {
    Object.defineProperty(HTMLElement.prototype, "offsetParent", {
      configurable: true,
      get() {
        return this.parentElement;
      },
    });
    vi.clearAllMocks();
    vi.mocked(api.providers).mockResolvedValue(providers);
    vi.mocked(api.setProviderKey).mockResolvedValue({
      ok: true,
      provider: "openrouter",
      has_key: true,
      masked: "sk-or-…",
    });
  });

  it("saves the selected provider key and closes", async () => {
    const onClose = vi.fn();
    render(<RegistryWizard onClose={onClose} />);
    await screen.findByText(/set up with Marionette/i);
    fireEvent.change(await screen.findByPlaceholderText("OPENROUTER_API_KEY"), {
      target: { value: "sk-or-test" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Connect/i }));
    await waitFor(() => {
      expect(api.setProviderKey).toHaveBeenCalledWith("openrouter", "sk-or-test");
      expect(onClose).toHaveBeenCalledTimes(1);
    });
  });
});
