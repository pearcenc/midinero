# 0481 — Manage the container MCP token in Settings

**Requested:** Generate or replace a single database-backed MCP token from
Settings.

## Acceptance

- The container makes MCP available by default without issuing a credential.
  Admins can generate or regenerate a token in Settings without restarting.
  The optional startup kill switch still applies.
- Settings shows a newly issued token once and offers a copy action. SQLite
  stores one verifier in the active database. Concurrent edits reject stale
  generations without replacing the current token.
- Each native request authenticates. Rotation terminates the previous generation's
  sessions and frees capacity even when an SSE stream was open. A financial write
  rechecks its generation within the write transaction after client approval.
- Temporary status or clipboard failures keep the issued token visible for
  manual copying. A confirmed newer generation clears the replaced token.
- Settings status and live revision events carry no credential. The Desktop
  and checkout launches keep their existing access rules.
- The operator guide explains moving from the old mounted token and rotating
  after a restore. The container smoke issues a disposable credential through
  Settings and uses it for Streamable HTTP.

## Outcome

See [operator setup](../README.md#container-mcp-server-0480) and the
[database contract](../docs/database.md#container-mcp-access-0481).
