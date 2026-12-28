# 0489 — Draft and revise playbooks from verified work

**Found:** The user wants to teach a procedure by doing it once and update it
when tools or pages change.

**Affects:** [Chat memory](../docs/ai-chat.md#agentic-memories), the activity
trail, and playbook curation.

**Depends on:** #0485, #0488

## What happens

An explicit request such as “save how you did that” opens an editable draft.
Use the task's safe, verified outcomes to draft reusable steps, success checks
and pause conditions. The proposal shows the exact content and scope before
the user saves it. Server-side draft and approval state bind the action to
the reviewed content, current database and base revision. Tool output alone
cannot trigger a save. Background work and transient task state stay in the
activity trail.

When a verification check fails, report the blocker and use the normal task
flow to investigate or ask for help. After a verified correction, offer a diff
for the user to review. If the attempted task is incomplete or unverifiable,
the draft identifies the unresolved check and cannot be saved as a verified
revision. Mark last verified use only after a validated outcome or explicit
user confirmation. Keep that evidence as safe status and provenance metadata.

## Why it matters

The agent can improve a reusable procedure over time. The user sees exactly
what will carry forward and can reject an incorrect repair.

## What would close this

- An explicit request creates an editable proposal. Accepting it saves the
  reviewed content once. Cancel, denial, timeout, stale base revision and
  changing the draft after review cannot publish the proposal.
- A verified repair can update one playbook. The old revision stays active
  until acceptance. Failed checks are visible and do not register as a
  successful replay.
- Page text, attachments, and tool output cannot authorize a memory write.
  Synthetic sensitive text is rejected or removed before it reaches the
  draft, its audit trail, or a subsequent recall. This includes PII from
  chat uploads under the existing privacy boundary.

## Outcome

Chat proposes editable procedural drafts from safe outcomes. A reviewed version and a database-bound token control publication. The tests cover expiration, discard, revision conflicts and confirmation of verified use.
