# 0482 — Bring a browser-downloaded statement into chat import

**Found:** Design discussion about importing a bank statement downloaded through a
laptop's Playwright MCP service.

**Affects:** [External MCP services for chat](../docs/ai-chat.md#external-mcp-services-for-chat),
[chat uploads](../backend/app/api/chat_uploads.py), and the
[reviewed statement import](../backend/app/api/imports.py).

## What happens

Playwright downloads the statement on the laptop. The user currently moves the
file into midinero by attaching it to the chat. A chat upload already detects
OFX/QFX from its bytes, offers **Import**, and feeds the ordinary account
matching, repeat warnings, transaction preview, and commit.

## Why it matters

A user can ask chat to help with a statement and review the same import they
would get from a manual upload. The file moves between the laptop and midinero
without sending statement contents to the model.

## Interaction

1. The user starts a statement task in chat and approves the Playwright
   service as usual. The user signs in or completes MFA in the browser when
   the bank asks.
2. The statement action starts a capture window on the selected browser tab
   or tab group. The laptop adapter captures completed downloads started
   in that window. Chat can show a candidate even if
   the user clicked Export manually in that tab. If there are multiple
   candidates, the user picks one. A download started in another tab or an
   earlier operation cannot become the candidate by happening to finish last.
3. Chat shows a single **Attach and review** action for the selected file.
   Show the browser source, display filename, size, and destination chat.
   The user explicitly approves this transfer, even when browser tools are
   approved for the conversation. A retry of the same authorized file may
   resume the transfer without a second approval.
4. The approved statement appears as a chat attachment and opens the regular
   Import preview when the conversation is still active. If the user navigated
   elsewhere, the attachment still offers **Import** on their return. The
   account selection, warnings, and final Import button are the ordinary
   reviewed flow.

## Implementation design

- **Capture on the laptop.** Use a small, opt-in adapter next to Playwright
  MCP. Keep the current browser tools and observe Playwright's download
  events in the attached page or context. A fixed, operator-installed
  Playwright page hook is the first integration to test. Save completed
  candidates in a private, bounded spool and track their browser operation.
  Each candidate gets an opaque handle and a short lifetime. Keep the spool
  independent of Playwright's temporary files, which can disappear when a
  browser context closes. The adapter accepts handles it issued for captured
  downloads. It exposes no arbitrary path reads or directory browsing.
  [Playwright page hooks](https://playwright.dev/mcp/configuration/options#init-page) ·
  [Playwright download lifecycle](https://playwright.dev/docs/downloads)
- **Use the existing private MCP connection.** The adapter advertises an
  opt-in statement handoff capability with a typed download result. It
  returns a resource link and bounded metadata for each candidate. midinero
  intercepts the dedicated result before generic model result handling. Bind
  its handle to the registered service and configuration revision, the
  owning chat and turn, and that download. After approval, the backend calls
  `resources/read` on that same MCP service. Treat the URI as an opaque
  protocol identifier and never dereference it as a URL or local path. The
  backend opens no new laptop-to-server upload listener.
  [MCP resource links](https://modelcontextprotocol.io/specification/2025-11-25/server/tools#resource-links) ·
  [MCP resource reads](https://modelcontextprotocol.io/specification/2025-11-25/server/resources#reading-resources)
- **Enforce the transfer boundary.** Check the Admin role, active turn,
  current service registration and approval at dispatch. Enforce the existing
  chat upload byte cap on decoded data and a finite wire response cap before
  parsing the MCP envelope. Verify byte length and checksum and sniff for
  OFX/QFX before storing it. Record the approval and transfer outcome using
  metadata only. The model receives a safe workspace name and status. Raw
  bytes, laptop paths, and resource handles stay out of model results,
  transcript activity, and logs. Browser browsing retains the existing PII
  rules independently of this transfer.
- **Reuse attachment storage and routing.** Extract the upload persistence
  operation from the multipart route so the transfer can use its filename
  normalization, size checks, content detection, hashing, storage, and
  cleanup. Bind the attachment to the initiating user message through the
  existing message link after their approval. Return the same chat upload
  descriptor used by manual attachments and use the existing `open_import`
  handoff with the session and upload IDs. Keep the existing upload schema,
  import services, and routes. Serialize the final lookup and store per
  chat. Use the initiating message ID and verified file hash to find an
  existing attachment on retry. A partial transfer leaves no attachment
  or preview.

The integration proof is a synthetic QFX download through the intended
Playwright Chrome extension configuration. Verify that the desktop adapter
observes a completed download from an already attached tab and retains it
through consent. If the page hook misses downloads in that mode, the adapter
needs a Playwright integration that owns the page's download event directly.
The backend transfer and import contract stay the same.

## What would close this

- A synthetic QFX downloaded on the laptop appears as one attachment in the
  initiating chat after **Attach and review**. The standard preview opens
  with the same account match, repeat warning, and transactions as the same
  file uploaded by hand. No ledger rows change before the ordinary commit.
- One approved browser session can make multiple Playwright calls before the
  transfer prompt. Decline, cancel, expiry, service change, or a foreign chat
  or turn prevents a new transfer. Multiple candidates require a selection.
- Invalid, oversized, and interrupted transfers leave no committed attachment.
  A successful transfer retried after a lost response returns the same upload.
  Statement bytes are absent from model input, tool audit, and app logs.
- Browser and laptop-hosted MCP work over the existing private connection with
  the synthetic fixture. Manual attachment and import continue to work.
