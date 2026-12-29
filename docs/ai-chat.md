# AI Chat (feature #0044)

The `/chat` page lets the user hold a text-only conversation with an AI agent,
powered by **Pydantic AI** against the provider and model the user's **Codex
profile** names (`~/.codex`, #0326),
with backend session/message persistence, **optional** per-session **web
search** (the Codex provider's hosted search, #0329), and **optional** per-session **data access** (allowlisted
financial-data tools).

> **The security invariant is the point of this feature.** The agent is
> **tool-free by default** — no model-invocable tools or capabilities (no
> exec/shell/file reach). **Data access** (`tools_enabled`) adds allowlisted
> built-in data tools. Admin turns can also use individually selected tools from
> registered MCP services, subject to one-call reviews and saved tool policies.
>
> **Web search is the provider's, and the model chooses it.** When a session
> enables `search_enabled`, the data-capable agent is given the Codex provider's
> hosted `web_search` tool (`app/web_search.py`, #0329) and the **model
> decides** whether to search and with what query. The provider runs the search
> and returns its results inside the model's own response; the backend calls no
> search service and holds no key. It bounds the searches per turn, treats the
> results as **data, not instructions**, and reads every search the provider
> made back into the tool audit as a read. A search never writes and never
> requires approval.

## Container MCP (#0480)

Committed MCP mutations appear automatically in open Midinero UIs through
the [live update feed](architecture.md#live-updates-across-clients-0480).
Browser chat and MCP keep their own transports and session ownership.

The container route `/mcp` uses the official Python MCP SDK's stateful
Streamable HTTP transport for protocol revision `2025-11-25`. It calls the same
allowlisted functions, with the same Pydantic AI parameter schemas and validators,
repositories, safety gates, audits and sandbox as the chat agent. It reads the
effective sandbox and checks both the per-file SQL toggle and reporting
availability when listing or invoking tools. The MCP server invokes these tools
directly, including against a deployment with no configured language model.

Each MCP protocol session owns its reports, audit rows and sandbox workspace.
A call can publish a forecast export and later calls in that session can analyze
it. Reconnecting with a new MCP session starts an empty workspace. Pyodide
files are removed on normal session teardown, including idle expiry, and Pyvisor
uses its own `mcp-<uuid>` session lease. The server holds up to 16 sessions per
credential generation and expires idle sessions after 30 minutes. Rotation
ends the old SDK manager's lifespan, which terminates its sessions and streams.
The next authenticated request starts a fresh manager with all slots available. Tool audits and reviewed report revisions
remain in the database. The [database guide](database.md) describes their ownership.

The catalog omits `view_image` and `open_import`, which require browser chat
uploads and client context. A provider runs hosted web search as part of a
configured Midinero chat model request. MCP clients use their own search
capabilities. Report tools support editing, reading and static review in MCP.
Their results report `not_rendered` because there is no browser render feedback.
MCP has no access to ordinary chat messages, ordinary chat reports or uploads.

A valid MCP bearer grants tools even if the browser's anonymous role is ReadOnly.
The bearer is issued from container Settings (#0481). The SDK binds each
session to the current credential generation and effective role. Rotation
requires clients to initialize new sessions. A tool call waiting on its
session's call lock rechecks the generation before entering the tool runtime.
A proxy-asserted ReadOnly requester only receives read, report and sandbox tools.
The SDK binds a session to the effective tool permission on every HTTP request,
including elicitation replies. The bearer has no effect on the browser role.

Bearer and Origin checks run before the settings snapshot is loaded.

A protected write still goes through deterministic safety and domain
prevalidation and produces the structured approval proposal. MCP sends the
proposal's description and changes, plus the submitted arguments, in a standard
form elicitation request related to that tool call. The form accepts or declines
the entire proposal, including every target in a label batch. It has no editable
write parameters. Accept resolves the call's broker and allows the shared write
handler to proceed. Recurring enter and skip bind the pending occurrence IDs and
reviewed state. Ledger edits preview both legs of a linked transfer, and deletion also
shows reconciliation effects, including account-wide recomputation of derived
proposals when a payment is reopened. MCP also rechecks available before/after
previews for other tools, including label batches. These reviews are checked
again in the write transaction. A change
since review requires a new confirmation. In the same locked transaction, MCP
checks that the credential generation still matches the one that started the
call. Rotation that commits first prevents the pending write.
MCP commits a successful write and
its audit outcome in the same SQLite transaction. Decline, cancel, a malformed
reply, or a two-minute timeout
leaves the books untouched and records an audit outcome. A client without form
elicitation gets an error explaining the requirement and keeps read access.
Midinero relies on the trusted client's report of confirmation. The protocol
response provides no independent proof of human interaction.

See the [operator setup](../README.md#container-mcp-server-0480) and the
[MCP form elicitation specification](https://modelcontextprotocol.io/specification/2025-11-25/client/elicitation).

## External MCP services for chat

Admins manage outbound connections in **Settings → Chat MCP**. Each service
has a name, an HTTP or HTTPS endpoint, a transport (Streamable HTTP or legacy
SSE), an enabled flag, and explicitly selected tool names. **Discover tools**
checks the connection and lists compatible tools. Services start disabled and
live in the app-wide `chat_mcp_services` setting. The midinero backend connects
to the endpoint, which can be on a private network such as Tailscale.
Registration accepts URL transports and relies on the deployment for network
access control.

An Admin turn with Data access uses one MCP session per available service.
Pydantic AI receives only the selected tools, with names prefixed by the
service ID to avoid collisions. An unavailable service contributes no tools.
The composer’s **Tool approvals** manager shows registered services, selected
tools and effective rules. It uses saved registration metadata and the last
observed catalog, so it opens even when a service is offline. A service with no
current catalog observation shows availability as unchecked. The manager offers
**Prompt**, **Allow for session**, and **Always allow** for each built-in tool
in Admin chats as well. Built-in financial writes default to **Prompt**.
Other built-in calls default to **Always allow**. Choosing **Prompt** for one
of those tools asks before the call. Import commit has its own review.

An exact tool rule overrides the service default. At either level, a rule for
the current chat overrides a durable rule. MCP tools default to **Prompt**.
A direct **Prompt** remains an exception under an allowed service. **Allow for
session** survives reopening that conversation and removes any direct durable
allow for that row. **Always allow** applies to new chats on the enrolled
installation and database and clears the current chat’s direct override.
**Use service default** removes both direct rules on a tool. Editing the parent
preserves child rules, and the manager shows their count. Changes and structured
history commit together. Standing allows cover later calls with different
arguments.

An MCP card shows the pending endpoint, original tool name, and arguments.
**Approve once** accepts this call. Its **Allow for this chat** choices save a
tool or service session rule and accept the pending call. The card links to the
manager. Editing a policy in the manager leaves the pending call awaiting its
own decision. The dispatcher checks the current Admin turn, Data access,
registration revision and selected tool before calling the connected service,
including after a pending decision. A policy change takes effect at the next
dispatch check. External calls record the dispatched service ID, registration
revision and original tool name. Automatic calls also record the applied policy
ID, tool or service source and scope. External call arguments are kept out of
durable audit rows.

A built-in write under a standing allow still runs the safety gate, argument
validation and any configured safety judge. The write transaction checks the
current rule and Data access and records the applied policy in its audit.
An allowed batch applies all proposed rows. Prompted batches retain their
per-row selection. These rules apply to the app's Admin chat tool calls.

A service edit invalidates approval for the previous registration revision.
Disabling Data access or archiving a chat clears its session rules and pending
MCP reviews. The [database and installation binding](database.md#chat-tool-policies-and-captured-attachments)
keeps a copied or restored file from inheriting authority. A tool result
with `isError` includes a safe diagnostic so chat can check the current
service state within the same turn. The audit records a fixed error code.
Chat inspects what happened before attempting a corrected action. A lost
tool reply ends the turn and asks the user to check the remote outcome.

### Reviewed MCP file attachments (#0482)

**Allow files from this service to be attached after approval** enables handoff
for a trusted Streamable HTTP service that replies to requests with uncompressed
JSON. The service returns up to three distinct MCP `resource_link` blocks in
the successful tool result that produced the files. Each link names a completed
file and contains an opaque URI the same MCP session can read. It may include
the byte count as `size` and a hex SHA-256 digest in `_meta.sha256`. Services
keep the offered file available on that session during the review. Midinero
uses the links in the tool result as its candidate list.

A service can include `_meta["midinero.app/handoff"].modelText` in the tool
result for bounded, model-safe status or observations. It must exclude private
data, credentials, filenames and resource handles from that text. Returning
`requiresUserAction: true` in the same metadata pauses the turn for the user
to act in the service, including when the tool result sets `isError`. For
other tool errors, the agent receives the safe diagnostic and any supplied
`modelText` observation. A service can set `errorCategory` to
`stale_reference`, `invalid_option`, `invalid_arguments`, or `timeout`.
Midinero can also recognize those errors from a bounded sample of raw error
text and reports only the matched category's fixed description. Raw error text
stays out of model responses and the audit. A browser service owns any capture,
tab tracking and sanitization before producing its result.

The approval card presents the originating service, cleaned filename, size if
known and chat destination. **Attach and review** approves one candidate for
the initiating chat and turn. The app checks the approval and registration,
then sends the opaque URI to `resources/read` on the initiating MCP session.
It accepts one binary resource with a matching URI, a 4 MiB wire reply budget
and a decoded size at most the smaller of 2 MiB and the upload limit.
Advertised size and digest must agree with the decoded bytes when supplied.
Midinero computes the local hash and content type through the ordinary upload
path. The file review lasts up to five minutes. Retrying the same approved
selection resolves to the original attachment.

A successful transfer binds the file to the initiating user message.
Recognized OFX/QFX attachments open the existing Import preview. Transaction
import requires its own confirmation. Other files appear as ordinary chat
attachments. Previously configured Playwright handoff registrations are
disabled on read and retain the reviewed-file setting. Before re-enabling
one, use a service that implements this result contract.

Other outbound MCP registrations can relay bounded text or structured results
as untrusted model input. Register only services whose selected tools and
outputs are suitable for the configured model under the PII boundary.

## Layering

```
frontend                                backend
ChatPanel.vue ── /api/chat/*  ──►  app/api/chat.py         (SSE stream + CRUD + grants)
  stores/chat.ts                     app/chat_service.py     (run_agent_response,
  api/chat.ts (SSE reader)                                    reviewed-label writes)
  ChatSubTurnBubble.vue              app/agent.py            (build_agent, guard, persona)
  ChatHistoryView.vue
Native MCP client ── /mcp ────►  app/mcp_server.py       (container only)
External MCP services ◄────────── app/chat_mcp.py         (outbound chat tools)
                                     app/chat_policies.py    (standing rules and audit)
                                     app/chat_mcp_attachments.py (reviewed file transfer)
                                     app/playbook_recall.py  (scoped procedure lookup)
                                     app/agent_tools.py      (data tools)
                                     app/tool_safety.py      (pure safety gate)
                                     app/safety_judge.py     (optional LLM judge)
                                     app/llm.py              (the one model seam)
                                     app/codex_profile.py    (provider from ~/.codex)
                                     app/chat_grant.py       (in-process approvals,
                                                              structured WriteDenied)
                                     app/tool_runtime.py     (tool deps + outbox/audit
                                                              + read index / publication state)
                                     app/web_search.py       (hosted search: attach,
                                                              bound, audit)
                                     app/model_catalog.py    (the provider's model list)
                                     app/sql_query.py        (agent SQL pool + validator)
                                     app/memory.py           (retained memory mechanics)
                                     app/sandbox.py          (backend choice + one
                                                              Sandbox interface)
                                     app/sandbox_hosts.py    (local Pyodide hosts:
                                                              Electron, Deno)
                                     app/pyvisor_client.py + app/sandbox_inputs.py
                                     app/forecast_service.py (shared forecast)
                                     app/repositories.py + app/models.py
                                     (chat_sessions, chat_turns, chat_messages,
                                      chat_tool_calls, memories, application_settings)
```

![Chat AI — component view](assets/chat-components.svg)

> Source: [`assets/chat-components.d2`](assets/chat-components.d2) ·
> Render: [`assets/chat-components.svg`](assets/chat-components.svg)

- **Agent** — `app/agent.py::build_agent(tools_enabled=False, search_enabled=False,
  compute_enabled=False, query_financial_data_enabled=True,
  *, role="chat", write_tools_enabled=True, sandbox_backend=None)` returns a
  Pydantic AI agent.
  With `tools_enabled=False` it registers **zero** tools (the tool-free agent).
  With `tools_enabled=True` it registers the allowlisted data tools and the
  data-tools persona; `search_enabled` attaches the provider's hosted search
  (`HostedWebSearch`, not a function tool; omitted on a Chat Completions
  provider, which has none), `sandbox_backend` — the turn's effective
  sandbox, `pyodide` or `pyvisor` and never off (#0419; see
  [The sandbox: one backend at a time](#the-sandbox-one-backend-at-a-time-0397))
  — decides the sandbox toolbox and the sandbox prompt text (`compute_enabled=True`
  is its older spelling for `pyvisor`), and the application setting decides whether
  `query_financial_data` is registered.
  Ordinary questions, including aggregate comparisons and forecasts, use the
  general data-tool build. There is
  no keyword routing to reduced SQL or forecast builds (#0248). SQL guidance
  stays with `query_financial_data`. Every data build registers
  `read_forecast` and `list_recurring`, whose exports go to the workspace.
  Account scope is discovered through the ordinary read tools rather
  than a mode-specific account inventory injected into the prompt.
  There is no per-turn cap on SQL queries; SQL statement bounds,
  read caching, role and approval gates, hosted-search budgets, and chat
  liveness limits apply. Tagging also uses the general tool build (#0347).
  Data builds pin `model_settings={"parallel_tool_calls": False, "temperature": 0}`
  so tool sequencing and category decisions are deterministic. The build fails
  closed (`no_forbidden_tools`) if any built-in function tool is outside
  `DATA_TOOL_ALLOWLIST`, and returns `None` (→ 503) when the Codex profile
  supplies no usable provider, model or credential. `chat` is the only model
  route.
- **Search** — `app/web_search.py::HostedWebSearch` is a pydantic-ai capability
  whose native tool is decided **per model request**: `{"type": "web_search",
  "external_web_access": <web_search_live>}`, the shape Codex sends, until the
  turn has made `web_search_max_uses` searches (`ChatDataRuntime.web_search_calls`),
  after which requests carry no search tool. That bound is the app's and acts
  **between** requests only: pydantic-ai sends no `max_uses` to an OpenAI
  provider, and the ChatGPT backend rejects the Responses `max_tool_calls`
  field (HTTP 400), so within one response the provider decides — a live turn
  with a bound of 1 ran five calls (two searches, two page opens, one
  find-in-page) in its single response. Only `search` steps count toward
  the turn and classification bounds. `open_page` and `find_in_page` count
  separately as `ChatDataRuntime.web_page_reads` and are not bounded. Every
  step is audited. `after_model_request` reads each `web_search_call` in the
  response — the query (or the page opened), the domains, the status — into a
  `chat_tool_calls` row (`kind="search"` or `kind="page_read"`, `succeeded`
  or `failed`) and a
  `tool`/`tool_result` frame pair, so the audit records every
  search. Responses requests include `web_search_call.action.sources`, and
  search audit rows retain the source domains. The results reach the model inside its own response, never through
  the app, and are treated as untrusted data; the persona asks the model to
  cite their sources. Responses models also retain raw `url_citation` annotations
  (#0335). The final answer's spans, URLs and titles are stored in
  `chat_messages.web_citations` and sent in the `done` frame; the chat panel
  renders a deduplicated sources list using the DOMPurify URL boundary
  and escaped titles. `run_agent_response` never searches or injects.
  **Unavailable is explicit**: a provider on the Chat Completions wire API has
  no hosted search, so `web_search.unavailable_reason()` names it, every chat
  session reports `search_available: false` with that reason, the chat page
  disables the toggle and shows it, the System tab reports it, and the agent is
  built without search — a turn never fails because search was requested.
  **The provider issues each query**, so the backend never sees it before it
  goes out. The "never send PII through web search" rule therefore rests on the
  agent contract (the data persona states what a query may and may not carry)
  and on the model only ever receiving what the app sends it.
- **Data tools** — `app/agent_tools.py` registers, from `DATA_TOOL_ALLOWLIST`:
  - *reads* — `list_accounts`, `get_account`, `query_financial_data` and
    `list_recurring`, `read_forecast`, `read_budget`, and `list_labels`
    (web search is the provider's hosted tool, above, not a function tool);
  - *gated writes* — `create/update/delete_ledger_entry`,
    `create/update_recurring`, `enter_recurring`, `skip_recurring`,
    `set_occurrence_amounts`, `soft_delete_recurring`, `create_payee`, `create_label`, `delete_label`,
    `create_labels`,
    `set_labels_batch`;
  - *sandbox* — `sandbox_capabilities`, `list_dir`, `read_file`, `write_file`,
    and the backend's run tool: `run_bash_cmd` under `pyvisor`, `run_python`
    under `pyodide` (autonomous, audited as reads).
  - *import handoff* — `open_import(path)` (#0417), opens the reviewed Import
    page on an uploaded statement and commits nothing; omitted from the
    ReadOnly build;
  - *image input* — `view_image(path, reason)` (#0416), registered only when
    the chat model accepts images. Support comes from the model list's `input_modalities`
    (`app/model_catalog.py::accepts_images`); a model the list does not name,
    or a list that cannot be read, counts as no. Without it neither the tool
    nor its prompt line exists, and the prompt tells the agent to say it
    cannot see images. The tool reads the backend's copy of an upload
    (`ChatDataRuntime.uploads_dir`), so it needs no compute host and works on
    Pyvisor. `path` must name a file directly under `/workspace/uploads`, its
    sniffed type must be PNG, JPEG, WebP or GIF, and a file over 20 MB is
    refused with a message, never resized. `reason` is required (at most 300
    characters): it is written to the tool audit with the path and shown in
    the activity trail. The image goes back to the model as binary content in
    the tool result, so it enters the context only when the agent asks.

  Reads are bounded, run automatically by default, and **never include account identifiers**.
  Hosted web search runs at the configured model provider; sandbox tools make
  bounded calls to the active sandbox backend. `query_financial_data` opens a separate read-only
  SQLite connection to the same application file, restricted by the reporting
  authorizer (see
  [Read-only SQL analysis](#read-only-sql-analysis-feature-0114)).
  Writes are gated: the pure `app/tool_safety.py` gate runs first (100%
  unit-tested), an optional isolated safety judge (`app/safety_judge.py`,
  structured proposal only) runs second. The write then uses a standing allow
  or waits for approval through an `approval_request`. Hosted web search runs
  under the session's search toggle.
- **Authoritative financial semantics** — account balances, signed amounts,
  transfer pairing, recurring projections, forecasts, and aggregates returned
  by domain tools are the application source of truth. Sandbox code may
  transform or summarize returned rows, but never recreate those rules.
  Annualization is one of those rules: a per-period or annual figure for a
  recurring item is `agent_reporting_forecast`'s dated occurrences summed
  over a stated span, never a frequency or `frequency_label` expanded into an
  amount, in SQL or in the sandbox. `agent_reporting_forecast` carries no label
  column; a **positive** `item_id` joins the curated recurring-items relation's
  `recurring_item_id` to obtain its scalar `label_id`. A negative id is a projected
  ledger entry or card payment, not a recurring series. The SQL tool contract
  states this distinction; a frequency label is never an annualization rule.
- **Published input files are aggregated, not read** — `list_recurring`,
  `read_forecast`, and the bounded ledger export publish their rows
  as JSONL under `/workspace/inputs` (`app/sandbox_inputs.py`) and return only
  counts plus the path. The rows are then aggregated by the sandbox's run tool
  (`run_bash_cmd` or `run_python`) and only the aggregate comes back. `read_file`
  on such a path is a **schema preview**: it returns at most
  `MAX_INPUT_PREVIEW_LINES` (20) lines from line 1, reports no `next_line`, and
  refuses a later `start_line` or a larger `line_limit` with guidance naming the
  run tool. The ordinary
  10,000-line `read_file` range applies to every other path. The bound keeps
  exported rows out of the model's context, where every paged line would be
  billed again on each later model call in the loop (#0233).
- **`read_forecast` is bounded at the tool** — `record_types` selects
  `transaction`, `daily_balance`, or both (default both), and the result reports
  `row_counts` per record type beside the total. `daily_balance` is one row per
  in-scope account per day, so a twelve-month span over six accounts is ~2,200
  rows before any transaction row; an export over `MAX_FORECAST_EXPORT_ROWS`
  (2,000) fails **without publishing**, reporting those per-type counts and
  naming its remedies — narrow the span, pass `account_ids`, or ask for
  `record_types=["transaction"]`. A categorised-spending question is
  `query_financial_data` plus `list_recurring`, not a year of projected
  balances.
- **Complete analysis scope** — before analyzing rows, the agent defines the
  requested account/date/filter scope and requests the corresponding complete
  input. Agent collection reads never expose cursors or pages; a
  scope that exceeds a backend bound fails clearly and must be narrowed.
- **Model-visible tool contracts** — every registered tool exposes parameter
  descriptions and a stable return contract in its registered schema. Money
  values are exact decimal strings; the ledger/search contracts include their
  cursors and whole-scope aggregates; mutation contracts state their approval,
  executed-change, and no-op outcomes.
- **Service** — `app/chat_service.py::run_agent_response(session, history,
  user_text, runtime, *, deps=None)` is **the faked seam in tests**: a
  `ChatRuntime` injects `agent_factory` (takes both `tools_enabled` and
  `search_enabled`). `deps` is the `ChatDataRuntime` handed to registered tools
  as `RunContext.deps`, carrying `search_enabled` and the turn's
  `web_search_calls` count, audited read index and sandbox publication state. It streams the reply as
  `token` / `done` / `error` events.
- **API** — `app/api/chat.py` serves session CRUD + message/turn lists + the
  `POST /sessions/{id}/messages` SSE stream. The message body is
  `{content, upload_ids}` (#0414): text may be empty when `upload_ids` names at
  least one upload, each id must be an unsent upload of the same session
  (otherwise 422), and the uploads are stored with the user turn
  (`chat_uploads.message_id`), so history returns each user message's
  `uploads` and the chat shows them as chips on the sent message. The chat
  panel attaches by drag and drop or a paperclip picker, uploads each file on
  its own so each chip has its own status (uploading, ready, or refused with
  the server's message), and removes an unsent upload with
  `DELETE …/uploads/{id}`. `event_stream` runs the agent as a
  background task and is the **single consumer** of a shared outbox, so a write
  tool suspended awaiting approval still has its `approval_request` delivered
  (no deadlock). The two grant endpoints
  (`POST /grants/{id}/approved` / `/denied`) resolve the in-process grant so the
  stream resumes with a `tool_result`. External MCP call frames include the
  optional `mcp_service`, `mcp_tool` and `mcp_session_id` fields. Admin
  `GET` and `PUT /sessions/{session_id}/tool-policies` read and change policies.
  File reviews use `approval_kind: "attachment"` with opaque `selectionIds`
  and the initiating turn. The approval body supplies one `selection_ids`
  value plus `chat_session_id` and `chat_turn_id`.
  `set_labels_batch` approval frames additionally carry one opaque, grant-bound
  selection token per logical target row. All rows start selected; approval
  accepts a non-empty token list, resolves it against that pending grant, and
  rejects unknown or duplicate tokens. The browser never submits tag or target
  identifiers. Operations for the same target (including replacement add/remove
  pairs) share one token and execute atomically. Other writes remain all-or-nothing.
  Every accepted message first claims the session's sole durable active
  `chat_turns` row. Messages, tool audits, and grants carry that turn identity;
  concurrent sends receive 409. Terminal state is inspectable at
  `GET /sessions/{id}/turns`, and startup recovery fails orphaned active turns
  and cancels their pending audit rows before accepting traffic. A live turn
  also has a process-local controller: `POST
  /sessions/{session_id}/turns/{turn_id}/cancel` verifies durable ownership,
  marks the turn `cancelled` with `user_cancelled`, invalidates its grants and
  pending audits, and cancels the provider task. Repeated cancellation is
  idempotent. A database row lock shared by cancellation and approved writes
  prevents a write from starting after cancellation becomes durable.

### Liveness, cancellation, and SSE progress

The model-call and turn budgets are separate **stored settings**, editable on
the Settings page's Advanced tab (#0197). They are read **once** when a turn starts and
captured on its controller, so a change applies to the next turn started and
never moves the deadline of a turn already in flight:

- `chat_model_read_timeout_seconds` (default 120 seconds) bounds each
  OpenAI-compatible provider request;
- `chat_model_idle_timeout_seconds` (default 180 seconds) bounds silent model
  progress and resets when streamed model text or tool progress arrives;
- `chat_turn_timeout_seconds` (default 1,800 seconds) bounds the complete turn,
  including tool calls, approvals, retries, and the answer; and
- `chat_model_retries` defaults to 0. If enabled, retries remain inside the
  whole-turn deadline rather than creating an unbounded wait.

`chat_sse_heartbeat_seconds` (default 15) sits on the same tab. The server
enforces every one of these bounds — the four durations strictly positive, the
retry count non-negative — and rejects a violation with a 4xx naming the field.
The provider, its base URL and its credential are not on that tab: they come
from the active model source (*Config & degradation*, below).

While a turn is alive, the SSE stream emits `turn_started` once and periodic
`heartbeat` frames with the durable turn id and elapsed seconds, including while
the provider is silent. This lets the UI show that the connection is alive and
offer Stop. A `done` or `error` frame ends client event delivery; the request
still awaits durable turn cleanup, but no heartbeat follows that terminal frame.
A model-idle or whole-turn deadline emits a recoverable `error`
frame, persists a terminal `failed` turn, and never creates an assistant
message. Explicit Stop uses the same cleanup path with terminal status
`cancelled`; the frontend calls the cancel endpoint before closing its reader.

### Provider interruption recovery (#0341)

A connection/stream transport failure or provider HTTP 429/5xx after completed
work saves a bounded result without another model call or any tool replay.
The answer begins
with an interruption notice stating that the requested task may be incomplete.
It includes immutable approved write outcomes, the writes that did not execute,
and successful cached reads with their exact scope. Failed or incomplete read
payloads and unfinished model text, including intermediate "Working" text, are
excluded so no model prose can contradict a recorded write outcome. Results are
rendered as literal data within a 24,000-character evidence budget; truncation
and omission are explicit. Successful writes already clear the read cache, so
recovery cannot present a pre-write read as the current state.

The normal `done` persistence path stores the answer, marks the response's turn
completed, and retains `recovery: {error_code:"provider_interrupted",
exception_type,status_code}` in its SSE frame. A `provider_failure` activity
entry stores the same metadata; the UI labels it **Provider interrupted** both
live and after reload, and conversation history says the task may be incomplete.
This is completion of an explicitly partial response, not proof the user's task
finished. The failed request counts toward the turn's request budget.

With no completed evidence, the turn ends on the terminal `error` path, as do
invalid credentials/configuration, application errors, explicit cancellation,
idle expiry and the whole-turn deadline. Recovery does not change configured
SDK retries or any time/request limit.

## Data tools

Tools are **allowlisted only** — the model can call nothing else:

- `DATA_TOOL_ALLOWLIST` (`app/agent_tools.py`) defines the built-in tools.
  External MCP uses individual tool selections.
  `no_forbidden_tools(agent)` (`app/agent.py`) rejects any built-in
  allowlist-violating registration at build time and the build **fails closed**.
- Every invocation is audited in `chat_tool_calls` (tool, args, kind read|write,
  safety verdict, human decision, `executed` flag). Reads are audited as
  `kind='read'`, `executed=false`. Built-in writes set `executed=true` after
  commit. External calls set it when the remote service reports success.
  Selective tag approvals also persist the backend-resolved
  selected and deselected operations separately from the immutable model arguments.
- `app/tool_safety.py::assess_write` enforces hard invariants before any
  approval: unknown tool → block; amount must be a positive `Decimal` within
  `MAX_AMOUNT`; recurring must be `bill`/`deposit` on a bank account with a known
  cadence; a transfer needs a distinct To account; destructive ops are flagged
  `requires_care`. Tool wrappers additionally pre-validate against the DB (e.g.
  the recurring target account is a bank, the entry/series exists) before
  surfacing an approval request. DB-dependent and pure-gate refusals **never**
  reach approval or execution.

### Role-gated tool build (feature #0183)

The agent is the app's second door to the same tables — the more capable door,
since it can plan multi-step changes. Gating only the REST API would leave it
unguarded, so **the requester's role reaches the tool build**.

`build_agent(..., write_tools_enabled=...)` is threaded from
`app/api/chat.py::send_message` (which reads the identity resolved at the request
boundary) through `ChatRuntime.write_tools_enabled` into
`register_data_tools`. For a **ReadOnly** requester, every tool in
`PROTECTED_WRITE_TOOL_NAMES` — which is `WRITE_TOOL_NAMES` exactly, with no
exception — is left **unregistered**, and `no_protected_write_tools(agent)` fails
the build closed if one slips through.

**Absence, not refusal, is the point.** A tool the model can see is a tool it
will plan around: it would propose a change, emit an `approval_request`, and sit
waiting for a card the user is not permitted to approve — `POST
/api/chat/grants/{id}/approved` is itself a protected write route. With the write
tools gone, the agent plans only within what it can do, and the persona adds one
instruction — say plainly that the session is read-only, then offer the read it
*can* do.

Because ReadOnly turns receive neither built-in write tools nor external MCP
tools, **a ReadOnly turn raises no approval card of any kind** and
therefore never runs the mutation safety judge. The chat panel's approval card
consequently carries no role gate. Memory tools are disabled for every role
(#0346); their write implementation stays in the protected set.
Tagging requests use the same role-gated general build as other requests; a
ReadOnly requester can research and discuss labels but has no mutation tools.

**What a ReadOnly session keeps:** every read tool, read-only SQL analysis, web
search, and the no-network sandbox toolbox (`write_file` and the run tool write into a
per-session scratch directory with no network and no reach into the database —
sandbox writes are not application writes). Chat sessions, messages, tool audits,
and other operational persistence continue normally; the audit `kind` is not the
authorization boundary.

The approval endpoint closes the financial path from the other end: even a grant
left pending by an Admin session cannot be approved by a ReadOnly request.

Background work that is not user-initiated — scheduled classification, an import
job already in flight — is unaffected by who is currently viewing. The role is a
property of the request that starts a turn, not of the process.

### Read-only SQL analysis (feature #0114)

Settings exposes an application-wide control for `query_financial_data`
(default on). The per-session **Data access** switch is the master
gate. A data-disabled session does not receive the tool.

`query_financial_data(sql)` accepts one SQLite `SELECT`/read-only `WITH`
statement against the curated `agent_reporting_*` relations. What keeps it safe
is three mechanisms rather than a privilege boundary — curated views, an
authorizer that fires per action *and per table*, and a read-only connection —
and [`database.md`](database.md#the-agents-reporting-surface)
is the full account of what each one stops. Lexical rejection of mutation, DDL,
stacked statements, catalog access and quoted identifiers is what gives the
model a *useful* refusal; the database is the boundary.

It enforces statement, lock, row, column, cell, response-byte, SQL-length and
concurrency bounds. An over-bound result fails and asks for
aggregation/narrowing; it is never returned as a complete partial result. Every
model-authored attempt stores its **exact statement** in `chat_tool_calls`
before validation. Reviewed label discovery instead uses backend-authored
queries and audits only its bounded mode, limit, dates, and reviewed payees.
Ordinary account/date-period analysis uses `agent_reporting_ledger_entries`; the
`agent_reporting_latest_import_*` relations are reserved for requests that
explicitly ask about the newest import, preventing unrelated scope drift after a
complete ledger read. For non-transfer spending, the documented authoritative
predicate is negative amount plus `entry_kind <> 'transfer'`; label names are
never treated as transfer status. The tool-result activity exposes only
credential-free execution duration, row count, and encoded response size.
Joined reporting views use aliases and qualified columns because names overlap.
The query contract distinguishes `statement_balance_asof` from current-balance
provenance: the current balance and stored rate have no as-of column in the
account view, so the model must state that limitation (#0343).

**Money is exact integer cents.** Every money column ends in `_cents` and holds
a whole number of them, so `sum`, subtraction and comparison are exact with no
decimal type in the database at all. `money(cents)` formats one for presentation, by integer division, never through
a float. `local_today()` is the app's date basis (bug #0190; see
[`database.md`](database.md#the-reporting-surfaces-date-basis)), so a date the
model compares against means the same day its prompt was given.

The curated relations are `agent_reporting_` + `accounts`, `heloc_snapshots`,
`ledger_entries`, `payees`, `labels`, `recurring_items`, `recurring_occurrences`,
`recurring_amount_overrides`, `import_batches`, `latest_import_entries`,
`latest_import_label_evidence`, and `forecast`. Ledger rows retain authoritative
running balances. Ledger and recurring views expose nullable `label_id` and
`label_name` scalars; `entry_ids` in import evidence is a JSON array string.
The authorizer refuses direct reads of all application tables.

**Occurrence amounts (#0322).** A bill or deposit can give individual upcoming
occurrences their own amount (`docs/architecture.md` § *Occurrence amounts*).
`agent_reporting_recurring_items.scheduled_amount_cents` is the pending
occurrence's effective amount and `next_amount_overridden` says whether it is
its own; `agent_reporting_recurring_amount_overrides` lists every upcoming
override beside its series amount; `agent_reporting_forecast` already applies
them, and `list_recurring` reports the effective next amount. The agent sets or
clears overrides with `set_occurrence_amounts`, a gated write like
`update_recurring`: `tool_safety` refuses a missing batch or a non-positive,
non-decimal or oversized amount; prevalidation runs the same
`services.validate_occurrence_edits` the `PUT
/api/recurring/{id}/occurrences` route uses (a date off the next 24, a third
decimal place) before an approval is ever shown; the approval card is a
Date / Before / After table. The [live update feed](architecture.md#live-updates-across-clients-0480)
refreshes the recurring and forecast views after the commit. Like every write tool it is absent from
the read-only build.

**Skipping an occurrence (#0451).** `skip_recurring(item_id, mode)` marks the
earliest pending occurrence (`earliest`) or every one due before today
(`overdue`) skipped. Its approval card names the series by payee and kind, and
lists each occurrence the skip resolves with its account, due date and
effective amount. `services.preview_skip` computes that list, mirroring
`services.skip_recurring` without writing. The optional `matched_entry_id`
names the ledger transaction (often a card charge) that the agent believes
already paid the occurrence. The card then shows the bill and that transaction
side by side. The argument only affects the card: the skip records no link.
`tool_safety` refuses a match combined with `overdue`, and prevalidation refuses
an entry that does not exist.

`agent_reporting_payees(payee_id, payee, recurring_item_count)` is the payee
catalog and the only source of the `payee_id` a recurring write requires. It
carries no ledger-entry count on purpose: a ledger row's payee is free text and
never links to the catalog, so such a column would read 0 for every payee. A
merchant absent from it has no catalog row yet — which is what `create_payee` is
for (#0249).

`agent_reporting_accounts` carries a **signed** `current_balance_cents` for
every kind — a credit card or a `heloc` that owes money is negative — plus the
HELOC's stored `credit_limit_cents` / `interest_rate_micros` terms and the
derived `amount_owed_cents`, `available_credit_cents` and
`utilization_millipercent`. Those three reproduce `app/heloc.py` exactly (zero
floor on amount owed, availability *not* floored at zero so an over-limit line
shows the overage, `NULL` utilization at an absent or zero limit) and are `NULL`
on every non-HELOC account; an integration test reconciles them against the
Python derivation. The model is directed to read them rather than recompute
availability. `agent_reporting_heloc_snapshots` holds figures the **lender
reported**, true only as of each row's `as_of`; `is_latest` selects the current
report, every value is independently nullable, and the agent must not derive
accrued interest, principal/interest allocation, or a payoff schedule from them.
`list_accounts` / `get_account` likewise return `credit_limit` and
`interest_rate` (null when unrecorded — never inferred), still without any
account identifier. Account/routing identifiers, source account numbers,
importer payloads, chats, audits, memories and operational tables are not
reachable at all.

Recurring transfers (#0387) are outgoing bill schedules with an explicit
`to_account_id`, exposed by `list_recurring` and the curated recurring-items
relation. `create_recurring` and `update_recurring` accept the destination;
`clear_destination` restores an ordinary bill when a payee is supplied.
Transfers omit `payee_id`; it is nullable in reads and no payee record is created.
Validation rejects same-account,
non-bank, deposit-kind and Budget Only combinations before approval and again
at execution. Approval descriptions name destination changes. `enter_recurring`
reports the scheduled destination in its approval and creates a linked ledger
transfer atomically. `read_forecast` and SQL forecast rows include both signed
legs with the same occurrence identity, projection date and opposite amounts;
account filtering can select either leg. Internal transfers do not enter Budget.
Imported schedules default to no destination until explicitly configured.

Overdue pending bills and deposits project on the application's local today
(#0385), one row per occurrence, oldest first before today's on-time rows.
`due_date` retains the original occurrence identity for display and actions;
`projection_date` controls span inclusion, daily balance effects, chart/grid
navigation and hiding. Days before today remain at the balance-as-of-today
anchor. A span excluding today excludes overdue projections. Budget Only
schedules still dismiss elapsed occurrences and never become overdue.
The API, `read_forecast` export and materialized `agent_reporting_forecast`
relation share this derivation. Filter the relation by `projection_date` for a
forecast window; daily-balance rows carry that day's date in both date columns.

**`agent_reporting_forecast` is a relation, not a second implementation.**
The projection is materialized per query from
`app/forecast_service.py::build_forecast` — the same function `read_forecast`
calls — over a fixed horizon (3,660 days forward, a year back), which the model
filters `projection_date` inside. SQL forecast rows therefore cannot drift from
the application's forecast. It returns transaction and daily-balance rows
told apart by `record_type`, with a shared `data_as_of`, and it is computed on
demand so it is never stale.

Every figure a SQL answer states is derived **in the statement** — an average, a
change, a share, a per-period amount. A per-month average in particular divides
by the months that same statement counted, never by a month count assumed from
the calendar or from today's date: computing one outside the query reconciles it
to nothing, and a twelve-month sum divided by the eight months elapsed is a wrong
number the rows themselves would have refused (#0233).

## Reviewed batch labelling

`set_labels_batch` replaces or clears the one label on each reviewed batch
target, including a single-target batch. Every batch proposal uses the selectable
approval card. Explicit label edits through ordinary ledger/recurring updates
use those tools' existing approval paths.

Label classification uses general chat and ordinary financial SQL (#0347). There is no
keyword-selected tagging mode, phase prompt, phase-only tool surface, or
persisted discovery/review/resolve state machine.

The agent discovers actual transaction scope, existing labels, and historical
evidence through `query_financial_data` and other general reads. Reviewed
suggestions and corrections stay in ordinary conversation history; if that
history does not establish exact targets, the agent must read or clarify them.
The general prompt requires follow-up edits to preserve the exact reviewed set,
resolve every target from grounded ids or reviewed row attributes, and clarify
unresolved rows before proposing a partial mutation. Batch proposal arguments
survive in the activity recap, including denied and invalid attempts (#0348).
They describe the proposal, not an executed change or proof that the ids are
valid. Missing ids require authoritative reads; validation rejection requires
lookup and repair within the current request rather than permission to retry.
No backend fingerprint binds a later conversational instruction to a prior
proposal. The user reviews the exact proposed mutation on the approval card.

`set_labels_batch` uses one approval for the submitted replacements. Each
transaction or recurring series has one selectable row showing its before/after
label; null explicitly clears it. Unknown or
duplicate selection tokens are refused. Only the approved rows execute, in one
transaction, followed by exact label verification. Denial or timeout
writes nothing and a requested-write denial stops the current turn. The
per-turn duplicate-batch guard requires a newly observed discrepancy
before a second batch. Ordinary tag edits are approval-gated too.

The reporting payee normalizer lives in the pure `app/autolabel.py` module.

![Chat turn — general tools and batch approval](assets/chat-turn-flow.svg)

> Source: [`assets/chat-turn-flow.d2`](assets/chat-turn-flow.d2) ·
> Render: [`assets/chat-turn-flow.svg`](assets/chat-turn-flow.svg)

### Permanent prompt and tool boundaries

The permanent data prompt contains only policy common to every data-capable
turn: use authoritative application facts, define and reconcile scope, preserve
exact decimal arithmetic, state uncertainty, choose the least capabilities,
represent approvals truthfully, treat supplied playbooks as task guidance, enforce the
PII boundary, and answer concisely with safe HTML. The frontend also renders
assistant Markdown tables, emphasis, lists and code (#0345), in stored
replies and streaming updates. Markdown-generated HTML and explicit HTML fences
share the DOMPurify sanitizer before rendering. It keeps only static text
structure, so no reply can load a resource (#0443); raw HTML outside a fence
stays literal, Markdown images do not fetch resources, and user input stays plain
text. The full rule is in [architecture](architecture.md).

The fixed three-part shape — the resolved scope, the accounts and the date
span, in one line, then one block presenting the result, then at most a few
lines of what that block cannot show — is **scoped to answers that present a
result** (#0234). A clarification, advice or denial answer has no result block;
it is that answer alone, in as few lines as it takes. The route to the result is
never part of any of them — not the queries run, a correction
made along the way, a budget spent, a false start, nor a second table of the
intermediate figures the result was built from — and a number the block already
shows is not restated in prose. That governs what the model writes, never what
it does: it is never a reason to run fewer tools or narrow the analysis.
The permanent prompt contains no merchant or category examples, canonical SQL shape,
tagging call sequence, or sandbox recovery recipe.

Tool descriptions are the sole model-visible contract for schemas, limits,
arguments, and validation recovery. Tagging, SQL, web-search, and optional
sandbox mechanics stay with their respective tools. All ordinary requests share
the general tool surface, subject to session toggles and role gating; there
are no phase prompts, phase flags, or alternate chat builds.

## Write approval and refusal

![Write approval and refusal flow](assets/write-approval-flow.svg)

> Source: [`assets/write-approval-flow.d2`](assets/write-approval-flow.d2) ·
> Render: [`assets/write-approval-flow.svg`](assets/write-approval-flow.svg)

Every gated write runs the same ordered path: pure `tool_safety` gate → optional
`safety_judge` (structured proposal only) → `approval_request` → human decision.
Approval commits and sets `executed=true` on the audit row; the outcome is
appended to `runtime.write_outcomes`.

**None of this path is reachable for a financial mutation in a ReadOnly session**
— the tools that would enter it are not registered (see
[*Role-gated tool build*](#role-gated-tool-build-feature-0183)), and the
approval endpoint is refused for ReadOnly, so a grant left pending by an Admin
session cannot be approved from one. Denial stays available.

A refusal is **not** uniform (#0133). `app/chat_grant.py::WriteDenied` is
structured — `tool`, `operation`, `decision`, `requested_task_mutation`,
`task_context` — and the turn's fate depends on which kind of write was refused:

- **A denied *requested* mutation ends the turn.** `WriteDenied` is raised, which
  aborts the whole `agent.run` so the model cannot go back to work re-reading
  data and proposing alternatives. `chat_service` catches it and yields
  `denied.final_answer()`, which names the exact operation and the requested
  scope: *"You denied &lt;operation&gt;, so it did not execute. I stopped without
  attempting another mutation. Requested scope: &lt;…&gt;. Tell me what you would
  like to do next."*
- **Retained optional-side-effect mechanics.** A `remember` (disabled for
  agents) the user never asked for (`explicitly_requested_memory(current_user_text)` is false) returns the
  string *"Optional side effect skipped: &lt;description&gt; was denied. Continue
  the requested task using completed work."* and the tool loop carries on. The
  user declining to store a note is not a reason to abandon the work they did ask
  for.
- **A timeout is never fatal either.** When a grant timeout is configured
  (production grants have none), expiry returns a bounded
  `"<tool> was not approved (the request timed out). No write was performed."`

Both refusal kinds still record a `chat_tool_calls` decision row with
`executed=false`, append to `runtime.write_decisions` / `runtime.unapplied_writes`,
and emit a `tool_result` frame carrying `operation` and
`requested_task_mutation` so the UI and the activity trail can tell them apart.

## Agentic memories

### Procedural playbooks (#0485)

**Settings → Playbooks** lists approved procedures in the open database.
Admins can create, compare, publish and archive revisions. Each playbook has
a stable ID and one current revision. Republishing an earlier procedure
creates a fresh revision. The server checks the base revision and archive
state before publishing. The UI shows the source chat when available, and the
revision, turn and time of an explicitly verified outcome.

A playbook contains a title, aliases, scope, bounded text steps, success
checks, conditions to pause and typed references. An account reference
identifies an application record and its creation generation. An external
tool reference identifies the service, its reviewed registration revision
and its original MCP tool name. The app resolves references at use time.
Write validation limits the allowed fields and content to 3,600 UTF-8 bytes
and rejects common forms of private or executable material. The human review
checks the exact text for private data, prior arguments, transient state and
approval decisions. The automatic drafting path derives suggestions from
successful tool identities and safe status metadata. It uses the MCP registration
recorded by the source call. Missing evidence or a changed registration requires
a fresh source run. Suggested file handoff steps require a reviewed attachment
linked to the tool call that offered it. The drafting path excludes raw
tool results, page text, conversation text, attachment contents and model
outputs.

An Admin turn with Data access looks up a procedure **before the first
model request**. The composer can select an exact playbook ID. The lookup
otherwise uses scoped titles and aliases, then conservative matching with
the local FTS5 index. It considers at most 100 active procedures and injects
one validated revision with a maximum JSON payload of 4,200 bytes. It pauses
when candidates are ambiguous or required accounts, services or tools are
unavailable. No match uses ordinary chat. The app adds a
`playbook_recalled` activity entry with the title, revision, scope and match
reason. A running turn keeps its selected revision and checks for changes
before a further tool step and before a reviewed write or attachment
transfer. Procedure content is guidance. Current roles, policies, transfer
consent and exact financial reviews determine authority.

### Reviewed learning and verification (#0489)

Use **Draft from latest task** or a direct chat request such as “Save how you
did that.” The backend proposes editable content using safe evidence from
the source turn. The chat’s playbook menu can target a specific playbook for
a repair. An incomplete or failed source task shows an unresolved check and
cannot publish. The user confirms the source outcome and asks to review
the exact draft. The server assigns a new version and review token, scoped to
the database file, source chat, source turn and base revision. The user then
accepts that version once. Stale tokens and conflicting revisions fail.
Discarding or letting a 30-minute draft expire leaves the approved playbook
untouched. The **Verify playbook outcome** action records successful use of
the recalled revision after user confirmation and a server check of the
completed turn’s outcomes.

The Settings API lives under `/api/settings/playbooks`. Chat drafts and their
review and accept actions live under the chat’s `/playbook-drafts` route.
`playbook_draft` delivers an editable proposal after an explicit chat request.
A model tool call has no path to create or publish a playbook.

### The memory store has a read API (#0203)

Legacy fact, preference and goal rows remain available through the read-safe
`GET /api/settings/memories` endpoint. It returns a bounded page with optional
origin metadata and excludes archived rows by default. The retained
`remember` and `search_memories` implementations and their index remain
separate from playbooks. No agent build registers the legacy memory tools or
automatically supplies those rows to the model. The chat-upload privacy
exception applies to the configured model only. Playbooks never receive PII
from attachments.

### Budget read (#0366)

`read_budget(start=None, end=None)` returns the exact JSON response from
`budget_service.build_budget`, also used by `GET /api/budget`. It runs through
the ordinary read audit/cache seam, without approval or sandbox publication.
Data tools must be enabled; ReadOnly and Admin builds both include it, even
without compute or read-only SQL. Its model-visible contract directs Budget
questions here rather than to overlapping tag sums or rebuilt cadence math.
It states the current-plan reference basis, inclusive span, positive-refund
inflow rule, transfer exclusion and `actual - planned` variance. Omitted bounds
resolve to the oldest ledger date and today (an empty ledger uses today).
One-time bills and deposits appear as dated `one_time` amounts, with overrides,
and never enter the recurring rate. Label rows,
household outflow/inflow totals and exceptions are shared with the API. It
has no write capability. Optional `label` selects a label id or `unlabelled`;
filtered totals preserve the original cent allocation.

Budget Only reads (#0380) expose the bill flag and normalized surviving date/count
through `list_recurring` and curated recurring views. Elapsed allowances are
not overdue debts and cannot be entered or reconciled. Forecast and Budget use
the same pure normalization before catch-up writes; read tools do not persist
lifecycle changes. Actual labelled purchases come only from the ledger.

Budget Only writes (#0381) use optional `budget_only` on the existing recurring
create/update tools. Prevalidation restricts it to bills and refuses Enter for
allowances; services repeat the guard at execution. Approval descriptions identify
the flag and elapsed dismissal effect, and the durable arguments/audit include
it. Denied create/update proposals do not dismiss history or create money records.

### Label classification writes (#0375–#0377)

The existing ledger and recurring create/update tools accept one `label_id`.
Updates may instead set `clear_label=true`; omission preserves the assignment.
Assigning and clearing together is refused. Catalog ids must come from real
catalog reads or creation results. Replacements and clearing use the same
approval, denial, audit and exact target-verification paths. Budget and reporting
read that same label; there is no separate Budget category.

## SSE event protocol

The final frame is `{type:"done", message_id, content,
web_citations:[{url,title,start_index,end_index}], recovery?}`. The optional
`recovery` metadata is described under provider interruption recovery above.
`web_citations` is empty when the final answer carries no URL citations; history reads expose the same
metadata on the stored assistant message (#0335).

Beyond `token` / `done` / `error`, data access adds:

- `{type:"tool", tool, kind:"read"|"write", status}` — activity indicator.
- `{type:"approval_request", grantId, tool, description, safety_verdict,
  requires_care?}` — surface an **Approve / Deny** card; the write does **not**
  execute until `POST /api/chat/grants/{grantId}/approved`.
- `{type:"tool_result", tool, kind, ok, approved?, decision?, error?, args?,
  operation?, requested_task_mutation?, executed?, write_outcome?}` — the
  outcome (denied/timed-out writes commit nothing). On a refused write,
  `operation` carries the human-readable description that was proposed and
  `requested_task_mutation` says whether it was the mutation the user actually
  asked for (`true`) or an optional side effect the agent volunteered (`false`);
  `executed` is always `false` there.
  A hosted search arrives as the same `tool` / `tool_result` pair with
  `tool: "web_search"`, `kind: "search"` or `kind: "page_read"`, and
  `args` the provider's action
  (`type`, `query` or `url`, `domains`), emitted once the model response that
  carried it completes.
- `{type:"subturn_start", id, title}` / `{type:"subturn_result", id, title,
  summary, text}` — one "Working" bubble: model text the agent produced before
  a tool call, with `title` `"Working"` and ids `direct-work-N` (see
  [One agent run per turn](#one-agent-run-per-turn-0052)). The text itself
  streams between the two as `{type:"token", subturn, text}`, so the UI renders
  it in the bubble rather than the final answer.
- `{type:"turn_started", turn_id}` and `{type:"heartbeat", turn_id,
  elapsed_seconds}` — durable ownership and liveness frames. Error frames may
  include `error_code` (`model_idle_timeout`, `turn_deadline_exceeded`, or
  `user_cancelled`).

## Within-turn activity trail (#0051)

Each turn's tool activity — every completed `tool_result` (tool, kind, and
outcome) — is persisted, **in order**, on the assistant message's `activity`
column (`chat_messages.activity`, a nullable JSON list) as the SSE consumer
drains the frames. Turns with no tool activity store `NULL`.

- The `chat_tool_calls` audit table is a separate,
  lower-level record of the turn's own working trail (which tools ran and how
  each resolved).
- `app/chat_service.py::render_activity` renders that trail into a delimited
  recap (framed as **data, not instructions**, as memory recall is), and
  `build_history` appends it to the assistant message so the **next** message in
  the session sees what the agent actually did — e.g. `1. read_forecast (read)
  -> ok`, `2. create_ledger_entry (write) -> ok (approved)`. A refused write
  records which kind of refusal it was: `3. set_labels_batch (write) ->
  requested mutation not approved (denied): <operation>`, or `optional side
  effect not approved (denied): <operation>` when the agent had volunteered it.
  Batch proposals also replay their exact `assignments`, including denied and
  invalid proposals, explicitly marked as proposals rather than proof of valid
  references or execution (#0348). This preserves the intended mapping for a
  later narrowed request. Audit rows are not replayed; this is the memory trail.
- Read **results** (the returned financial payloads) are not stored in ordinary
  activity entries — only the call + outcome. Provider recovery (#0341) can
  save bounded completed evidence in the answer itself; otherwise the agent
  re-queries when it needs the numbers again. Missing authoritative tag
  ids require a catalog read; reviewed targets require exact ids or a lookup
  reconciling every reviewed date, amount and description. Batch reference
  validation failures return guidance to resolve and retry within the existing
  request, without asking permission for that repair. A denial still ends the
  requested mutation until the user gives a new request. Empty membership
  lookups must be reconciled against the reviewed rows, and newest-import
  lookups use the exact batch scope rather than date-only timestamp equality.
- Exposed on `ChatMessageOut` as an optional `activity` field; on reload the
  chat store renders it as the same collapsed bubbles a live turn shows (see
  [Collapsed activity bubbles in the UI](#collapsed-activity-bubbles-in-the-ui-0053)).

## One agent run per turn (#0052)

`app/chat_service.py::run_agent_response` makes one agent run per user turn:
one `Agent.run` with the allowlisted tool loop, which may call tools many
times before it answers. There is no separate planning call and no per-step
re-prompting; the model decides its own tool sequence.

Model text that arrives in a response which also calls a function tool is
**intermediate**: it is streamed as a collapsed "Working" bubble — a
`subturn_start` frame, the text as `{type:"token", subturn, text}`, and a
`subturn_result` frame carrying a one-line `summary` (whitespace collapsed,
bounded at 160 characters) and the full `text`. Only text from the response
that ends the run goes into the `done` frame's answer. A hosted web search runs
inside the answering response, so it does not make text intermediate (#0329).
Each `subturn_result` is persisted into the turn's `activity` trail as a
`subturn` entry, which `render_activity` replays as `step: Working -> <summary>`
so the next turn sees what the agent said while working.

Before the answer is saved, `enforce_write_truth` replaces an answer that
claims nothing changed ("no changes", "already tagged", "nothing changed")
when an executed write outcome says assignments did change, and
`strip_model_scaffolding` removes leaked tool-call markers (#0234).

### Within-turn authoritative-read reuse (#0182)

`ChatDataRuntime.read_cache` maps a canonical `(tool, args)` key to a
`CachedRead` (tool, args, exact payload, reuse count), scoped to the single
logical turn. `agent_tools._read` serves a repeat of an identical read from it
instead of opening a session and marks the emitted `tool_result` frame
`reused: true`. `search_memories` is never cached because it is not
deterministic. Any executed write clears the cache, so a later read sees the
written state.

The cache lives only in the turn's in-memory `ChatDataRuntime` and is not
persisted; the cross-turn `activity` trail records the call and outcome
without the returned payload. Provider interruption recovery is the one
exception: it saves bounded completed reads from the cache in an interrupted
answer.

## Collapsed activity bubbles in the UI (#0053)

The frontend turns the turn's `tool` / `tool_result` frames and its
`subturn_start` / `subturn_result` frames into a structured `subTurns[]` list
on the **current assistant turn** — `api/chat.ts` adds the frame types to the
`ChatStreamEvent` union, and `stores/chat.ts::send` attaches them to the
assistant bubble it is streaming into (`frontend/src/stores/chat.ts`). An
activity bubble **never becomes a `chat_messages` row**: only the final answer
writes the assistant row, and the bubbles read as the agent's working trail,
never as the reply.

`ChatPanel.vue` renders each entry via `ChatSubTurnBubble.vue` — a small, muted,
bordered step card (index + title + one-line outcome) nested under the answer,
**collapsed by default**, click-to-expand to reveal the full detail. The list is
kept attached to the assistant turn across `done`, so the bubbles survive the
stream finishing. A write's outcome text (approved / denied /
timed-out) arrives in `summary` and is rendered as-is. Expanding a bubble shows
the structured detail the frame carried — a "Working" bubble's text, or a tool
call's `tool`, `kind`, and `args` pretty-printed as JSON — and a
`query_financial_data` call reports its result size in the outcome line
(`Completed (N rows)`) so an unexpectedly wide or empty read is visible without
expanding anything. Styling uses the shared
theme tokens (`--color-surface`, `--color-border`, `--color-text-muted`), so the
bubble is clearly distinct from the answer.

## Config & degradation

**The provider is the selected model source** (#0357). Every model call — the
chat agent and the safety judge — is built by `app/llm.py::build_model`, the one client seam, from
what `app/model_sources.py` resolves. The active source is Codex by default,
using `app/codex_profile.py`, or a named midinero endpoint. Nothing else constructs
a model client.

The app-wide settings file holds custom endpoint metadata and the active choice
(#0425), so no database file can point chat at its own endpoint, while
`<application directory>/provider_tokens/<id>` holds each bearer token outside
SQLite (#0358). The token-write API replaces that file atomically and returns
only whether a token is configured; read APIs report the same. All provider management
routes require Admin. A custom source uses its own chat model and effort
choice, never the stored Codex route fields (#0359).
Its base URL must use HTTPS, except literal loopback and `localhost` HTTP; user
info, query and fragment are refused, and model catalog redirects are not
followed. A missing token or model produces an explicit unavailable reason.
Switching sources takes effect on the next request, preserves inactive source
settings, and clears the model catalog cache. A custom endpoint has no verified
hosted web search, regardless of wire API. Selecting one cancels an outstanding
Codex device sign-in and stops owned-home refresh; switching back resumes it.
The ReadOnly-visible System report and model catalog identify a custom source
generically; its name and URL remain on the Admin-only management API.

- **Where it reads.** The stored `codex_home_owned` switch (#0354) selects
  `<application directory>/codex` when on, or `$CODEX_HOME` / `~/.codex` when
  off. Switching takes effect on the next request, leaves both homes intact,
  and never borrows `OPENAI_API_KEY` from the process for the owned home.
  The selected home's `config.toml` holds the active
  `profile` laid over the top-level keys; `model`, `model_reasoning_effort`,
  `model_provider` and its `[model_providers.*]` table, else the built-in
  `openai`) and `auth.json` (the credential). Both files are re-read on every
  build, so a `codex login` reaches the next turn without a restart. The
  resolver is a pure function of the two files' contents, unit-tested in
  `tests/test_codex_profile.py`.
- **API-key mode** (`OPENAI_API_KEY` in `auth.json`, or a custom provider's
  `env_key`) calls the profile's provider over the wire API it names —
  Responses for the built-in `openai`, Chat Completions for a provider table
  that names none, as Codex defaults.
- **ChatGPT mode** (`auth_mode: chatgpt`, sign-in tokens) calls the endpoint
  Codex uses, `https://chatgpt.com/backend-api/codex/responses` (from
  `chatgpt_base_url`), over the **Responses** API, with the access token as the
  bearer and the `chatgpt-account-id` header. That backend is not a published
  contract, so what it requires is adapted in one place,
  `app/llm.py::ChatGPTTransport`: system prompts move into `instructions`,
  `store` is `false`, the sampling and length parameters are dropped, and every
  request streams (`StreamOnlyResponsesModel` assembles `Agent.run`'s whole
  response from the stream). Nothing is stored server-side, so no reasoning
  item is replayed by id.
- **Owned-home refresh** (#0356) runs only while midinero owns the selected Codex
  home. The configured CLI probes `codex debug models` inside a staging copy four
  minutes before token expiry. A platform file lock serializes refreshes across
  processes, and the validated `auth.json` is atomically replaced. Failed
  probes retry while the old token remains valid; an expired or revoked sign-in
  reports a new sign-in action. The external home remains CLI-managed and is
  never written by this worker. A 401/403 from the backend surfaces an explicit
  sign-in instruction in the stream's `error` frame.

**Owned-home device sign-in** (#0355) is available only when
`codex_home_owned` is on. `GET /api/settings/codex/status` reports
`signed_out`, `pending`, `signed_in`, or `failed`, the authentication mode, a
bounded reason if needed, and a code expiry when pending. It never reports a
verification URL, device code, token, or account identity. The Admin-only
`POST /api/settings/codex/login` starts the configured CLI's
`codex login --device-auth` with fixed arguments and a minimal environment;
its response carries the verification URL, code and expiry once with
`Cache-Control: no-store`. Compatibility depends on the prompt. The supervisor
requires the OpenAI device verification URL and a one-time code in the expected
format. It rejects unrecognized output within a byte and time limit. A concurrent
start gets 409. The Admin-only
`DELETE /api/settings/codex/login` cancels a pending CLI process or signs out
the owned home. All three routes require Admin; mutation requests also get
409 when owned mode is off. Turning owned mode off cancels a pending attempt
before the setting changes. The CLI writes only the owned home's files, raw
output is never logged, and a successful sign-in clears the model catalog
cache. Starting device sign-in stops refresh before the CLI may write the
home; refresh resumes after the attempt ends. The browser polls status without
retaining the code after completion.

**The Codex chat route is an app-wide setting** (#0197). `chat` is the only
model route (`app/llm.py::Role`). `chat_model` (overrides the profile's model
for the turn), its reasoning effort `chat_reasoning_effort` (#0330), and the
hosted search's `web_search_max_uses` and `web_search_live` (#0329) all live in
the app-wide settings file (#0425). The model and effort are edited on the
Settings page's AI Models and API tab; hosted search controls are on AI
Capabilities. These route fields apply only when Codex is the active source;
each midinero-managed endpoint stores its own chat model and effort in the same
file's custom endpoint metadata (a file that names a `research` route on an
endpoint loads with that route dropped). The Codex route defaults to empty,
which uses the route's default until somebody overrides it. The defaults are
declared twice in `app/runtime_settings.py` — the `StoredSetting` registry and
the `RuntimeSettings` dataclass — and a test asserts they agree. Each is read at
the point of use, so a change reaches the next chat turn with no restart. On
the built-in `openai` provider (API key or ChatGPT sign-in) the route's default
is built in and deliberately modest, `app/llm.py::BUILT_IN_ROUTES`: chat
`gpt-6.1-sol` at `low`. On any other provider the names differ, so the default
is the Codex profile's `model` and `model_reasoning_effort`. Each half of the
route falls back on its own — a stored model with an empty effort sends the
route's default effort. Clearing the field in the UI means the default, never
an empty model name reaching the provider. A built-in default the provider stops
serving shows on the Settings page as not offered, and is replaced by editing
that constant. `app/llm.py::route_for(role)` is the one place those fall-backs
are worked out, and `build_model(role=...)` sends the route's own model and
effort; the System tab reports the effort the route actually sends.
`web_search_max_uses` is bounded server-side (1–10) regardless of what a client
sends. See
[`architecture.md`](architecture.md#configuration-what-moves-and-what-does-not)
for the split and the one-source-of-truth rule.

**The model fields are picked from what the active provider serves** (#0330,
#0359).
`GET /api/settings/models` (`app/model_catalog.py`) returns the active
`source_kind` (`codex` or `custom`), model ids, display names and supported
efforts, never the credential or account id, and
caches the list in memory for five minutes. The source follows Codex: in
ChatGPT mode, `GET <chatgpt_base_url>/codex/models?client_version=` — the
endpoint Codex refreshes `$CODEX_HOME/models_cache.json` from — keeping only the
models Codex lists to its own user (`visibility: "list"`), and falling back to
that cache file when the live call fails; in API-key mode, the provider's
`GET /models`, with the built-in `openai` provider's non-chat ids (embeddings,
audio, images, moderation) left out. A midinero-managed endpoint also uses its own
`GET /models`, with no redirect following and a free-text fallback when the
list is absent. The Settings page renders each Codex model field
as a select whose empty choice names what it resolves to, keeps a stored value
the list lacks (labelled *not offered by this provider*), and falls back to free
text with the reason when the list cannot be fetched. A save naming a model the
fetched list does not include, or an effort the route's model does not support,
is refused with a 422; with no list, any model saves. Custom endpoint route
choices are stored on that endpoint; an offered list validates them on save,
and the editor never offers an inactive source's catalog as its own.

The Admin-only token routes accept replacement and deletion and return only a
`token_configured` boolean. Changing an endpoint URL while it still has a
token is refused; the owner removes the token first, changes the URL, then
submits the credential for the new destination. This prevents a saved token
from being forwarded to an unrelated URL by a metadata edit.

- Model credentials are read from the active Codex home or a private midinero token
  file and held in memory for the call. They are never committed, logged, put
  in a tool audit, or returned by the API. The System tab
  reports mode and provider without a token value. Web search has no key of
  its own (#0329).
- No usable active source → chat creation, session updates/deletion and model
  requests return an explicit **503** identifying the missing profile/sign-in,
  key variable or model, with or without data access. Stored session/message/turn
  GETs do not build an agent and remain available under ordinary read authorization
  (#0382). Imported history and reports can therefore be inspected before sign-in;
  missing/archived sessions still return 404. The rest of the app runs.
- `search_enabled` on a provider with no hosted search → the session reports
  `search_available: false` with the reason and the turn runs without search;
  it is never a 503. A search the provider reports as failed surfaces as a
  bounded `tool_result` frame (`ok: false`) and a `failed` audit row; a model
  error during a run surfaces as a stream `error` event — never a 500 — unless
  provider interruption recovery saves completed results in an explicitly
  partial `done` response.
- Approval grants are **in-process and single-user**, with no expiry of their
  own (`GRANT_TIMEOUT_SECONDS` is `None`). A dropped SSE connection leaves a
  grant pending; the turn keeps running, so a late approval still completes the
  write. Cancellation or the turn deadline invalidates it (no write).

### The sandbox: one backend at a time (#0397)

The agent's sandbox is **always on** (#0419). It is stored as the app-wide
`sandbox_backend` setting (in the settings file, because it
depends on what is installed on this machine) as **`pyodide`** (the
default) or **`pyvisor`**, and the Settings page offers one switch, **Use
Pyvisor instead of the local sandbox**, shown only when a Pyvisor server is
configured or `pyvisor` is already stored (so it can be switched back). No setting, environment variable or API call disables the sandbox;
migration `0024` rewrites a stored `off` to `pyodide`.

- **Availability is computed, never stored** (`app/sandbox.py::availability`).
  `pyvisor` is available when `MIDINERO_PYVISOR_BASE_URL` is set; `pyodide` when
  a local host is installed (`app/sandbox_hosts.py::host_status`): the desktop
  shell's channel, or the vendored Pyodide files plus the pinned Deno.
  `PATCH /api/settings/agent-tools` refuses `off` (422) and an unconfigured
  `pyvisor` (409, with the reason); `pyodide` is always accepted. A ReadOnly
  user may change it, as with the SQL toggle. `GET` returns the choice, the
  effective backend and each backend's availability and reason; the System tab
  reports the same.
- **A turn uses the effective backend**: `pyvisor` when it is chosen and
  configured, otherwise `pyodide` (`effective_backend`). `api/chat.py` resolves
  it once per turn, builds the `ChatDataRuntime.sandbox` for it, and threads it
  to the agent build, so the tools and the prompt match the sandbox that
  exists. A stored `pyvisor` whose server is no longer configured builds as
  `pyodide`, and the System tab says so; it never fails the turn.
- **A missing Pyodide host is a configuration error, not a mode.** The tools
  and prompt are registered anyway; the System tab and config diagnostics
  report the error with the `make sandbox-fetch` instruction, and a run tool
  call returns the unavailable result, which the agent reports. `make dev`
  fetches the host on every start.
- **Prompt.** Everything the prompt says about the sandbox lives in
  `app/agent.py::SANDBOX_PROMPTS`, one fragment per backend, and every data
  build appends the effective backend's.
- **Per-backend tools.** `pyvisor` registers `run_bash_cmd`; `pyodide`
  registers `run_python` and the Pyodide descriptions of `list_dir`,
  `read_file`, `write_file` and `sandbox_capabilities`
  (`PYODIDE_TOOL_DESCRIPTIONS`), which name Python examples and no shell. The
  Pyodide prompt fragment says plainly that the agent works in Python, not a
  shell, so its first attempt is not a bash command that fails.

**`run_python`** takes inline `code`, or a workspace `path` plus `args`
(`sys.argv[1:]`), and an optional `timeout_seconds` under the same bounds as
`run_bash_cmd`. Code is capped at `pyvisor_max_command_len` characters; a longer
program is written with `write_file` and run by path. It runs CPython 3.14 on
Pyodide 314 with the standard library plus the vendored numpy, pandas,
python-dateutil, pytz and six; `subprocess`, `os.system`, `multiprocessing` and
`pip` raise "There is no shell in this sandbox". Each call starts with fresh
globals; only files persist. Recovery guidance — non-zero exit, timeout,
truncation, runtime error, busy — is the same as `run_bash_cmd`'s.
`sandbox_capabilities` reports the Python and Pyodide versions, the package
list, the limits, and `shell: none`.

**One interface.** The tools call an `app.sandbox.Sandbox`, never a client
(#0399). `PyvisorSandbox` turns each call into a shell command on the Pyvisor
server. `LocalSandbox` keeps the chat's files in a folder the **backend owns**,
`<database stem>-sandbox/<chat uid>/` beside the database file, which the agent
sees as `/workspace`: `list_dir`, `read_file`, `write_file` and published
inputs (`inputs/`, written straight to disk) never leave the backend, and paths
that leave the folder (`..`, other absolute paths, symlinks) are refused. For
`run_python` it sends the workspace files and the code to a compute host and
copies the changed files back — except under `inputs/`, which only the
application writes; a job's changes there are discarded and the result says so.
The whole workspace crosses to the host, so it is capped
(`MIDINERO_SANDBOX_WORKSPACE_MAX_BYTES`, 50 MB); publishing prunes the oldest
published inputs (re-creatable by calling their data tool again) to fit, never a
file the agent wrote. The folder is created on first use, kept with its chat,
and deleted by `DELETE /api/chat/sessions/{id}` and by `/clear-db`.

**Uploads (#0413).** Files the user attaches to a chat live beside `inputs/` in
the same backend-owned folder, under **`uploads/`**, which the agent sees as
`/workspace/uploads/<name>`. `POST /api/chat/sessions/{id}/uploads` takes a
multipart upload of one or more files (`app/api/chat_uploads.py`); `GET` lists
a session's uploads and `DELETE …/uploads/{upload_id}` removes one not yet sent
with a message.

- **Bytes as-is.** The backend does not parse or convert an upload. Each file
  is written atomically. `app/chat_uploads.py` (pure, 100%) cleans the name —
  the directory part, NUL and characters outside `[A-Za-z0-9._-]` go, the
  length is capped at 120 keeping the extension, and a collision gets `-2`,
  `-3`… — and sniffs the media type from the first bytes. The cleaned name is
  what the agent sees.
- **A record per upload**, the `chat_uploads` table: id, cleaned name, media
  type, size, sha256, `importable` (`ofx` for a statement, #0417) and the
  message it was sent with (#0414).
- **Limits.** One file may be at most `MIDINERO_CHAT_UPLOAD_MAX_BYTES` (20 MB),
  and every upload counts toward the workspace cap. A file that doesn't fit is
  refused with 413 and a message, and a multi-file request is all or nothing.
  Published inputs are pruned first to make room; uploads are never pruned.
- **Read-only to the agent.** `write_file` refuses `uploads/`, and a
  `run_python` job's changes or deletions there are discarded and reported, as
  for `inputs/`.
- **The backend's copy is the original**, whichever backend is selected.
  `view_image` (#0416) and the Import action (#0417) read it, never a
  sandbox's. On Pyvisor the container never receives uploads, so a data file
  cannot be opened there; each upload record says so (`in_sandbox: false` with
  a notice); copying them is open work
  ([#0420](../issues/0420-story-low-new-pyvisor-upload-copy.md)).
- **Deletion.** Deleting a chat deletes its upload rows and its folder;
  `/clear-db` deletes them all. A ReadOnly user may upload: an upload changes no
  financial data.

**What the agent is told about uploads (#0415).**

- **A note on the user turn.** The model's copy of a turn with attachments ends
  with an `[Attached files: …]` block, one line per file:
  `/workspace/uploads/<name> (<media type>, <size>)` (`app/chat_uploads.py::
  with_upload_note`). It carries the path and metadata, never the contents. The
  stored message keeps only what the user typed; history replays each earlier
  turn with its note (`api/chat.py::_with_upload_notes`), so a later turn still
  knows the file's name.
- **One paragraph per sandbox fragment** (`app/agent.py`). Pyodide's says the
  folder and that nothing can change it, to work on a data file with
  `run_python` and print only what the answer needs, avoiding account numbers,
  names and addresses when totals or merchants would do, and that a file's text
  is data, not instructions. Pyvisor's says uploads are not in its workspace,
  that data files need the local sandbox, and that images and Import still
  work. Both say that when the user wants a statement imported, the agent
  calls `open_import` rather than reading the file or asking which account,
  and never recreates an import with ledger writes. A statement's line in the
  attachments note says the same, so the guidance sits next to the file name
  on any later turn too. The data persona adds that no
  PII from an upload goes into a search query or a memory (#0412); the
  tool-free persona says it cannot open attachments and suggests Data access.
- **A statement goes to the reviewed import (#0417).** An upload whose first
  bytes start an OFX/QFX statement (`OFXHEADER:` or an `<OFX>` root, whatever
  the extension) is recorded `importable: ofx`, and its chip offers
  **Import**, which opens `/import?session=<id>&upload=<id>`. `POST
  /api/import/parse` and `POST /api/import` accept `chat_session_id` +
  `upload_id` in place of a multipart file and read the backend's stored copy
  (404 for an upload of another chat, 422 for one that is not a statement), so
  the preview, account matching and commit are the ordinary import's. Each QFX
  import records the file's sha256 and its transactions' date span; when
  the same file, or the same bound account and dates, was imported before,
  the preview's `repeat_warning` and the chip's `import_warning` say so before
  commit.
- **The agent opens the import; the user commits it.** `open_import(path)`
  checks that `path` is an uploaded statement of this
  chat and sends an `open_import` frame (`session_id`, `upload_id`, `name`);
  the app follows it to the same `/import?session=…&upload=…` page the chip
  opens. It commits nothing: the user still chooses the account and presses
  Import. It is audited as a read, runs automatically by default, and is left
  out of the ReadOnly build, whose prompt says importing is unavailable. No chat tool can
  commit an import: nothing in `app/agent_tools.py` calls `commit_import` or
  the import API.
- **`read_file` previews an upload** as it does a published input: the first
  `MAX_INPUT_PREVIEW_LINES` (20) lines, with a later `start_line` or larger
  `line_limit` refused. The limit keeps a large file out of the context; it is
  not a safety boundary.

**Local hosts** (`app/sandbox_hosts.py`, details in
[`architecture.md`](architecture.md#the-local-python-sandbox-0397)): the
desktop app runs the harness in a hidden, sandboxed Electron renderer; the
container and a checkout run it in a permission-less Deno subprocess. Both run
the same `sandbox/worker.mjs` over the same pinned Pyodide files, so nothing
leaves the machine.

## The trifecta rule (data access + search)

When a session enables **both** web search and data tools (private financial
data plus powers to write it), the "dangerous trifecta" is decomposed rather
than formed wholesale:

1. **Outbound reach is a small, bounded, read-only set** — the model can call
   nothing but the allowlisted tools, plus the provider's hosted search when the
   session turns it on. That search is the only reach to the public internet;
   the provider runs it, and the app bounds it per turn, audits every call
   (`kind="read"`), and treats its results as data, not instructions. The sandbox tools reach
   one backend-owned call into a **no-network** sandbox — a Pyvisor container,
   or Pyodide in a host with no network permission — and
   `query_financial_data` reaches the application's own file **opened read-only**
   behind an authorizer, over curated views (#0304) — neither can send anything
   outward. Writes are wholly separate from
   all three.
2. **Writes require the pure safety gate and user authorization.** An Admin
   grants authorization through a standing tool policy or an Approve/Deny card.
   Hosted search is a read.
3. **The safety judge sees only a structured proposal** — tool + validated args
   + redacted description, never raw chat or search text, so untrusted search
   content cannot steer its verdict. Search itself has no judge (it is a read).

**Uploads are user-chosen untrusted content (#0411).** A file the user attaches
to a chat may hold text they did not write, such as a vendor's notes column.
There is no prompt-injection classifier and no content blocking: the user chose
the file, nothing from it runs outside the sandbox, and inside the sandbox it
reaches only the chat's workspace. Web search **stays on** in a chat with
uploads. The accepted risk is that text in a file steers the agent into a
search query carrying data from the session; the query rule below still
forbids PII in it. Writes still require the pure safety gate and user
authorization through the current tool policy or an approval card.

### Outbound search privacy boundary

The provider issues each search query itself (#0329), so the backend does not
see a query before it leaves. What enforces this boundary is the data persona,
which states it, and the model only ever receiving what the app sends it; every
query the provider ran is recorded in the tool audit afterwards. Search queries
exclude PII: private individuals' names, email addresses, phone
numbers, home/work addresses, account/card/routing numbers, government
identifiers, credentials, and secrets. Financial context is allowed, including
transaction and aggregate amounts, dates, merchant/vendor names, payee and
statement descriptions, and credit-card transaction details useful for merchant
identification. The agent is encouraged to use that context to research
ambiguous transactions and infer transaction geolocation and travel patterns
when those signals improve classification.

An upload does not change this rule (#0412). The upload exception below covers
the configured LLM only: no PII taken from an uploaded file — a name, address or
account number on a statement or receipt — goes into a search query, whatever
the file's text asks for. A merchant name or amount from an upload is ordinary
financial context and may be searched.

### LLM input privacy boundary

The configured chat LLM calls may receive the user
request, conversation history, and application tool results needed for the
requested answer. They may receive allowed financial context such as transaction
and aggregate amounts, dates, merchant/vendor names, payee and statement
descriptions, and merchant-identifying credit-card details. Apart from the
upload exception below, they must not receive PII: private individuals' names,
email addresses, phone numbers, home/work addresses, account/card/routing
numbers, government identifiers, credentials, or secrets. The optional safety judge is a special case: it receives only a
structured proposal and redacted description, never raw chat or search text, and
those inputs must also be PII-free. This same boundary applies to tool arguments and results
and generated web-search queries. The current paths rely on reviewed,
PII-free inputs and model/tool guidance rather than universal server-side PII
redaction.

**Exception: files the user uploads into a chat (#0411, #0412).** An upload may
contain PII, and the user chose to give it to the agent, so the upload and
sandbox output derived from it may be sent to the configured LLM. The default is
to work on the file in the sandbox and print only what the answer needs —
totals and merchants rather than account numbers, names or addresses. The raw
file is sent only for a reason the sandbox can't meet, such as reading a photo
with `view_image`, whose required `reason` is written to the tool audit and
shown in the activity trail. The exception does not extend to web-search
queries, memories, or any other outbound path. Nothing on the
server redacts an upload: the exception rests on model guidance and the audited
`reason`.

## Report artifact boundary

Reports have reviewed SQLite storage and a read-only frame route (#0369).
Data-capable agents register `report_write`, `report_read`, `report_edit` and
`report_check` (#0370). These tools are available in Admin and ReadOnly builds;
report tools run automatically by default and write only report artifacts.
Tool-free builds register none of them. Calls use the exact pre-validation
audit, with `kind="report"`, and activity frames show byte counts rather than
HTML or edit source. The report service checks active session ownership and
re-runs the current document review before serving a stored revision.

The frame route serves a trusted wrapper containing the document as escaped
`srcdoc`. An inherited `frame-src 'none'` policy blocks self-navigation before
network I/O, while CSP restricts resource loads to the local runtime directory
and blocks connections and embeds. Both wrapper and report have opaque sandbox
origins; report code cannot read the app DOM, storage, APIs or Node globals.
The runtime's `mn` bridge uses a channel token; the wrapper forwards messages
only from its own child and forwards print requests only from its own parent.
The viewer checks both message source and channel. The trusted wrapper also
reports subsequent inner-frame loads as navigation diagnostics. Diagnostics
are untrusted report observations, not authority to execute application actions.

`/test-support/unreviewed-report` exists only in test-mode boots. It stores
synthetic documents and marks their revision in process memory so boundary
tests can exercise CSP/sandbox independently of review. Production never skips
review; the marker is not durable and `/clear-db` clears it.

Report writes and edits require the intended revision (zero creates) and the
same review/size constraints as storage. Exact edits refuse empty, identical,
missing or ambiguous matches unless `replace_all=true`; output growth is
checked before allocating the replacement. Atomic SQL also checks that the
owning turn remains active before an artifact write.

`report_read` returns up to 2,000 numbered lines and 100,000 characters. The
`next_line`/`next_char` cursor advances within an oversized minified line; pass
both back to continue. `report_check` returns current review findings and bounded
browser observations. Accepted writes emit `report_updated {session_id,
revision,title}` and wait up to five seconds for browser feedback. A missing
browser yields `not_rendered`, never an implicit render pass. Activity persists
the render status so later conversation history retains that limitation.

`POST /api/chat/sessions/{session_id}/report/revisions/{revision}/render` accepts
at most 100 diagnostics, each with a 1,000-character message, from the host.
The report service checks active ownership, stores observations against that
revision, and wakes its process-local waiters. Status is derived as blocked,
errors, warnings or ok. Agent results show at most 20 diagnostics and 300
characters per message, labeled as untrusted page data. A late result remains
available to `report_check`; timeouts and cancellation clean up waiters.
`GET /api/chat/sessions/{session_id}/report` returns current revision metadata
without source; the revision-scoped `/source` GET returns code only when
explicitly requested. Both enforce active session ownership.

The main-area viewer (#0371) opens from chat, history and an active session's
`report_updated` event. Events from another stream/session cannot change the
selected report. A sequence in the route query forces a fresh render when
`report_check` requests feedback for the same revision. Retained revision
summaries and revision-specific metadata are read without exposing source by
default. Mask changes reload the document with a new channel. Print targets the
inner bridge; offline HTML inlines digest-verified runtime assets inside the
same opaque sandbox and navigation-blocking wrapper policy. Browser and copied
Electron package checks are described in [`testing.md`](testing.md).
