# 0484 — Manage recurring tool permissions and review sensitive actions

**Found:** Recurring agent tasks need permission to use configured tools across
chats, with fewer interruptions and clear control over sensitive actions.

**Affects:** [Roadmap](../ROADMAP.md), [chat approvals and external MCP](../docs/ai-chat.md#external-mcp-services-for-chat), chat attachments, and desktop database switching and recovery.

**Blocks:** #0486, #0483, #0482

## What happens

Users can review permissions from the chat composer and set a policy for an
external MCP tool or its selected service group. The choices are **Prompt**,
**Allow for session**, and **Always allow**. An approval card also offers an
exact-call approval. The dispatch check uses the current policy and the tool's
current registration. The app shows which permission applies and how to revoke it.

Standing rules cover eligible tool calls. Transferring an external file into
chat uses an explicit **Attach and review** decision for the selected file.
Built-in financial mutations keep their exact-change review. Saving a memory
uses its own reviewed save flow (#0489). The model and stored playbooks have
no authority to create or widen tool permissions.

## Why it matters

A user can set up a recurring task once and run it again in a fresh chat. The
user can audit automatic calls and intervene at decisions that still require
review, such as transferring a file or committing a ledger change.

## What would close this

- From the composer, an Admin can inspect, set, and revoke per-tool and
  per-service policies before starting a task. Exact-tool exceptions stay
  visible and take precedence over service defaults.
- A session rule survives reopening the same chat after restart. A durable
  rule applies in a new chat on the same installation and database. Revocation,
  changes to registration, database copy or restore, and current access gates
  take effect at dispatch. Automatic calls identify the policy used in audit.
- A file offered by a supported MCP service can become a chat attachment after
  review. The backend fetches and validates it without putting raw bytes or its
  resource handle in model context. The normal attachment action is available
  after transfer, including the existing preview and commit flow for OFX/QFX.
- Each attached story closes with the delivered contracts recorded in the
  engineering docs. #0490 exercises this feature with procedural recall in a
  fresh conversation.

## Stories, in order

1. #0486 — Persist and enforce approval policies at dispatch.
2. #0483 — Inspect and manage policies from the composer.
3. #0482 — Attach a captured MCP resource after explicit review.

## Outcome

The composer exposes persistent tool and service rules, and the dispatcher audits the rule used. File attachment and financial import remain separately reviewed. The outbound MCP and attachment contracts are in [AI Chat](../docs/ai-chat.md#external-mcp-services-for-chat).
