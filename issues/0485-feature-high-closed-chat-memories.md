# 0485 — Save and reuse task playbooks across chats

**Found:** A user can teach the agent a multi-step task in one conversation
and needs it to recall the verified procedure in another conversation.

**Affects:** [Roadmap](../ROADMAP.md), [agentic memory](../docs/ai-chat.md#agentic-memories),
chat planning, and Settings.

**Blocks:** #0487, #0488, #0489, #0490

## What happens

Add procedural memories to the local memory system. A playbook tells chat
when a procedure applies, what to do, how to check the result, and when to
pause. Give it a title, aliases, scope, and approved revision. The same form
can describe collecting files with an MCP service, reconciling a ledger, or
preparing a recurring report.

Users can create playbooks, ask chat to draft one from a successful run,
and inspect, edit, or archive them. On a later task, chat can find the active
revision before planning a tool call. After a verified repair, it can propose
an update for review. The current approved revision stays active until the
user accepts a replacement or archives it.

Use bounded steps written in plain language and application references for
configured tools or records. A memory guides planning. The app resolves
references, checks present permissions, and runs the ordinary review for
sensitive calls. Memory records contain no executable code, credentials,
permissions, or transient state from a run. Conversation history, existing
memory records, and the ledger retain their own roles. The first release
enables recall for approved procedural records. The existing fact,
preference, and goal records remain inspectable under their current read
contract, with no automatic enrollment in recall.

## Why it matters

The ledger can answer what happened. A playbook preserves how to repeat work
and what a good outcome looks like, even when the teaching conversation is no
longer open. A user can teach and correct procedures using one shared capability.

## What would close this

- A user can save a procedure from chat, find it in Settings, and use it in
  a fresh chat using a natural alias. The recalled revision and its scope
  are visible. An uncertain or outdated procedure prompts for clarification
  or repair when proceeding could produce the wrong result.
- Curation applies on subsequent turns. Drafts and archived versions stay out
  of recall. Revisions can be reviewed as diffs. A conflicting save cannot
  silently replace a newer approved revision.
- Recall stays within the open database, respects current role and Data
  access, and sends bounded, validated memory content to the model. The user
  retains control of tool policy, file transfer and financial changes.
- The same memory lifecycle works for both integration scenarios in #0490.
  Document the storage, retrieval, approval and evaluation contracts in the
  delivering changes.

## Stories, in order

1. #0487 — Store and curate versioned playbooks in Settings.
2. #0488 — Recall scoped playbooks before planning.
3. #0489 — Draft and revise playbooks from verified work.
4. #0490 — Validate repeat tasks across conversations and approval boundaries.

## Outcome

Settings and chat share an approved, versioned playbook store. Scoped recall runs before planning and explicit review controls learning and verified use. The contracts are in [AI Chat](../docs/ai-chat.md#agentic-memories).
