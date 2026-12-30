# Third-Party Attributions

## Hermes Agent (provider profile data)

`harness/providers.py` adapts the declarative provider-profile DATA (provider
names, API-key environment variable names, base URLs, API modes, and aliases)
from the Hermes Agent project's `providers/` and `plugins/model-providers/`
profiles.

Only the declarative profile data and shape are borrowed. Hermes's transport and
agent core are NOT used -- pm-harness keeps its own thin drivers
(`pmharness/drivers/openai_compat.py`, `pmharness/drivers/anthropic.py`).

  Hermes Agent
  Copyright (c) Nous Research
  Licensed under the MIT License.
  https://github.com/NousResearch/hermes-agent

The MIT License permits use, copy, modification, and distribution provided the
copyright notice and permission notice are retained. This NOTICE preserves that
attribution.

## Rune and OpenCode (desktop app)

The desktop app in `desktop/` draws with Rune and uses crates of the OpenCode desktop client
(`session-view`, `opencode-kit`) as pinned dependencies. `desktop/crates/session-view-next` and
`desktop/vendor/terminal` are changed copies of OpenCode crates. Parts of `desktop/features/updater` and
`desktop/tools/package` are ports of OpenCode scripts and code.

  Rune, OpenCode
  Copyright (c) Anomaly
  Licensed under the MIT License (`desktop/crates/session-view-next/LICENSE`).
  https://github.com/anomalyco/rune
  https://github.com/anomalyco/opencode

The terminal links libghostty-vt of Ghostty.

  Ghostty
  Copyright (c) Mitchell Hashimoto, Ghostty contributors
  Licensed under the MIT License.
  https://github.com/ghostty-org/ghostty

The dictation helper of the desktop app (`speech-local`) links transcribe.cpp and ggml.

  transcribe.cpp
  Copyright (c) 2026 The transcribe.cpp authors
  Licensed under the MIT License.
  https://github.com/handy-computer/transcribe.cpp

  ggml
  Copyright (c) 2023-2026 The ggml authors
  Licensed under the MIT License.
  https://github.com/ggml-org/ggml

The app downloads the speech model when the user asks for it. It is no part of the installers.

  Cohere Transcribe 2 Nano (GGUF file by handy-computer)
  Copyright (c) Cohere
  Licensed under the Apache License 2.0.
  https://huggingface.co/handy-computer/cohere-transcribe-2.0-nano-gguf

The installers of the desktop app carry the Chromium Embedded Framework (BSD license) and Chromium. Their
license texts are in the browser engine folder of the installed app.
