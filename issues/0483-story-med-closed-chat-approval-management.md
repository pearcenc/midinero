# 0483 — Manage tool approvals from the chat composer

**Found:** The user wants to inspect and set tool permissions before the
agent needs them, including permissions that carry into future chats.

**Affects:** [Chat panel](../frontend/src/components/ChatPanel.vue),
[chat approval broker](../backend/app/chat_grant.py), and
[external MCP tools](../docs/ai-chat.md#external-mcp-services-for-chat).

**Depends on:** #0484, #0486

## What happens

Chat currently asks at the point of an external MCP call. Single-call,
single-tool, and service-wide approvals are accessible from the prompt.
The conversation has no place to review all policies or choose a default
for future chats.

## Why it matters

The user can set up the tools they intend to use before starting a task,
see exactly what is covered, and change a broad permission without waiting
for a tool call. A recurring workflow using the dedicated Playwright MCP
service can reuse a permission in a new conversation on the same installation
and books.

## Interaction

Place a Lucide `ShieldCheck` button labeled **Tool approvals** beside the
paperclip. It toggles an approval manager over the chat transcript area.
Keep it local to the chat panel. Closing it restores the transcript scroll
and focuses the shield button. The running turn and pending approval cards
retain their state while the manager is open.

The registry supplies the list. The manager can show it while the laptop is
offline, using tool metadata from Settings and the built-in tool registry.
An MCP registration has a parent row with the selected tools indented below.
Built-in tools appear in a separate section. Each eligible row has three
radio choices:

- **Prompt** asks before an invocation.
- **Allow for session** allows the current conversation, including later
  turns and reopening it after a restart.
- **Always allow** allows future conversations on this installation and
  database until the user changes the policy or its scope changes.

The radio selection shows the effective policy. An inherited value is
labeled **From service**. A child with an explicit rule can use **Use service
default** to remove the override. A service row with child overrides shows
how many exceptions it has, so changing the parent does not conceal them.
Show unavailable tools as unavailable even when they have saved permissions.

A built-in read that runs without approval displays **No approval required**.
A built-in financial mutation displays **Prompt** and explains that it uses
the existing exact-change review. This design gives automatic approval
choices to external MCP tools. It keeps the existing approval contracts for
the app's financial writes and read-only analysis. The list makes that
distinction visible.

Keep the existing one-call prompt for a pending request. Changing a policy
in the manager affects subsequent calls at the next dispatch check. A call
already waiting for an approval keeps its reviewed arguments and its own
decision. Put a shortcut to **Tool approvals** on an MCP prompt.

Use the backend's effective state from #0486. Show when a policy change
removes an existing durable allow, and preview the inherited policy when
clearing a child override. For example, **Always allow** on the dedicated
Playwright service with **Prompt** on `browser_click` shows clicks as an
exception. Explain the scope of a standing allow at setup, including that it
covers later calls with different arguments. Show whether an automatic call
used a tool rule or inherited a service rule.

## What would close this

- The shield opens the manager above the transcript. The list shows service
  parents, indented tools, effective modes, inherited values, and explicit
  exceptions. It is keyboard-operable and can close without losing the
  current conversation or composer draft.
- An eligible user can set or revoke each mode before the first call, and sees
  the correct effective policy in a fresh chat or after reopening one. A tool
  set to Prompt still asks under an allowed service.
- Policy changes appear in history and a queued one-call review remains
  actionable. ReadOnly users cannot grant authority. Built-in financial reviews
  still show the exact change and require their existing confirmation.

## Outcome

The composer shield exposes effective policies, child exceptions, availability and policy history. The chat panel tests cover preserving the transcript draft and pending call review while the manager is open.
