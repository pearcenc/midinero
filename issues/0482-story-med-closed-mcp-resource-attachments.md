# 0482 — Attach a captured MCP resource after explicit review

**Found:** An external MCP service can produce a file needed in chat. The user
currently has to locate it and attach it by hand. The dedicated Playwright MCP
service provided a working example by exposing a downloaded synthetic QFX.

**Affects:** [External MCP services](../docs/ai-chat.md#external-mcp-services-for-chat),
[chat uploads](../backend/app/api/chat_uploads.py), and existing attachment actions.

**Depends on:** #0484, #0486, #0483

## What happens

Offer an opt-in handoff for supported file-producing MCP services. The app
shows a candidate with its source, safe display name, size when known, and
destination chat. If several candidates qualify, the user selects a file.
**Attach and review** approves the transfer of that specific candidate. The
attachment uses the existing storage, content detection, and actions. When the
chat is still active, open the existing preview if the file has one.

## Why it matters

Users can carry the results of an external tool into chat without moving
files manually or exposing their contents to the model during transfer.
Each file still has a clear source and destination.

## MCP contract

- Use the existing private MCP connection and an explicitly enabled service
  with an understood capture contract. Resolve candidates from a bounded
  `resources/list` on the initiating session for the first adapter. Support
  only resources the capture operation identifies as completed in its window.
  A generic resource URI, a path in tool text, or an unrelated catalog entry
  cannot become an attachment. Keep service-specific discovery in the
  capture integration and share the approval, fetch and storage flow.
- For the verified Playwright setup, the service launches its own browser with
  a persistent profile. The adapter starts `browser_capture_downloads` on the
  selected tab. The server describes a five-minute capture window. The
  synthetic probe confirmed the file appeared in that session's
  `resources/list` and returned identical bytes via `resources/read`. The
  click result supplied no resource link. Use that contract and verify that
  downloads from prior operations or outside the selected tab are excluded.
- Bind the candidate to the service registration and revision, MCP session,
  capture operation, initiating chat and turn, and resource identifier.
  Recheck role, Data access, service eligibility, chat and turn, approval,
  and candidate validity when fetching. Call `resources/read` on the same
  service and session. Treat the URI as opaque. The backend does not open
  URLs or paths derived from the identifier. Transfer consent is independent
  of approval to invoke capture or browser tools.
- Bound metadata, wire response and decoded file size. Verify any advertised
  size or digest, compute a local hash, and apply existing upload validation
  and content sniffing. Keep raw bytes, sensitive source metadata, paths, and
  resource handles out of model results, chat activity, and logs. The
  attachment's later use follows the existing chat privacy rules.
- Reuse the chat upload storage and message binding. Serialize the final
  attachment lookup and store so a retry of the same authorized candidate
  returns the existing attachment. A failed or partial read creates no
  attachment. If the session or capture expires before transfer, ask for a
  fresh capture. If the file is already attached, it stays available to the
  user through the ordinary attachment UI.

## What would close this

- Run acceptance checks unattended with local synthetic files and a controlled
  MCP fixture that implements the verified download contract. Drive approvals
  and preview actions through the app's normal entry points. Live institutions,
  personal browser state, and human actions are outside the test requirements.
- A synthetic supported file appears in the right chat once after explicit
  approval. A non-statement attachment follows the same transfer path.
  For OFX/QFX, the ordinary preview agrees with a manual upload, including
  matched account, transaction rows and repeat warnings. Ledger writes still
  require the ordinary reviewed commit.
- A standing service allow alone cannot cause a transfer. Decline, cancel,
  expired capture, foreign scope, service change, an arbitrary resource, and
  an unrelated tab or prior download all fail closed.
- Invalid, oversized, and interrupted responses leave no committed
  attachment. Retrying after a lost response creates no duplicate. Synthetic
  PII in the resource stays out of model inputs and logs.

## Outcome

The reviewed Playwright adapter fetches a single approved resource on its initiating MCP session and binds it through ordinary chat storage. The loopback workflow checks preview parity, explicit import, duplicate detection and transfer failures.
