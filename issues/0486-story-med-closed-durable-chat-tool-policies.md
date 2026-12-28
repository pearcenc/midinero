# 0486 — Persist and enforce chat tool policies at dispatch

**Found:** Current MCP tool and service approvals are held in process and lapse
on restart. Users need to preauthorize selected tools for recurring tasks.

**Affects:** [Chat approval broker](../backend/app/chat_grant.py),
[external MCP dispatch](../docs/ai-chat.md#external-mcp-services-for-chat), and
[database copy and restore](../docs/database.md#backups-0452).

**Depends on:** #0484

## What happens

Persist policy rules and their structured change history in the local SQLite
database. Provide an Admin-only interface for the composer to read effective
policies and update rules, including when a registered server is offline.

- Match a registration by ID and reviewed configuration revision, and match a
  tool by its original MCP name. Check role, Data access, active chat and turn,
  service availability and selected-tool eligibility before authorizing dispatch.
- Resolve an exact-tool rule before the service default. At the same level the
  conversation rule takes precedence over a durable rule. A missing rule means
  **Prompt**. A direct **Prompt** can override an inherited allow. A service rule
  covers the selected tools for the revision the user reviewed.
- A row identifies its mode, registration and optional tool, optional
  conversation, and installation and database binding. Store installation
  identity app-wide. Use a database binding that detects copies and invalidates
  supported restores or replacements, including restores to the original path.
  A binding stored only within the copied database is insufficient.
- **Always allow** saves a durable rule and clears the direct current-chat
  override. **Allow for session** replaces a direct durable allow with a
  current-chat allow. **Prompt** removes direct allows in the current-chat and
  durable scopes for that row and writes a durable prompt rule. **Use service
  default** clears both direct rules on that tool so it can inherit. Show the
  affected scopes before saving. Other conversations retain their own
  overrides. Parent edits preserve visible child exceptions.
- Keep the original one-call review bound to its exact arguments. Recheck
  eligibility and registration before dispatch, including after a pending
  decision. A policy edit affects later calls. It does not accept a pending
  request. Stop using a conversation's rules when Data access is disabled or the
  chat is archived, and clear those rules so reopening needs a fresh decision.
- Write each policy change and its structured audit event in one transaction.
  Include the source and effective scope on automatic calls. Store policy IDs,
  tool identities, modes and outcomes without recording secrets, browser content,
  file data, or sensitive arguments in policy history.

## Why it matters

The composer can show the same policy the backend enforces. Revoking a rule
also takes effect for later calls in an already-running turn.

## What would close this

- Tests cover exact vs. grouped and conversation vs. durable resolution, explicit
  prompt exceptions, one-call approval, concurrent revoke before dispatch,
  and scope-changing selection, endpoint or transport edits. Discovery alone
  grants no permissions.
- Session rules work after restart only in their original conversation. Durable
  rules apply in new chats only on the enrolled installation and database.
  Copy, restore, changed registration, disabled Data access, archived chat,
  and ReadOnly cases fail closed. Replaying history grants nothing.
- Current in-memory grants acquire no durable authority during transition.
  Built-in financial changes still use their exact-change review. Tests use
  disposable database and settings files.

## Outcome

SQLite stores policies and change events with installation and physical database bindings. The loopback suite covers precedence, revocation at dispatch, service revisions, access gates, restart behavior and copied databases.
