# 0480 — Expose container MCP tools and live app updates

**Found:** User requested MCP access to the container's chat agent tools.
**Affects:** Container backend, chat tool registration, sandbox, approvals, audit and every active UI

## What happens

Native MCP clients can invoke Midinero's data tools through the container's
existing backend process. An open Midinero UI refreshes as application
state changes, including changes from an external MCP client.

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
- One authorized same-origin server stream per UI catches up after startup and
  reconnect. It coalesces committed database and local runtime changes, including
  changes from MCP, chat, browser APIs, imports and background work.
- Visible data refreshes through the normal Vue/Pinia paths with the route,
  filters, requested dates and drafts intact. A chat tool result updates its own
  conversation without triggering a second data refresh. The feed releases its
  server response before desktop shutdown and file switching.
- Disposable tests cover protocol, API guards, catalog parity, sandbox and
  upload isolation, approval, and live updates across independent clients.
  The packaged container smoke script probes MCP.

## Outcome

The [container operator guide](../README.md#container-mcp-server-0480) documents
startup and client configuration. The [tool contract](../docs/ai-chat.md#container-mcp-0480)
describes shared gates, client confirmation and session isolation.
[Integration tests](../backend/tests/test_mcp_server.py) use the official MCP
client to exercise the HTTP transport and confirmation callbacks.

The [live update contract](../docs/architecture.md#live-updates-across-clients-0480)
lists UI surfaces, non-database sources and lifecycle boundaries. The same
HTTP integration module checks that two independent SSE clients see committed
browser, repository and MCP writes, file-backed preferences and backup status.
It checks read and rollback silence, reconnect catch-up, and shutdown with a
connected stream. Regression tests also exercise malformed runtime inputs,
failed refresh retry, concurrent pagination, and a ledger draft preserving
a label committed by another client.
