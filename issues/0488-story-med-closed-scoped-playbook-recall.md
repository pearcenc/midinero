# 0488 — Recall the relevant playbook before planning

**Found:** The old memory tools are disabled. Optional keyword search alone
would leave the agent to guess when to consult a procedure and which one to use.

**Affects:** [Chat orchestration](../docs/ai-chat.md),
[memory validation and search](../backend/app/memory.py), and chat activity.

**Depends on:** #0485, #0487

## What happens

Add an explicit playbook lookup at the start of eligible task planning. Use
exact playbook IDs and validated scope references when present. Match titles
and aliases next, then use local FTS5 search within the eligible scope. Keep
the candidate set and model context bounded. Allow a user to select a playbook
explicitly, and show which approved revision was applied in chat activity.
Reopening a conversation uses the current active revision. In a running turn,
keep the selected revision stable and check for an edit or archive before
starting a further step based on that revision.

Retrieve approved active revisions for the current database only. Treat
memory text as data and resolve its references against current tool and data
access before use. For the initial release, enable procedure recall in Admin
turns with Data access. Missing, ambiguous, stale, or inaccessible references
lead to a concrete pause when proceeding could affect the wrong account or
resource. A task with no relevant playbook continues through ordinary chat.

## Why it matters

Useful recall means choosing a procedure early enough to help the task and
knowing when the result is ambiguous. Exact scope matters when similar tasks
share the same vocabulary.

## What would close this

- A fresh chat resolves a playbook by explicit selection, by a scope-aware
  alias, and by a matching text query. Tests cover ambiguous account aliases,
  conflicting procedures, unavailable services, changed tool bindings, and
  selective abstention. The activity trail can explain the selection.
- Disabled Data access, ReadOnly role, database switch, archive, and
  unapproved revisions cannot inject the playbook into a new turn. Procedural
  text cannot expand tool availability, set a policy, or authorize a transfer.
- Model context stays within the documented budget and contains no sensitive
  identifiers or file contents from retrieval. Track misses on the shared
  scenarios in #0490 before considering embeddings or broader recall.

## Outcome

Admin turns with Data access select an approved revision by explicit ID, scoped title or alias, or local text match. The replay tests cover ambiguity, unavailable references and revision changes during a pending call.
