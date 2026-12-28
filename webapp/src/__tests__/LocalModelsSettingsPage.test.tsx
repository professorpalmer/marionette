import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import LocalModelsSettingsPage from "../components/LocalModelsSettingsPage";
import { api, type LocalModelsSnapshot } from "../lib/api";

vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return {
    ...actual,
    api: {
      getLocalModels: vi.fn(),
      localModelCommand: vi.fn(),
      getLocalModelEvents: vi.fn(),
      watchLocalModelEvents: vi.fn(() => () => {}),
    },
  };
});

const getLocalModels = vi.mocked(api.getLocalModels);
const localModelCommand = vi.mocked(api.localModelCommand);
const getLocalModelEvents = vi.mocked(api.getLocalModelEvents);
const watchLocalModelEvents = vi.mocked(api.watchLocalModelEvents);

function snapshot(overrides: Partial<LocalModelsSnapshot> = {}): LocalModelsSnapshot {
  return {
    hardware: {
      os: "Darwin",
      arch: "arm64",
      platform_key: "macos-arm64",
      ram_bytes: 16 * 1024 ** 3,
      disk_free_bytes: 40 * 1024 ** 3,
      accelerator: "metal",
      supported: true,
    },
    catalog: {
      runtime_release: "b10442",
      models: [{
        id: "qwen3-4b",
        name: "Qwen3 4B",
        size: 2497280256,
        context_length: 40960,
        min_ram_gb: 6,
        min_disk_bytes: 3200000000,
        source: "Qwen/Qwen3-4B-GGUF (Apache-2.0)",
        trust: "first-party",
      }],
      model: { id: "qwen3-4b", name: "Qwen3 4B", size: 2497280256, context_length: 40960 },
    },
    externals: [],
    active_spec: "",
    usable_specs: [],
    event_cursor: 0,
    ...overrides,
    managed: {
      runtime: { status: "absent" }, model: { status: "absent" },
      idle_timeout_minutes: 0, idle_timeout_enabled: false, active_requests: 0,
      last_activity_at: null, idle_deadline_at: null, idle_remaining_seconds: null,
      observed_at: 1000, lifecycle_error: null, stop_reason: null,
      residency: overrides.managed?.process?.healthy ? "running" : "stopped",
      ...overrides.managed,
    },
  };
}

/** Open the context and sampling editor of one saved server. */
async function openCard(endpointId: string) {
  const toggle = await screen.findByTestId(`local-external-toggle-${endpointId}`);
  if (toggle.getAttribute("aria-expanded") !== "true") fireEvent.click(toggle);
}

