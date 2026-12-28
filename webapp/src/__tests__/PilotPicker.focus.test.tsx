import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import PilotPicker from "../components/PilotPicker";
import type { Config } from "../lib/api";

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return {
    ...actual,
    api: { ...actual.api, swapPilot: vi.fn().mockResolvedValue({}), modelCatalog: vi.fn().mockResolvedValue({ all: [] }) },
  };
});

const config = {
  driver: "openrouter:openai/gpt-6.1-sol",
  reach: "cloud",
  budget: 1,
  models: ["openrouter:openai/gpt-6.1-sol", "openrouter:deepseek/deepseek-v4.1-flash"],
  model_labels: {
    "openrouter:openai/gpt-6.1-sol": "OpenAI: GPT-6.1 Sol",
    "openrouter:deepseek/deepseek-v4.1-flash": "DeepSeek: DeepSeek V4.1 Flash",
  },
  reasoning_effort: "low",
} as unknown as Config;

async function openPicker() {
  const trigger = screen.getByRole("button", { name: /GPT-6.1 Sol/ });
  trigger.focus();
  fireEvent.click(trigger);
  const filter = await screen.findByRole("combobox", { name: "Search models or providers" });
  await waitFor(() => expect(filter).toHaveFocus());
  return { trigger, filter };
}

describe("pilot model picker focus", () => {

  it("keeps focus on the trigger while App binds the picked model", async () => {
    // App disables model selection while it binds the pick to the session. A
    // native disabled button cannot take focus, so focus fell to BODY.
    function Binding() {
      const [binding, setBinding] = useState(false);
      return <PilotPicker config={config} sessionId="" setupNotice={binding ? "Binding" : undefined}
        modelSelectionDisabled={binding} onPendingModelChange={() => setBinding(true)} />;
    }
    render(<Binding />);
    const { filter } = await openPicker();
    fireEvent.keyDown(filter, { key: "ArrowDown" });
    fireEvent.keyDown(filter, { key: "Enter" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Pilot model picker" })).toBeNull());
    const trigger = screen.getByRole("button", { name: /DeepSeek V4.1 Flash/ });
    await waitFor(() => expect(trigger).toHaveFocus());
    expect(trigger).toHaveAttribute("aria-disabled", "true");
    fireEvent.click(trigger);
    expect(screen.queryByRole("dialog", { name: "Pilot model picker" })).toBeNull();
  });
});
