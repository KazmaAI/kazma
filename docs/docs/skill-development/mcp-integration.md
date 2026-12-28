---
sidebar_position: 3
---

# MCP Integration

> This page is published at [kazma.ai/docs/skills/mcp-integration/](https://kazma.ai/docs/skills/mcp-integration/) ([Arabic](https://kazma.ai/ar/docs/skills/mcp-integration/)).

Kazma skills can connect to Model Context Protocol (MCP) servers for external tool access.

## What is MCP?

MCP (Model Context Protocol) is a standard for connecting AI agents to external tools and data sources.

## Configuration

List the MCP servers your skill needs in its manifest:

```yaml
mcp_servers:
  - name: weather-api
    type: stdio
    command: ["python", "-m", "weather_server"]
    env:
      WEATHER_API_KEY: "${WEATHER_API_KEY}"

  - name: database
    type: sse
    url: "http://localhost:3001/sse"
    headers:
      Authorization: "Bearer ${DB_TOKEN}"

  - name: file-server
    type: streamable-http
    url: "http://localhost:3002/mcp"
```

The list says what the skill needs; Kazma does not start these servers from it. Add each one on the **MCP Servers** page with **Add Server**, and choose its type under **Transport**. `weather_server` stands for a Python module of your own.

## Server types

| Type | Transport | Use case |
|---|---|---|
| stdio | stdin/stdout | Local processes |
| sse | Server-Sent Events | Remote HTTP servers |
| streamable-http | HTTP streaming | Modern MCP servers |

## Security

The permissions in the manifest say what the skill needs:

- `network_outbound` for network access
- `file_read` / `file_write` for file access

While approvals are on, as they are by default, Kazma shows an approval card in a chat for every MCP tool. A call runs without one only when you listed the tool in `KAZMA_MCP_SAFE_ALLOWLIST` or already allowed it in this chat. A `stdio` server gets a basic environment and the variables you enter for it. Connect only servers you trust.