describe("LocalModelsSettingsPage", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.clearAllMocks();
    watchLocalModelEvents.mockImplementation(() => () => {});
    getLocalModelEvents.mockResolvedValue({
      ok: true,
      events: [],
      cursor: 0,
      snapshot: snapshot(),
    });
  });

  it("installs the selected catalog model_id", async () => {
    getLocalModels.mockResolvedValue(snapshot());
    localModelCommand.mockResolvedValue(snapshot({
      managed: {
        runtime: { status: "downloading" },
        model: { status: "downloading" },
        downloads: { model: { bytes: 10, total: 100, phase: "download" } },
        spec: "local:managed/qwen3-4b",
      },
    }));
    render(<LocalModelsSettingsPage />);
    await waitFor(() => screen.getByRole("button", { name: /Install/i }));
    fireEvent.click(screen.getByRole("button", { name: /Install/i }));
    await waitFor(() => {
      expect(localModelCommand).toHaveBeenCalledWith({
        type: "install",
        target: "all",
        model_id: "qwen3-4b",
      });
      expect(screen.getByTestId("local-models-progress")).toBeTruthy();
      expect(screen.getByRole("button", { name: /Cancel/i })).toBeTruthy();
    });
    fireEvent.click(screen.getByRole("button", { name: /Cancel/i }));
    await waitFor(() => {
      expect(localModelCommand).toHaveBeenCalledWith({ type: "cancel", target: "all" });
    });
  });

  it("starts, activates, and removes a ready install", async () => {
    getLocalModels.mockResolvedValue(snapshot({
      managed: {
        runtime: { status: "ready" },
        model: { status: "ready", id: "qwen3-4b" },
        process: { pid: 9, port: 8765, healthy: true, context_length: 40960 },
        usable: true,
        spec: "local:managed/qwen3-4b",
      },
    }));
    localModelCommand.mockResolvedValue(snapshot({
      managed: {
        runtime: { status: "ready" },
        model: { status: "ready" },
        process: { pid: 9, port: 8765, healthy: true, context_length: 40960 },
        spec: "local:managed/qwen3-4b",
      },
      active_spec: "local:managed/qwen3-4b",
    }));
    render(<LocalModelsSettingsPage />);
    await waitFor(() => screen.getByRole("button", { name: /Activate/i }));
    fireEvent.click(screen.getByRole("button", { name: /Activate/i }));
    await waitFor(() => {
      expect(localModelCommand).toHaveBeenCalledWith({
        type: "activate",
        spec: "local:managed/qwen3-4b",
      });
    });
    fireEvent.click(screen.getByRole("button", { name: /Stop/i }));
    await waitFor(() => {
      expect(localModelCommand).toHaveBeenCalledWith({ type: "stop" });
    });
    fireEvent.click(screen.getByRole("button", { name: /Restart/i }));
    await waitFor(() => {
      expect(localModelCommand).toHaveBeenCalledWith({ type: "restart" });
    });
    fireEvent.click(screen.getByRole("button", { name: /Remove all/i }));
    expect(localModelCommand).not.toHaveBeenCalledWith({ type: "remove", target: "all" });
    fireEvent.click(screen.getByRole("button", { name: "Delete it" }));
    await waitFor(() => {
      expect(localModelCommand).toHaveBeenCalledWith({ type: "remove", target: "all" });
    });
  });

  it("probes, saves, activates, and deletes an external endpoint", async () => {
    getLocalModels.mockResolvedValue(snapshot());
    localModelCommand
      .mockResolvedValueOnce({
        ok: true,
        url: "http://127.0.0.1:11434/v1",
        vendor: "ollama",
        models: ["llama3"],
        context_length: 4096,
      })
      .mockResolvedValue(snapshot({
        externals: [{
          id: "ollama-127-0-0-1-11434",
          vendor: "ollama",
          base_url: "http://127.0.0.1:11434/v1",
          models: ["llama3"],
          selected_model: "llama3",
          healthy: true,
        }],
      }));
    render(<LocalModelsSettingsPage />);
    await waitFor(() => screen.getByRole("button", { name: /Probe/i }));
    fireEvent.click(screen.getByRole("button", { name: /Probe/i }));
    await waitFor(() => {
      expect(screen.getByTestId("local-models-probe").textContent).toContain("ollama");
    });
    expect(screen.getByTestId("local-models-probe-context").textContent).toMatch(/4,?096/);
    fireEvent.click(screen.getByRole("button", { name: /Save/i }));
    await waitFor(() => {
      expect(screen.getByTestId("local-external-ollama-127-0-0-1-11434")).toBeTruthy();
    });
    await openCard("ollama-127-0-0-1-11434");
    fireEvent.click(screen.getByRole("button", { name: /^Activate$/i }));
    await waitFor(() => {
      expect(localModelCommand).toHaveBeenCalledWith({
        type: "activate",
        spec: "local:ollama-127-0-0-1-11434/llama3",
      });
    });
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete it" }));
    await waitFor(() => {
      expect(localModelCommand).toHaveBeenCalledWith({
        type: "remove",
        target: "all",
        endpoint_id: "ollama-127-0-0-1-11434",
      });
    });
  });

  it("sends set_context from a saved external card", async () => {
    getLocalModels.mockResolvedValue(snapshot({
      externals: [{
        id: "openai-compatible-bonsai",
        name: "bonsai",
        vendor: "openai-compatible",
        base_url: "http://127.0.0.1:8080/v1",
        models: ["bonsai-2-27b"],
        selected_model: "bonsai-2-27b",
        context_length: 98304,
        healthy: true,
      }],
    }));
    localModelCommand.mockResolvedValue(snapshot({
      externals: [{
        id: "openai-compatible-bonsai",
        name: "bonsai",
        vendor: "openai-compatible",
        base_url: "http://127.0.0.1:8080/v1",
        models: ["bonsai-2-27b"],
        selected_model: "bonsai-2-27b",
        context_length: 262144,
        healthy: true,
      }],
    }));
    render(<LocalModelsSettingsPage />);
    await waitFor(() => screen.getByTestId("local-external-openai-compatible-bonsai"));
    await openCard("openai-compatible-bonsai");
    expect(screen.getByTestId("local-external-context-openai-compatible-bonsai").textContent)
      .toMatch(/98,?304/);
    fireEvent.change(screen.getByLabelText(/Context tokens for bonsai/i), {
      target: { value: "262144" },
    });
    const onContextChanged = vi.fn();
    window.addEventListener("harness-context-changed", onContextChanged);
    fireEvent.click(screen.getByRole("button", { name: /^Set$/i }));
    await waitFor(() => {
      expect(localModelCommand).toHaveBeenCalledWith({
        type: "set_context",
        endpoint_id: "openai-compatible-bonsai",
        context_length: 262144,
      });
    });
    await waitFor(() => expect(onContextChanged).toHaveBeenCalled());
    window.removeEventListener("harness-context-changed", onContextChanged);
  });

  it("saves per-model sampling and resets to server defaults", async () => {
    const endpoint = {
      id: "openai-compatible-host",
      name: "adv",
      vendor: "openai-compatible",
      base_url: "https://api.example.com/v1",
      models: ["kimi", "glm"],
      selected_model: "kimi",
      healthy: true,
      sampling: { glm: { temperature: 0.7, reasoning_budget_tokens: -1 } },
    };
    getLocalModels.mockResolvedValue(snapshot({ externals: [endpoint] }));
    localModelCommand.mockResolvedValue(snapshot({ externals: [endpoint] }));
    render(<LocalModelsSettingsPage />);
    await openCard("openai-compatible-host");
    await waitFor(() => screen.getByTestId("local-external-sampling-openai-compatible-host"));

    const temp = screen.getByLabelText("Temperature for adv kimi") as HTMLInputElement;
    expect(temp.value).toBe("");
    fireEvent.change(temp, { target: { value: "0.6" } });
    fireEvent.change(screen.getByLabelText("Top P for adv kimi"), { target: { value: "0.95" } });
    fireEvent.change(screen.getByLabelText("Reasoning budget for adv kimi"), { target: { value: "128" } });
    fireEvent.click(screen.getByRole("button", { name: "Save sampling" }));
    await waitFor(() => expect(localModelCommand).toHaveBeenCalledWith({
      type: "set_sampling",
      endpoint_id: "openai-compatible-host",
      model: "kimi",
      sampling: { temperature: 0.6, top_p: 0.95, reasoning_budget_tokens: 128 },
    }));

    fireEvent.change(screen.getByLabelText("Sampling model for adv"), { target: { value: "glm" } });
    expect((screen.getByLabelText("Temperature for adv glm") as HTMLInputElement).value).toBe("0.7");
    expect((screen.getByLabelText("Reasoning budget for adv glm") as HTMLInputElement).value).toBe("-1");
    expect(screen.getByText(/blank uses the server default/i)).toBeInTheDocument();
    expect(screen.getByText(/-1 follows server semantics and may inherit its default/i)).toBeInTheDocument();
    expect(screen.getByText(/0 requests an immediate end to thinking when supported/i)).toBeInTheDocument();
    expect(screen.getByText(/positive values request a reasoning token budget/i)).toBeInTheDocument();
    expect(screen.getByText(/requires endpoint support/i)).toBeInTheDocument();
    expect(screen.getByText(/does not limit visible answer tokens/i)).toBeInTheDocument();
    expect(screen.getByText(/not a universal provider setting/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Use server defaults" }));
    await waitFor(() => expect(localModelCommand).toHaveBeenLastCalledWith({
      type: "set_sampling",
      endpoint_id: "openai-compatible-host",
      model: "glm",
      sampling: {},
    }));

    localModelCommand.mockClear();
    fireEvent.change(screen.getByLabelText("Temperature for adv glm"), { target: { value: "3" } });
    fireEvent.click(screen.getByRole("button", { name: "Save sampling" }));
    await waitFor(() => screen.getByText(/Temperature must be 0 to 2/));
    expect(localModelCommand).not.toHaveBeenCalled();
  });

  it("surfaces rejection when a public remote is saved without confirmation", async () => {
    getLocalModels.mockResolvedValue(snapshot());
    localModelCommand.mockRejectedValue(new Error("This is a public remote host. Confirm you trust this HTTPS service."));
    render(<LocalModelsSettingsPage />);
    await waitFor(() => screen.getByLabelText(/Model id/i));
    fireEvent.change(screen.getByLabelText(/Endpoint URL/i), {
      target: { value: "https://proxy.runpod.net/v1" },
    });
    fireEvent.change(screen.getByLabelText(/Model id/i), {
      target: { value: "qwen3-4b" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Save/i }));
    await waitFor(() => {
      expect(screen.getByTestId("local-models-error").textContent).toMatch(/trust/i);
    });
    expect(localModelCommand).toHaveBeenCalledWith(expect.objectContaining({
      type: "save_external",
      accept_remote: false,
    }));
  });

  it("shows paused progress and a Resume action", async () => {
    getLocalModels.mockResolvedValue(snapshot({
      managed: {
        runtime: { status: "ready" },
        model: { status: "paused" },
        downloads: { model: { bytes: 40, total: 100, phase: "download" } },
        spec: "local:managed/qwen3-4b",
      },
    }));
    localModelCommand.mockResolvedValue(snapshot());
    render(<LocalModelsSettingsPage />);
    await waitFor(() => screen.getByRole("button", { name: /Resume/i }));
    expect(screen.getByTestId("local-models-progress")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Resume/i }));
    await waitFor(() => {
      expect(localModelCommand).toHaveBeenCalledWith({
        type: "install",
        target: "all",
        model_id: "qwen3-4b",
      });
    });
  });

  it("clears the API key field after a successful save", async () => {
    getLocalModels.mockResolvedValue(snapshot());
    localModelCommand.mockResolvedValue(snapshot({
      externals: [{
        id: "ollama-127-0-0-1-11434",
        vendor: "ollama",
        base_url: "http://127.0.0.1:11434/v1",
        models: ["llama3"],
        selected_model: "llama3",
        healthy: true,
      }],
    }));
    render(<LocalModelsSettingsPage />);
    await waitFor(() => screen.getByLabelText(/Optional API key/i));
    fireEvent.change(screen.getByLabelText(/Model id/i), {
      target: { value: "llama3" },
    });
    fireEvent.change(screen.getByLabelText(/Optional API key/i), {
      target: { value: "sk-secret-value" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Save/i }));
    await waitFor(() => {
      expect((screen.getByLabelText(/Optional API key/i) as HTMLInputElement).value).toBe("");
    });
    expect(screen.getByTestId("local-models-page").textContent).not.toContain("sk-secret-value");
  });

  it("clears a stale load error when a live snapshot arrives", async () => {
    getLocalModels.mockRejectedValue(new Error("Could not load local models"));
    let onEvent: ((ev: { kind: string; cursor?: number; snapshot?: LocalModelsSnapshot }) => void) | undefined;
    watchLocalModelEvents.mockImplementation((opts) => {
      onEvent = opts.onEvent;
      return () => {};
    });
    render(<LocalModelsSettingsPage />);
    await waitFor(() => {
      expect(screen.getByTestId("local-models-error").textContent).toMatch(/Could not load/i);
    });
    onEvent?.({
      kind: "snapshot",
      cursor: 2,
      snapshot: snapshot({ event_cursor: 2 }),
    });
    await waitFor(() => {
      expect(screen.queryByTestId("local-models-error")).toBeNull();
      expect(screen.getByTestId("local-models-hardware")).toBeTruthy();
    });
  });

  it("surfaces managed background install errors in the existing alert", async () => {
    getLocalModels.mockResolvedValue(snapshot({
      managed: {
        runtime: { status: "error", error: "checksum failed" },
        model: { status: "absent" },
        spec: "local:managed/qwen3-4b",
      },
    }));
    render(<LocalModelsSettingsPage />);
    await waitFor(() => {
      expect(screen.getByTestId("local-models-error").textContent).toContain("checksum failed");
    });
  });

  it("starts polling fallback only once", async () => {
    getLocalModels.mockResolvedValue(snapshot());
    let onError: (() => void) | undefined;
    let onDone: (() => void) | undefined;
    watchLocalModelEvents.mockImplementation((opts) => {
      onError = opts.onError;
      onDone = opts.onDone;
      return () => {};
    });
    render(<LocalModelsSettingsPage />);
    await waitFor(() => screen.getByTestId("local-models-hardware"));
    onError?.();
    onDone?.();
    onError?.();
    await waitFor(() => {
      expect(getLocalModelEvents).toHaveBeenCalledTimes(1);
    });
  });

  it("sends verify_tool_calling and renders capability status", async () => {
    const saved = {
      id: "ollama-127-0-0-1-11434",
      vendor: "ollama",
      base_url: "http://127.0.0.1:11434/v1",
      models: ["llama3"],
      selected_model: "llama3",
      healthy: true,
      tool_calling: { status: "unverified" as const, reason: "", checked_at: null },
    };
    getLocalModels.mockResolvedValue(snapshot({ externals: [saved] }));
    localModelCommand.mockResolvedValue(snapshot({
      externals: [{
        ...saved,
        tool_calling: {
          status: "verified",
          reason: "This model returned a tool call.",
          checked_at: 1,
        },
      }],
    }));
    render(<LocalModelsSettingsPage />);
    await waitFor(() => screen.getByTestId("local-external-ollama-127-0-0-1-11434"));
    await openCard("ollama-127-0-0-1-11434");
    const copy = screen.getByTestId("local-models-external").textContent;
    expect(copy).toMatch(/asks for a tool call and records the answer/i);
    expect(copy).toMatch(/does not run tools or enroll the model as a Puppetmaster swarm worker/i);
    expect(copy).not.toMatch(/lets this pilot/i);
    expect(screen.getByTestId("local-external-tool-calling-ollama-127-0-0-1-11434").textContent)
      .toMatch(/Unverified/);
    fireEvent.click(screen.getByRole("button", { name: /Test tool calling/i }));
    await waitFor(() => {
      expect(localModelCommand).toHaveBeenCalledWith({
        type: "verify_tool_calling",
        spec: "local:ollama-127-0-0-1-11434/llama3",
      });
      expect(screen.getByTestId("local-external-tool-calling-ollama-127-0-0-1-11434").textContent)
        .toMatch(/Verified/);
    });
    expect(screen.getByTestId("local-models-page").textContent).not.toMatch(/Recommend/i);
  });
});

