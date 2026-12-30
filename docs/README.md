# Marionette docs

Full docs set.
Short tour and install: the [project README](../README.md).

## Start

| Doc | What it covers |
|---|---|
| [Install and update](start/install.md) | Installers, launcher commands, requirements, distribution paths, run from a checkout |
| [Configuration](start/configuration.md) | Env vars, compact residual, Jev opt-in, job cost pricing |
| [Demo](start/demo.md) | 10-minute live walkthrough |

## Features

| Doc | What it covers |
|---|---|
| [Capabilities](features/capabilities.md) | Three panes and the full capability table |
| [Encrypted sessions](features/encrypted-sessions.md) | Encryption at rest for saved keys and new chats, on by default |
| [Computer use](features/computer-use.md) | In-app browser and native app control |
| [MCP servers](features/mcp.md) | Add stdio and HTTP MCP servers |
| [Discord MCP](features/discord-mcp.md) | Optional Discord MCP recipe |

## Design

| Doc | What it covers |
|---|---|
| [Why Marionette](design/why.md) | No best model. Aligned incentives |
| [Architecture](design/architecture.md) | The authoritative reference for how the system works |
| [Distiller](design/distiller.md) | Sessions into skills, rules, and wiki pages |

## Evidence

| Doc | What it covers |
|---|---|
| [Benchmarks](evidence/benchmarks.md) | SWE-bench Lite and NL2Repo-Bench, with sources |
| [Findings](evidence/findings.md) | Which models can drive the harness |
| [Router evaluation](evidence/router-evaluation.md) | Recorded router comparison |
| [Chat-quality diagnosis](evidence/chat-quality-diagnosis.md) | Dated diagnosis of chat quality |

## Develop

| Doc | What it covers |
|---|---|
| [CONTRIBUTING.md](../CONTRIBUTING.md) | Setup, ground rules, PR flow |
| [AGENTS.md](../AGENTS.md) | Rules for agents working in this repo |
| [Releasing](develop/releasing.md) | Distribution, tags, GitHub Releases |
| [Puppetmaster consumer development](develop/puppetmaster-consumer-development.md) | Test against a local Puppetmaster checkout |
| [NOTICE.md](../NOTICE.md) | Third-party attributions |

## Directory guides

| Directory | Guide |
|---|---|
| Product backend | [`harness/`](../harness/README.md) |
| Research rig | [`pmharness/`](../pmharness/README.md) |
| Desktop app | [`desktop/`](../desktop/README.md) |
| Old Electron app | [`webapp/`](../webapp/README.md) |
| Topic folders | [start](start/README.md), [features](features/README.md), [design](design/README.md), [evidence](evidence/README.md), [develop](develop/README.md) |
