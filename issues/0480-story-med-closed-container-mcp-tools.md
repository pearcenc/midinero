# 0480 — Expose chat data tools through container MCP

**Found:** User requested MCP access to the container's chat agent tools.
**Affects:** Container backend, chat tool registration, sandbox, tool approvals and audit

## What happens

Native MCP clients can invoke Midinero's data tools through the container's
existing backend process.

## Why it matters

An external assistant can use the same financial reads, sandbox workflows and
reviewed write operations as the built-in chat agent.

## What would close this

- The opt-in container route uses MCP Streamable HTTP with a separate bearer
  and Origin validation. Desktop and ordinary UI authorization retain their
  existing behavior.
- The catalog uses shared schemas and settings. Tool calls use shared handlers,
  data validation, financial safety checks and audits with no model dependency.
- MCP tools have a session workspace, separate from all browser chat data and
  uploads. The operator guide explains context-specific catalog limits.
- A protected write waits for the connected client's form elicitation response.
  Decline, cancel, missing capability or an asserted ReadOnly role leave the
  financial data unchanged.
- Disposable tests cover protocol, API guards, catalog parity, sandbox and
  upload isolation, and approval. The packaged container smoke script probes MCP.

## Outcome

The [container operator guide](../README.md#container-mcp-server-0480) documents
startup and client configuration. The [tool contract](../docs/ai-chat.md#container-mcp-0480)
describes shared gates, client confirmation and session isolation.
[Integration tests](../backend/tests/test_mcp_server.py) use the official MCP
client to exercise the HTTP transport and confirmation callbacks.