describe("managed idle policy", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    watchLocalModelEvents.mockImplementation(() => () => {});
  });
  function installed(minutes = 0): LocalModelsSnapshot {
    return snapshot({managed: {
      ...snapshot().managed,
      runtime: {status: "ready"}, model: {status: "ready", id: "qwen3-4b"},
      process: null, idle_timeout_minutes: minutes, idle_timeout_enabled: minutes > 0,
    }});
  }

  it.each([
    ["running", null, "Running"], ["starting", null, "Starting"],
    ["stopping", null, "Stopping"], ["stopped", "inactivity", "Stopped after inactivity"],
    ["unknown", null, "Status unknown"], ["error", null, "Status unknown"],
  ])("labels %s residency separately from installation", async (residency, reason, label) => {
    const state = installed();
    getLocalModels.mockResolvedValue({...state, managed: {...state.managed,
      residency, stop_reason: reason,
      process: residency === "running" ? {pid: 9, healthy: true} : null,
    }});
    render(<LocalModelsSettingsPage />);
    await waitFor(() => expect(screen.getByTestId("local-models-managed-status")).toHaveTextContent(label));
    expect(screen.getByTestId("local-models-managed-status")).toHaveTextContent("Model Installed");
    if (reason === "inactivity") {
      expect(screen.getByText("Start to use this model.")).toBeTruthy();
      expect(screen.getByRole("button", {name: "Start"})).toBeTruthy();
    }
    expect(screen.getByText(/Only Marionette requests count/)).toBeTruthy();
    expect(screen.getByText(/shared external clients/i)).toBeTruthy();
  });

  it("synchronizes live policy and preserves unsaved edits across activity snapshots", async () => {
    let onEvent: ((event: unknown) => void) | undefined;
    watchLocalModelEvents.mockImplementation((opts) => {onEvent = opts.onEvent; return () => {};});
    getLocalModels.mockResolvedValue(installed());
    localModelCommand.mockResolvedValue({...installed(7), event_cursor: 3});
    render(<LocalModelsSettingsPage />);
    const input = await screen.findByLabelText(/Unload after inactivity/i);
    act(() => onEvent?.({kind: "snapshot", cursor: 1, snapshot: {...installed(5), event_cursor: 1}}));
    expect(input).toHaveValue(5);
    fireEvent.change(input, {target: {value: "7"}});
    act(() => onEvent?.({kind: "snapshot", cursor: 2, snapshot: {...installed(5), event_cursor: 2}}));
    expect(input).toHaveValue(7);
    fireEvent.click(screen.getByRole("button", {name: "Apply"}));
    await waitFor(() => expect(localModelCommand).toHaveBeenCalledWith({type: "set_policy", idle_timeout_minutes: 7}));
    act(() => onEvent?.({kind: "snapshot", cursor: 4, snapshot: {...installed(10), event_cursor: 4}}));
    expect(input).toHaveValue(10);
  });

  it.each([{residency: "invented"}, {active_requests: -1}, {idle_timeout_minutes: 0.5},
    {observed_at: "yesterday"}, {idle_deadline_at: Infinity}, {residency: "running", process: null}])(
    "rejects malformed lifecycle snapshots %j", async (bad) => {
      getLocalModels.mockResolvedValue({...installed(), managed: {...installed().managed, ...bad}});
      render(<LocalModelsSettingsPage />);
      await waitFor(() => expect(screen.getByTestId("local-models-error")).toHaveTextContent(/invalid/i));
      expect(screen.queryByTestId("local-models-idle-policy")).toBeNull();
    },
  );
});
