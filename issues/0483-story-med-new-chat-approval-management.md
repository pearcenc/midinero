# 0483 — Manage tool approvals from the chat composer

**Found:** The user wants to inspect and set tool permissions before the
agent needs them, including permissions that carry into future chats.

**Affects:** [Chat panel](../frontend/src/components/ChatPanel.vue),
[chat approval broker](../backend/app/chat_grant.py), and
[external MCP tools](../docs/ai-chat.md#external-mcp-services-for-chat).

## What happens

Chat currently asks at the point of an external MCP call. Single-call,
single-tool, and service-wide approvals are accessible from the prompt.
The conversation has no place to review all policies or choose a default
for future chats.

## Why it matters

The user can set up the tools they intend to use before starting a task,
see exactly what is covered, and change a broad permission without waiting
for a tool call. A recurring Playwright workflow can reuse a permission in a
new conversation on the same installation and books.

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

## Policy resolution

Match an external tool by the registration ID, configuration revision, and
the original MCP tool name. Evaluate policy before sending the call, after
the existing role, Data access, service enabled, and selected-tool checks.
Use exact-tool rules first, then the registration's group default. At the
same level, a rule for the current conversation takes precedence over the
durable rule. No matching rule means **Prompt**.

For example, **Always allow** on Laptop Playwright and **Prompt** on
`browser_click` lets snapshots proceed in future conversations while clicks
still ask. Switching the service to **Prompt** keeps explicitly allowed child
tools visible as exceptions. Service defaults cover only the selected tools
for the registration revision the user reviewed. A change to the endpoint,
transport, or selected tools invalidates old policies. Newly discovered
tools acquire no permission by discovery alone.

Selecting **Always allow** saves a durable rule and removes the current
conversation's redundant override. Selecting **Allow for session** replaces
a direct durable allow on that row with a current-conversation allow. The UI
shows when this will remove an existing always-allow permission. Selecting
**Prompt** revokes direct allows at that row and saves a prompt rule, so a
child can explicitly require approval even when the parent allows it.
**Use service default** clears the child rule and shows what it inherits
before the change is saved. Policy changes are applied by the server and
the UI uses the returned effective state.

## Storage and history

Use one approval policy store in the local SQLite database so changing a
rule and recording the change are one transaction. An approval row contains
its registration and optional tool name, registration revision, mode,
optional conversation ID, and installation and database binding. Rows with
no conversation ID supply the durable defaults. Keep an installation ID in
the app-wide settings file beside the registry, and use it with the local
database file identity to bind executable approval state to this installation's
copy of the books. Opening a copy or restoring an older database must not
reactivate an approval.

The live chat may cache its resolved policies for display, but reloads them
from the store on reopening the conversation. Check the current policy
at dispatch so changing a policy in one client also takes effect in a
running turn elsewhere. Clear session grants when Data access is turned off
or when the conversation is archived. Turning Data access off gates all
tools in that conversation, including those with a durable rule.

Record each change as a structured operational event in the conversation's
history, with the tool or service, prior and new modes, time, and source.
Keep history separate from executable policy so replaying or viewing it
cannot restore a revoked grant. Include the policy source on each
automatically approved tool call using the existing tool audit. History
and audit do not need browser arguments, credentials, or file contents
for these policy events.

## What would close this

- The shield opens the manager above the transcript. The list shows service
  parents, indented tools, effective modes, inherited values, and explicit
  exceptions. It is keyboard-operable and can close without losing the
  current conversation or composer draft.
- Tool and group rules resolve as specified. A tool set to Prompt still asks
  under an allowed service. Changing a service's selected tool set does not
  grant approval to an added tool.
- Session rules survive a backend restart for that conversation and apply in
  no other conversation. Durable rules apply in a new conversation on the
  same installation and database. Revoke, Data access off, archive, and
  database copy or restore behave as specified. A policy change is visible
  in history and affects subsequent dispatches.
- ReadOnly users cannot grant authority. An automatic call identifies its
  approval source in the audit. Built-in financial reviews still show the
  exact change and require their existing confirmation.
