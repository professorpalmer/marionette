# MCP servers

Marionette is an MCP client. You add a Model Context Protocol server, and
the pilot can call the tools that the server lists. Marionette does not
hard-code the tools of a server. It reads them from the server.

## Add a server

Use one of these three paths:

- **UI:** State > MCP > Add. The pane also shows a seed catalog for
  one-click adds.
- **Pilot:** ask the pilot. It uses the `manage_mcp` tool with the actions
  `list`, `add`, `start`, `stop`, `refresh`, and `remove`.
- **File:** edit `~/.pmharness/mcp.json`. The file has the standard
  Claude / Cursor shape.

```json
{
  "mcpServers": {
    "github": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-github"],
      "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "..."}
    },
    "acme": {
      "url": "https://mcp.acme.com/rpc",
      "headers": {"Authorization": "Bearer ..."},
      "allowed_tools": ["search", "read_file"]
    }
  }
}
```

The seed catalog has `github`, `filesystem`, `puppeteer`, `aws`, `vercel`,
and `firecrawl`. Firecrawl needs `FIRECRAWL_API_KEY`.

## Transports

| Transport | Config keys | Notes |
|---|---|---|
| stdio | `command`, `args`, `env` | Marionette starts the server as a local process in its own process group. |
| Streamable HTTP | `url`, `headers` | For hosted servers and Docker containers. JSON and SSE replies are both read. |

The HTTP client uses only the Python standard library.

## How the pilot sees the tools

- Each server tool gets the name `mcp_<server>__<tool>`. Two servers can
  have tools with the same name.
- A tool name that a provider does not accept (other characters, more than
  64 characters) gets a short, stable name with a hash. The call still
  sends the name that the server listed.
- Server tools are not in the prompt at the start of a turn. The pilot
  finds them with `search_tools`, or calls one with `call_mcp`.
- `allowed_tools` limits a server to the listed tool names. A value that is
  not a list allows no tools.

## Reliability

- Marionette starts a server when the pilot first needs it, not at app
  start.
- `tools/list` reads every page of the list.
- A server that sends `notifications/tools/list_changed` gets a fresh tool
  list at the next pilot step.
- A server with no tools capability gives an empty tool list, not an error.
- Marionette answers requests from a stdio server (`ping` and others).
- When a call to a stdio server times out, Marionette sends
  `notifications/cancelled`.
- A circuit breaker opens for 60 s after 3 failures in 60 s.
- A stdio server that misses 2 answers in a row restarts.
- When an HTTP session expires, Marionette starts a new session and sends
  the call one more time.
- One reply can be 16 MB at most.
- On macOS and Linux, a small supervisor process stops each stdio server
  group when the backend stops, also after a forced kill.

## Security

- To add a stdio server, the pilot must send `confirm=true`, because the
  server is a local process. An HTTP server needs no confirmation.
- A stdio server gets a small base environment (`PATH`, `HOME`, and
  similar) plus its own `env`. It does not get the API keys of the
  backend.
- HTTP servers on loopback and LAN addresses are allowed by default,
  because you add them yourself. Cloud metadata addresses stay blocked.
  Redirects to another host are checked again.
- `mcp.json` is readable by the owner only.
- `manage_mcp` output shows `env` and `headers` values as `REDACTED`.
- `~/.pmharness/state/mcp_invocations.json` keeps a short record of
  recent tool calls: tool, ok, error, and time. It keeps no arguments and
  no results.

Portable plugins can add MCP servers too. When a plugin server has the
same name as a server in `mcp.json`, the `mcp.json` server wins.

## Settings

| Env var | Default | Effect |
|---|---|---|
| `PMHARNESS_MCP_ALLOW_PRIVATE` | on | `0` blocks HTTP servers on loopback and LAN addresses. |
| `HARNESS_MCP_SUPERVISOR` | on | `0` turns off the stdio supervisor. It is always off on Windows. |
| `FIRECRAWL_API_KEY` | none | Turns on the Firecrawl catalog entry. |

## Example

[Discord MCP](discord-mcp.md) shows one Docker HTTP server from start to
end.

Back to [Features](README.md).
