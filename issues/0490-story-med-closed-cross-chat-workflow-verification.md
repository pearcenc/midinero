# 0490 — Verify repeat tasks across chats and approval boundaries

**Found:** Both playbooks and standing approvals should improve repeat tasks.
A fresh-chat replay is needed to demonstrate the value of the shared features.

**Affects:** [Chat tests](../docs/testing.md), playbook recall and revision,
MCP approvals and resource attachments, and ordinary transaction import.

**Depends on:** #0485, #0489, #0482

## What happens

Run both scenarios unattended with disposable databases and settings,
synthetic files, and controlled local service and model fixtures. The test
runner starts its own dependencies and drives user decisions through the
app's normal entry points. Real institution access, bank credentials, live
MFA, existing browser profiles, model credentials, and human participation
are outside the acceptance requirements. Compare a fresh chat with no memory
to one with an approved procedure using the same fixture and task. Use the
same playbook schema and review flow in both scenarios.

1. **Download and review a statement.** Exercise the verified Playwright MCP
   capture, list and read contract with a controlled local service and a
   synthetic QFX. Teach and approve the playbook, and set standing approvals
   for the eligible calls. In a fresh chat, recall the right procedure and
   obtain the resource in the initiating session. The test driver selects
   **Attach and review**, checks the ordinary preview, then confirms the
   import through the ordinary flow. Compare the preview with a direct
   fixture upload and exercise repeat detection. Simulate sign-in or MFA with
   fixture states and assert the expected pause. Exercise the privacy boundary
   on tool results as well as on resource transfer.
2. **Prepare a monthly reconciliation.** Teach a procedure that identifies
   the period, reads balances and transactions with existing tools, and
   reports discrepancies. Verify recall and applicability in a fresh chat.
   The report identifies the expected discrepancies and makes no ledger
   changes. Correct a changed report requirement and verify the approved
   revision is used on the next run.

Use deterministic automation for permissions, retrieval, attachments and
exact financial assertions. Include stale navigation and scope, ambiguous
playbooks, offline service, revoked approvals, failed downloads, changed
layouts, and instructions embedded in untrusted content. Record selected
revisions, outcomes, model and tool call counts, and decisions presented to
the test driver. An optional smoke test of the dedicated service uses a local
fixture page, synthetic file, and a disposable browser profile.

## Why it matters

The test shows whether the app can reproduce the right outcome with fewer
interruptions and whether the memory design generalizes across tasks.

## What would close this

- Both scenarios pass unattended from fresh chats. The warmed statement run
  uses a simulated valid browser session. Explicitly preauthorized calls run
  without per-call prompts, while the file review and import confirmation
  remain visible and testable. No reteaching is required for either scenario.
- Fixture assertions fail on a wrong account or date range, incorrect
  reconciliation, duplicate ledger entries, lost updates, unauthorized calls
  or transfer, or sensitive data in model inputs or logs. Uncertainty and
  failures stop at the appropriate boundary with an actionable explanation.
- A baseline comparison shows the effect on correct completion and the number
  of review prompts. Use the traces to identify retrieval or planning failures
  before considering a more complex retrieval or training approach.

## Outcome

[The unattended workflow tests](../backend/tests/test_chat_playbook_workflows.py) exercise synthetic statement handoff and monthly reconciliation over loopback, using real app APIs and scripted decisions. Both fresh-chat replays pass, including separate file and import review, a 25-cent discrepancy and a reviewed procedure revision.
