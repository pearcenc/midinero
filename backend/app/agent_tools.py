"""Allowlisted agent data tools for the AI Chat feature (feature #0044 / data tools).

Every tool is a typed, Pydantic-AI-registered call that reuses the existing
validated service (:mod:`app.services`) and repository (:mod:`app.repositories`)
layers — never raw SQL, never re-implementing money/kind/transfer logic. Reads
run autonomously (audited, no identifiers, bounded). Writes are **safety-gated
then human-approved**: the pure gate (:mod:`app.tool_safety`) + optional
safety judge run first, then an ``approval_request`` is delivered and the write
executes only on explicit approval. The agent's only shell/file reach is the
bounded Pyvisor **sandbox** (``list_dir`` / ``read_file`` / ``write_file`` /
``run_bash_cmd``, feature #0068 family) — a no-network, hard-bounded, per-session
working directory, never the host — and the only network reach is the
provider's hosted web search, attached per request by :mod:`app.web_search`
rather than registered here. Everything else is DB-backed via these allowlisted
functions.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import uuid
from collections.abc import AsyncIterable, Awaitable, Callable, Iterable
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Annotated, Any, Final, Literal, cast

from anyio import CancelScope
from pydantic import BaseModel, Field
from pydantic_ai import Agent, BinaryContent, RunContext
from pydantic_ai.toolsets import FunctionToolset
from sqlalchemy import inspect as inspect_model
from sqlalchemy.ext.asyncio import AsyncSession

import app.repositories as repo
import app.services as services
import app.tool_safety as tool_safety
from app import chat_policies, clock
from app.budget_service import build_budget
from app.chat_grant import (
    ApprovalDecision,
    ApprovalProposal,
    ChatTurnAborted,
    Decision,
    WriteDenied,
)
from app.chat_uploads import (
    IMAGE_MEDIA_TYPES,
    SNIFF_BYTES,
    UPLOAD_DIRECTORY,
    is_upload_path,
    sniff_media_type,
    upload_name,
    upload_path,
)
from app.forecast_service import build_forecast
from app.memory import (
    build_memory_search_context,
    clamp_top_k,
    explicitly_requested_memory,
    is_transient_memory,
)
from app.models import Account, EntryKind, LinkStatus, OccurrenceStatus
from app.money import money_str, rate_str
from app.pyvisor_client import (
    DEFAULT_COMMAND_LIMIT,
    DEFAULT_MAX_FILE_BYTES,
    DEFAULT_READ_FILE_MAX_CHARS,
    DEFAULT_TIMEOUT_SECONDS,
    MAX_TIMEOUT_SECONDS,
    InputFileUpload,
    validate_compute,
)
from app.sandbox import SANDBOX_IMAGE_MANIFEST_PATH
from app.sandbox_contract import (
    ComputeResult,
    SandboxBusyError,
    SandboxError,
    SandboxNotFoundError,
    SandboxPollTimedOutError,
)
from app.sandbox_inputs import (
    MAX_INPUT_PREVIEW_LINES,
    is_input_path,
    new_input_filename,
)
from app.tool_runtime import CachedRead, ChatDataRuntime

# The complete set of tools a data-capable agent may register. ``no_forbidden_tools``
# in :mod:`app.agent` refuses any registration outside this set, so the build
# fails closed on an allowlist-violating (e.g. network/exec) tool.
DATA_TOOL_ALLOWLIST: frozenset[str] = frozenset(
    {
        "list_accounts",
        "get_account",
        "query_financial_data",
        "list_recurring",
        "read_forecast",
        "read_budget",
        "report_write",
        "report_read",
        "report_edit",
        "report_check",
        "list_labels",
        "create_ledger_entry",
        "update_ledger_entry",
        "delete_ledger_entry",
        "create_recurring",
        "update_recurring",
        "enter_recurring",
        "skip_recurring",
        "set_occurrence_amounts",
        "soft_delete_recurring",
        "create_payee",
        "create_label",
        "delete_label",
        "create_labels",
        "set_labels_batch",
        # The sandbox toolbox (feature #0068 family, #0397): a no-network,
        # durable per-chat working directory, held safe by construction (no
        # network, hard bounds, autonomous without approval).
        "sandbox_capabilities",
        "list_dir",
        "read_file",
        "write_file",
        "run_bash_cmd",
        # The local Pyodide backend's run tool (#0402): Python only, no shell.
        "run_python",
        # Shows an uploaded image to a model that accepts images (#0416).
        "view_image",
        # Opens the reviewed Import page on an uploaded statement; commits
        # nothing (#0417).
        "open_import",
    }
)

WRITE_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "create_ledger_entry",
        "update_ledger_entry",
        "delete_ledger_entry",
        "create_recurring",
        "update_recurring",
        "enter_recurring",
        "skip_recurring",
        "set_occurrence_amounts",
        "soft_delete_recurring",
        "create_payee",
        "create_label",
        "delete_label",
        "create_labels",
        "set_labels_batch",
        "remember",
    }
)

# Every write remains protected, including the retained memory implementation.
# Memory tools are unavailable in all agent builds (#0346).
DISABLED_MEMORY_TOOL_NAMES: frozenset[str] = frozenset({"remember", "search_memories"})
PROTECTED_WRITE_TOOL_NAMES: frozenset[str] = WRITE_TOOL_NAMES

_LEDGER_ARTIFACT_MAX_ACCOUNTS = 100
_LEDGER_ARTIFACT_MAX_ROWS = 100_000
MAX_READ_FILE_LINES = 10_000
# The record types ``read_forecast`` can export, and the ceiling on one export.
# ``daily_balance`` is one row per in-scope account per day, so a wide span
# reaches thousands of rows the caller usually cannot use; an over-bound export
# fails and names its remedies rather than publishing (#0233).
FORECAST_RECORD_TYPES: Final = ("transaction", "daily_balance")
MAX_FORECAST_EXPORT_ROWS = 2_000


# What ``read_file`` says instead of paging a published export, or a user's
# upload (#0415), through the model.
def _input_paging_refusal(run_tool: str, *, upload: bool = False) -> str:
    if upload:
        return (
            "an uploaded file is previewed, not paged: read_file returns its "
            f"first {MAX_INPUT_PREVIEW_LINES} lines from line 1 so you can learn "
            f"its layout. Work on the file with {run_tool} and print only what "
            "the answer needs"
        )
    return (
        "a published input file is previewed, not paged: read_file returns its "
        f"first {MAX_INPUT_PREVIEW_LINES} lines from line 1 so you can learn the "
        f"row schema. Aggregate the file with {run_tool} and return only the "
        "aggregate"
    )


def _input_preview_guidance(run_tool: str, *, upload: bool = False) -> str:
    if upload:
        return (
            f"preview only (first {MAX_INPUT_PREVIEW_LINES} lines); work on the "
            f"rest with {run_tool} rather than reading further"
        )
    return (
        f"preview only (first {MAX_INPUT_PREVIEW_LINES} lines); aggregate the rest "
        f"with {run_tool} rather than reading further"
    )


_INPUT_PAGING_REFUSAL = _input_paging_refusal("run_bash_cmd")
_INPUT_PREVIEW_GUIDANCE = _input_preview_guidance("run_bash_cmd")
_SANDBOX_IMAGE_MANIFEST_FORMAT_VERSION = 1

# Agent-tool reads keep their JSON-string transport for the existing chat
# transcript, while Annotated return schemas make each stable object shape
# visible to Pydantic AI before the model calls the tool (issue #0087).
AccountsResult = Annotated[
    str,
    Field(
        description="JSON array of account summaries: id, name, kind, institution, "
        "opening_balance, current_balance, statement_balance, and statement_balance_asof; "
        "all money fields are exact decimal strings."
    ),
]
AccountResult = Annotated[
    str,
    Field(
        description="JSON account summary with the same fields as list_accounts, or {error}."
    ),
]


LedgerArtifactResult = Annotated[
    str,
    Field(
        description="JSON object: complete scoped ledger manifest with requested/covered "
        "dates, accounts and objective label predicate; row_count, exact total_sum, "
        "and input file path/byte count/SHA-256; never ledger rows or cursors."
    ),
]
FinancialQueryResult = Annotated[
    str,
    Field(
        description="JSON object containing typed columns, rows, row_count, "
        "complete=true, and elapsed_ms. NUMERIC money values are exact decimal strings."
    ),
]
RecurringListResult = Annotated[
    str,
    Field(
        description="JSON object: row_count and recurring input file path/byte count/SHA-256; "
        "never recurring rows. Money in the file is decimal-string text."
    ),
]
ForecastResult = Annotated[
    str,
    Field(
        description="JSON object: authoritative forecast span/count summary and input file "
        "path/byte count/SHA-256; never projection rows."
    ),
]
BudgetResult = Annotated[
    str,
    Field(
        description="JSON object: span, reference window, per-label outflow/inflow planned "
        "and actual decimal amounts, exact totals, and schedule exceptions."
    ),
]
ImportHandoffResult = Annotated[
    str,
    Field(
        description=(
            "JSON object: `opened` (the statement's path) and `result`, or an "
            "`error` when the path is not an uploaded OFX/QFX statement."
        )
    ),
]
LabelListResult = Annotated[
    str,
    Field(
        description="JSON array of labels: id, name, color, usage (ledger entries plus recurring series)."
    ),
]
MemorySearchResult = Annotated[
    str,
    Field(
        description="Delimited memory matches framed as data; each match carries stored content and relevance metadata."
    ),
]
ApprovalResult = Annotated[
    str,
    Field(
        description="Approval-gated mutation result: a pending approval request, an executed change summary, or an error/no-op explanation. No mutation executes until explicit approval."
    ),
]
AccountIdArg = Annotated[
    int, Field(description="Application account id from list_accounts.")
]
DateFilterArg = Annotated[
    dt.date | None,
    Field(description="Inclusive ISO calendar-date filter; omit when unbounded."),
]
MoneyFilterArg = Annotated[
    str | None,
    Field(description="Signed exact decimal amount filter, never a binary float."),
]

# Descriptions for the remaining unannotated function parameters. Pydantic AI
# materializes each registered tool's input schema at build time, so applying
# this single source of truth there keeps the model-visible contract complete
# without changing the established call signatures.
MODEL_PARAMETER_CONTRACTS: dict[str, dict[str, str]] = {
    "report_write": {
        "content": "Complete static HTML document with local runtime resources only.",
        "expected_revision": "0 creates; otherwise exact current revision from report_read.",
    },
    "report_read": {
        "revision": "Stored revision; omit for latest.",
        "start_line": "One-based line to read.",
        "start_char": "Zero-based character offset within start_line, for continuation.",
        "line_limit": "Number of lines, 1 through 2000.",
    },
    "report_edit": {
        "expected_revision": "Exact current revision from report_read.",
        "old_string": "Exact nonempty source text to replace.",
        "new_string": "Literal replacement text; empty deletes.",
        "replace_all": "Replace all matches; otherwise exactly one match is required.",
    },
    "report_check": {
        "revision": "Stored revision; omit for latest.",
        "wait": "Wait up to five seconds if browser feedback is pending.",
    },
    "read_budget": {
        "label": "Optional label id or unlabelled; omit for all labels.",
        "start": "Inclusive first calendar date of the selected Budget period.",
        "end": "Inclusive last calendar date of the selected Budget period.",
    },
    "remember": {
        "content": "Durable fact or preference to retain after approval.",
        "kind": "Memory category: fact, preference, or goal.",
        "importance": "Advisory importance integer from 0 through 5.",
    },
    "search_memories": {
        "query": "Keywords the stored memory would contain; any word may match, word endings are ignored.",
        "top_k": "Maximum matches to return, from 1 through 10.",
    },
    "create_ledger_entry": {
        "label_id": "Optional single label id grounded in the catalog.",
        "account_id": "Source application account id.",
        "date": "Ledger entry calendar date.",
        "amount": "Exact decimal amount as text; sign follows the selected kind.",
        "kind": "Entry kind: manual, withdrawal, deposit, or transfer.",
        "payee": "Optional payee text; transfers derive their paired entry.",
        "memo": "Optional transaction memo.",
        "check_num": "Optional check or reference number.",
        "to_account_id": "Required destination account id when kind is transfer.",
    },
    "update_ledger_entry": {
        "label_id": "Optional single label id grounded in the catalog.",
        "clear_label": "Clear the label; omit label_id when clearing.",
        "account_id": "Owning application account id.",
        "entry_id": "Existing ledger entry id within account_id.",
        "date": "Optional replacement calendar date.",
        "amount": "Optional replacement exact decimal amount as text.",
        "kind": "Optional replacement kind: manual, withdrawal, deposit, or transfer.",
        "payee": "Optional replacement payee.",
        "memo": "Optional replacement memo.",
        "check_num": "Optional replacement check or reference number.",
        "to_account_id": "Optional destination id for a transfer entry.",
    },
    "delete_ledger_entry": {
        "account_id": "Owning application account id.",
        "entry_id": "Ledger entry id; deleting a transfer removes both legs.",
    },
    "create_recurring": {
        "kind": "Recurring kind: bill or deposit.",
        "to_account_id": "Explicit bank destination for a recurring transfer; requires kind bill and budget_only false. Omit for ordinary bills/deposits.",
        "budget_only": "Bill-only allowance: elapsed dates dismiss without a payment; future amounts remain in forecast and Budget.",
        "payee_id": "Existing payee id for bills/deposits; omit for transfers.",
        "account_id": "Application account id.",
        "amount": "Positive scheduled exact decimal magnitude as text.",
        "frequency": "Supported recurring cadence key.",
        "next_date": "First pending occurrence date.",
        "remaining_count": "Optional positive number of remaining occurrences.",
        "memo": "Optional series memo.",
        "label_id": "Optional label id for the series; omit or null for no label.",
    },
    "update_recurring": {
        "item_id": "Existing recurring series id.",
        "to_account_id": "Set the explicit destination bank account for paired recurring transfers.",
        "clear_destination": "Remove the transfer destination, restoring an ordinary bill.",
        "budget_only": "Optional bill-only allowance flag; enabling dismisses elapsed dates and disabling preserves resolved history.",
        "kind": "Optional replacement kind: bill or deposit.",
        "payee_id": "Optional replacement payee id.",
        "account_id": "Optional replacement application account id.",
        "amount": "Optional replacement positive scheduled decimal magnitude.",
        "frequency": "Optional replacement cadence key.",
        "next_date": "Optional replacement next occurrence date.",
        "remaining_count": "Optional replacement remaining occurrence count.",
        "memo": "Optional replacement memo.",
        "active": "Optional active-state replacement.",
        "label_id": "Optional replacement label id for the series.",
        "clear_label": "True removes the series' label; label_id must then be omitted.",
    },
    "enter_recurring": {
        "item_id": "Recurring series id whose current occurrence is entered.",
        "account_id": "Account id for this occurrence.",
        "date": "Posted ledger date for this occurrence.",
        "amount": "Positive exact decimal magnitude for this occurrence.",
        "payee_id": "Payee id for this occurrence.",
        "memo": "Optional occurrence memo.",
        "check_num": "Optional occurrence check or reference number.",
        "label_id": "Optional label id for the ledger row; omitted uses the series label.",
        "clear_label": "True leaves the ledger row unlabelled.",
    },
    "skip_recurring": {
        "item_id": "Recurring series id.",
        "mode": "Occurrence scope: earliest or overdue.",
        "matched_entry_id": "Optional ledger entry id of the transaction that "
        "already paid this occurrence; shown beside the bill on the approval "
        "card, not linked. Requires mode earliest.",
    },
    "set_occurrence_amounts": {
        "item_id": "Recurring series id whose upcoming occurrences change.",
        "overrides": "OccurrenceAmount objects: due_date of one of the next 24 "
        "occurrences and a positive amount, or null to use the series amount.",
    },
    "soft_delete_recurring": {"item_id": "Recurring series id to deactivate."},
    "create_payee": {
        "name": "Payee name; matching is case-insensitive find-or-create.",
    },
    "create_label": {
        "name": "New label name; matching is case-insensitive.",
        "color": "Optional #rrggbb color.",
    },
    "delete_label": {"label_id": "Unused label id to delete."},
    "create_labels": {
        "names": "Label names to find-or-create in one approval.",
        "colors": "Optional colors aligned by index with names.",
    },
    "set_labels_batch": {
        "assignments": "LabelAssignment objects: label_id (or null to clear) and the item_ids/entry_ids that get it; each target appears in only one assignment."
    },
}


class SandboxToolResult(BaseModel):
    """Stable model-visible result for every sandbox filesystem/shell tool."""

    ok: bool = Field(
        description="True only when the command completed with exit code 0."
    )
    status: str | None = Field(
        default=None,
        description="Sandbox terminal status, or null when no command was started.",
    )
    exit_code: int | None = Field(
        default=None,
        description="Process exit code when the sandbox started a command.",
    )
    content: str = Field(
        default="",
        description="Canonical command output or file/listing content; never use a second output field.",
    )
    stderr: str = Field(default="", description="Command standard error output.")
    truncated: bool = Field(
        default=False, description="Whether content was clipped by a configured bound."
    )
    guidance: str | None = Field(
        default=None,
        description="Actionable recovery guidance when the result needs follow-up.",
    )
    error: str | None = Field(
        default=None,
        description="Validation, configuration, or transport error when ok is false.",
    )
    path: str | None = Field(
        default=None, description="Written file path for write_file."
    )
    bytes_written: int | None = Field(
        default=None, description="UTF-8 byte count after a successful write_file."
    )
    append: bool | None = Field(
        default=None, description="Whether a successful write_file appended a chunk."
    )
    start_line: int | None = Field(
        default=None, description="One-based start line for read_file."
    )
    lines_returned: int | None = Field(
        default=None,
        description="Number of complete or partial lines in read_file content.",
    )
    next_line: int | None = Field(
        default=None,
        description="Safe next one-based line to request, or null at EOF/truncation.",
    )
    eof: bool | None = Field(default=None, description="Whether read_file reached EOF.")


def _sandbox_result(payload: dict[str, Any]) -> SandboxToolResult:
    """Turn internal Pyvisor payloads into the one public sandbox contract."""
    result = dict(payload)
    stdout = result.pop("stdout", "")
    result.setdefault("content", str(stdout))
    return SandboxToolResult.model_validate(result)


# ---- read-tool plumbing -----------------------------------------------------


async def _record_outcome(
    runtime: ChatDataRuntime,
    call_id: int | None,
    terminal_status: str,
    error_code: str | None = None,
) -> None:
    """Finish real audits while retaining compatibility with lightweight fakes."""
    if call_id is None:
        return
    recorder = getattr(runtime.audit, "record_outcome", None)
    if recorder is not None:
        await recorder(call_id, terminal_status=terminal_status, error_code=error_code)


async def _start_audit(
    ctx: RunContext[ChatDataRuntime],
    *,
    tool_name: str,
    args: dict[str, Any],
    kind: str,
    safety_verdict: str,
) -> int:
    """Start from captured pre-validation args when the live agent supplied them."""
    audit = ctx.deps.audit
    consumer = getattr(audit, "consume_raw_args", None)
    submitted = consumer(ctx.tool_call_id, args) if consumer is not None else args
    started_consumer = getattr(audit, "consume_started_call", None)
    started_id = (
        started_consumer(ctx.tool_call_id) if started_consumer is not None else None
    )
    if started_id is not None:
        assessor = getattr(audit, "record_assessment", None)
        if assessor is not None:
            await assessor(started_id, safety_verdict=safety_verdict)
        return int(started_id)
    return await audit.record_start(
        tool_name=tool_name,
        args=submitted,
        kind=kind,
        safety_verdict=safety_verdict,
    )


async def _read(
    ctx: RunContext[ChatDataRuntime],
    *,
    tool: str,
    args: dict[str, Any],
    load: Any,
) -> str:
    """Audit + run an autonomous read; returns a JSON summary for the model.

    Reads never emit an ``approval_request`` and never set ``executed=true``
    (audited as ``kind='read'``). ``load(session)`` returns the JSON string.
    """
    runtime = ctx.deps
    call_id = await _start_audit(
        ctx, tool_name=tool, args=args, kind="read", safety_verdict="allow"
    )
    return await _run_audited_read(runtime, tool, args, load, call_id)


async def audited_runtime_read(
    runtime: ChatDataRuntime, *, tool: str, args: dict[str, Any], load: Any
) -> str:
    """Run a caller-initiated read through the same audit/cache/event seam."""
    call_id = await runtime.audit.record_start(
        tool_name=tool,
        args=args,
        kind="read",
        safety_verdict="allow",
    )
    return await _run_audited_read(runtime, tool, args, load, call_id)


async def _run_audited_read(
    runtime: ChatDataRuntime,
    tool: str,
    args: dict[str, Any],
    load: Any,
    call_id: int,
) -> str:
    """Shared execution half for model- and caller-initiated reads."""
    display_args = _activity_args(tool, args)
    await runtime.emit(
        {
            "type": "tool",
            "tool": tool,
            "kind": "read",
            "status": "start",
            "args": display_args,
        }
    )
    # search_memories is non-deterministic, so it is never reused (#0240).
    cacheable = tool != "search_memories"
    cache_key = json.dumps([tool, args], sort_keys=True, default=str)
    cached = runtime.read_cache.get(cache_key) if cacheable else None
    reused = cached is not None
    try:
        if cached is not None:
            cached.reuse_count += 1
            payload = cached.payload
        else:
            async with runtime.session_factory() as session:
                payload = await load(session)
            if cacheable:
                runtime.read_cache[cache_key] = CachedRead(
                    tool=tool, args=dict(args), payload=str(payload)
                )
    except Exception as exc:  # noqa: BLE001
        await _record_outcome(runtime, call_id, "failed", type(exc).__name__)
        await runtime.emit(
            {
                "type": "tool_result",
                "tool": tool,
                "kind": "read",
                "ok": False,
                "error": str(exc),
                "args": display_args,
            }
        )
        return json.dumps({"error": f"{tool} failed: {exc}"}, default=str)
    activity: dict[str, Any] = {
        "type": "tool_result",
        "tool": tool,
        "kind": "read",
        "ok": True,
        "args": display_args,
        "reused": reused,
    }
    try:
        summary = json.loads(str(payload))
        if isinstance(summary, dict) and "error" in summary:
            activity["ok"] = False
            await _record_outcome(runtime, call_id, "failed", "tool_error")
        else:
            await _record_outcome(runtime, call_id, "succeeded")
        if isinstance(summary, dict) and isinstance(summary.get("input"), dict):
            activity["input"] = summary["input"]
        if tool == "query_financial_data" and isinstance(summary, dict):
            activity["database_execution_ms"] = int(summary.get("elapsed_ms", 0))
            rows = summary.get("rows", [])
            activity["query_result_rows"] = int(summary.get("row_count", 0))
            activity["model_visible_rows"] = len(rows) if isinstance(rows, list) else 0
            activity["model_visible_bytes"] = len(str(payload).encode())
    except json.JSONDecodeError:
        await _record_outcome(runtime, call_id, "succeeded")
    await runtime.emit(activity)
    return str(payload)


def _activity_args(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    """Arguments safe for live and persisted work-bubble display.

    Tool arguments are shown verbatim. The sole bound is the potentially long
    shell command or code authored for ``run_bash_cmd``/``run_python``, whose displayed copy is capped
    at 100 characters; the audit record retains the exact invocation.
    """
    displayed = dict(args)
    if tool == "run_bash_cmd" and isinstance(displayed.get("command"), str):
        displayed["command"] = displayed["command"][:100]
    if tool == "run_python" and isinstance(displayed.get("code"), str):
        displayed["code"] = displayed["code"][:100]
    return displayed


def _account_dict(account: Account, current: Any) -> dict[str, Any]:
    """An account summary **without any account identifiers** (least privilege)."""
    return {
        "id": account.id,
        "name": account.name,
        "kind": account.kind.value,
        "institution": account.institution_name,
        "opening_balance": str(account.opening_balance),
        "current_balance": str(current),
        "statement_balance": (
            str(account.statement_balance)
            if account.statement_balance is not None
            else None
        ),
        "statement_balance_asof": (
            account.statement_balance_asof.isoformat()
            if account.statement_balance_asof is not None
            else None
        ),
        # HELOC facility terms (story #0180). ``None`` on every other kind and
        # on a HELOC whose terms are unrecorded — the model must not infer a
        # line or a rate midinero does not hold. Availability and utilization
        # stay derived; the model gets them from the reporting view, which
        # reproduces ``app/heloc.py`` exactly.
        "credit_limit": (
            money_str(account.credit_limit)
            if account.credit_limit is not None
            else None
        ),
        "interest_rate": (
            rate_str(account.interest_rate)
            if account.interest_rate is not None
            else None
        ),
    }


# ---- read tools --------------------------------------------------------------


async def list_accounts(ctx: RunContext[ChatDataRuntime]) -> AccountsResult:
    """List the user's accounts with authoritative current balances."""

    async def load(session: Any) -> str:
        rows = []
        accounts = await repo.list_accounts(session)
        for account in accounts:
            current = await repo.account_balance(session, account.id)
            rows.append(_account_dict(account, current))
        return json.dumps(rows, default=str)

    return await _read(ctx, tool="list_accounts", args={}, load=load)


async def get_account(
    ctx: RunContext[ChatDataRuntime], *, account_id: AccountIdArg
) -> AccountResult:
    """Return one account's summary with its authoritative current balance."""

    async def load(session: Any) -> str:
        account = await repo.get_account(session, account_id)
        if account is None:
            return json.dumps({"error": "account not found"}, default=str)
        current = await repo.account_balance(session, account.id)
        return json.dumps(_account_dict(account, current), default=str)

    args: dict[str, Any] = {"account_id": account_id}
    return await _read(ctx, tool="get_account", args=args, load=load)


async def query_financial_data(
    ctx: RunContext[ChatDataRuntime],
    *,
    sql: Annotated[
        str,
        Field(
            description=(
                "One read-only SQLite SELECT/WITH statement against the "
                "agent_reporting_* relations. Perform filtering, joins, "
                "grouping, exact integer arithmetic, and reconciliation in "
                "this statement."
            ),
            min_length=1,
            max_length=12_000,
        ),
    ],
) -> FinancialQueryResult:
    """Run one bounded read-only query against curated financial reporting relations.

    **Money is exact integer cents, and every money column says so.** A column
    ending in ``_cents`` is a whole number of cents: ``-1250`` is twelve dollars
    fifty cents spent. Add, subtract, compare and aggregate them directly — that
    arithmetic is exact with no rounding anywhere. Wrap a final figure in
    ``money(...)`` to present it: ``money(sum(amount_cents))`` returns the exact
    string ``'-326945.42'``. Never divide a ``_cents`` column by 100 yourself.
    ``interest_rate_micros`` and ``utilization_millipercent`` are the same idea
    at their own scales: millionths and thousandths of a percent.

    **Relation names are unqualified and all begin with ``agent_reporting_``.**
    A dotted relation name is refused. In a join, give each relation an alias
    and qualify every selected and filtered column (for example ``a.account_name``),
    since reporting relations share column names. Use only the listed columns.

    * ``agent_reporting_accounts(account_id, account_name, account_kind,
      institution_name, opening_balance_cents, current_balance_cents,
      statement_close_day, payment_due_day, statement_balance_cents,
      statement_balance_asof, credit_limit_cents, interest_rate_micros,
      amount_owed_cents, available_credit_cents, utilization_millipercent)``.
      ``current_balance_cents`` is signed for every kind: a credit card or a
      ``heloc`` that owes money is **negative**. ``credit_limit_cents`` and
      ``interest_rate_micros`` are the HELOC's stored terms (``NULL`` elsewhere
      and when unrecorded — never infer them). The last three are
      **derivations**, ``NULL`` on every non-HELOC kind:
      ``amount_owed = max(0, -balance)``,
      ``available_credit = credit_limit - amount_owed`` (negative when
      over-limit, ``NULL`` without a limit), and utilization (``NULL`` at an
      absent or zero limit). Use these columns rather than recomputing
      availability yourself. There is no as-of column for the current balance
      or stored terms. ``statement_balance_asof`` dates only the statement
      balance; never invent ``balance_asof`` or use a statement date to date
      the current balance or rate.
    * ``agent_reporting_heloc_snapshots(heloc_snapshot_id, account_id,
      account_name, as_of, amount_due_cents, next_due_date, payoff_amount_cents,
      payoff_through_date, interest_ytd_cents, interest_prior_year_cents,
      late_fees_cents, is_latest)`` — figures the **lender reported**, true as of
      ``as_of`` and never recomputed here. Filter ``is_latest`` for the current
      report; each column is independently ``NULL`` when the lender did not
      report it. Do not present a payoff or amount due without its ``as_of``
      date, and never derive accrued interest, principal/interest allocation, or
      a payoff schedule from them.
    * ``agent_reporting_ledger_entries(ledger_entry_id, label_id, label_name,
      account_id, account_name, account_kind, date, amount_cents, payee, memo,
      entry_kind, entry_source, running_balance_cents, transfer_id,
      transfer_direction)``. Each entry carries one label or NULL. The running
      balance follows authoritative ``(date, ledger_entry_id)`` order.
      Non-transfer spending is ``amount_cents < 0 AND entry_kind <> 'transfer'``.
      Never infer transfer status from label names. An empty filtered result
      does not prove reviewed rows are absent or already labelled: re-read all
      exact reviewed ids without label/merchant filters and reconcile every row
      before claiming completion or proposing a partial batch.
    * ``agent_reporting_import_batches(import_batch_id, import_source,
      completed_at, account_count, inserted_entry_count, skipped_entry_count)``.
    * ``agent_reporting_latest_import_entries(ledger_entry_id, import_batch_id,
      import_source, completed_at, account_id, account_name, date, amount_cents,
      payee, payee_key, memo, entry_kind, entry_source, is_transfer, is_deposit,
      label_id, label_name)`` is the exact newest non-empty import scope. Use it
      directly or filter on its exact import_batch_id. completed_at is a
      timestamp; day filtering requires half-open timestamp bounds. NULL
      label_id means unlabelled.
    * ``agent_reporting_latest_import_label_evidence(payee_key, payee, entry_ids,
      entry_count, total_amount_cents, historical_entry_count,
      distinct_label_count, evidence_status, consistent_label_id,
      consistent_label_name)`` groups the unlabelled, non-transfer, non-deposit
      remainder by normalized payee. evidence_status is consistent, conflicting
      or unseen; a consistent label is returned only for a single historical
      classification. entry_ids is a JSON array string.
    * ``agent_reporting_labels(label_id, label_name, color, ledger_entry_count,
      recurring_item_count)`` is the classification catalog.
    * ``agent_reporting_payees(payee_id, payee, recurring_item_count)`` is the
      payee catalog — the only source of the ``payee_id`` a recurring write
      requires. It has no ledger-entry count: a ledger row's payee is free text,
      not a link to this catalog, so match ledger history on
      ``agent_reporting_ledger_entries.payee`` instead. A merchant absent here
      has no catalog row yet rather than no history.
    * ``agent_reporting_recurring_items(recurring_item_id, label_id, label_name, recurring_kind, budget_only,
      payee_id, account_id, to_account_id, account_name, payee, signed_amount_cents, frequency,
      frequency_label, next_date, remaining_count, memo, active, due_date,
      occurrence_status, scheduled_amount_cents, overdue_days, last_posted,
      liveness, next_amount_overridden)``. ``to_account_id`` marks an internal
      transfer's explicit destination; its forecast has opposite account legs.
      Internal transfers are excluded from Budget. ``signed_amount_cents`` is
      the series amount; ``scheduled_amount_cents`` is the next (pending)
      occurrence's positive effective amount — its override when
      ``next_amount_overridden``, else the series'.
    * ``agent_reporting_recurring_amount_overrides(recurring_item_id,
      recurring_kind, due_date, signed_amount_cents, series_signed_amount_cents,
      account_id, account_name, payee)`` lists every upcoming occurrence that
      has its own amount; every other occurrence is at the series amount.
      ``agent_reporting_forecast`` already applies them.
    * ``agent_reporting_recurring_occurrences(occurrence_id, recurring_item_id,
      seq, due_date, signed_amount_cents, occurrence_status, ledger_entry_id,
      account_id, account_name, payee)``: the pending occurrence and the
      entered/skipped history; ``signed_amount_cents`` is what each was
      scheduled at.
    * ``agent_reporting_forecast(record_type, item_id, kind, due_date, projection_date,
      amount_cents, payee, account_id, account_name, current_balance_cents,
      balance_cents, data_as_of)`` — **a relation, not a function**: the
      authoritative projected transaction and per-account daily-balance rows
      ``read_forecast`` returns, with every recurring rule already expanded into
      dated occurrences. Filter ``projection_date`` for the forecast window;
      overdue occurrences land on today and retain their original ``due_date``.
      Filter ``record_type``: transaction rows have ``record_type='transaction'``
      and their bill/deposit/credit-payment class is in ``kind``; balance rows
      have ``record_type='daily_balance'``. Every row carries the same
      ``data_as_of``. It carries no label column. To group scheduled amounts,
      join a positive item_id to agent_reporting_recurring_items on
      recurring_item_id and use that series' label_id. A negative item_id is a
      projected ledger entry or card payment, which belongs to no recurring
      item. This relation is the only source of a scheduled or annualized
      amount: never expand a ``frequency`` or ``frequency_label`` into a
      per-period figure yourself, in SQL or in the sandbox.

    ``local_today()`` is the application's current date — use it rather than a
    literal or ``date('now')``, which is UTC and can be a day out.

    **Text orders and compares by byte**, so ``ORDER BY payee`` puts every
    capitalised name before every lowercase one. Order by ``lower(payee)`` when
    a human-readable ordering matters. Equality and ``LIKE`` are
    case-insensitive for ASCII and, through this connection, for other alphabets
    too.

    Results fail instead of truncating; if a result is too large, aggregate or
    narrow it in the same SQL statement. A named account can be filtered by
    ``account_name`` in the same statement; do not spend a preliminary query
    discovering its id. After one successful query contains the requested groups
    and whole-scope reconciliation, answer from it instead of querying the same
    scope again. Any relation outside the list above — a base table, the chat,
    audit, import, identifier or memory tables — is refused by the database
    itself, not just by this tool. Recorded labels are facts, not inferred
    merchant categories. Transfers have two signed ledger legs; exclude or
    deliberately net them when measuring income/spending across owned accounts.
    When grouped rows must reconcile to a whole scope, use one statement shaped
    as ``WITH grouped AS (... GROUP BY ...), whole AS (...) SELECT ... FROM
    grouped CROSS JOIN whole``. Do not issue a second query for the whole totals.
    ``CASE``, ``FILTER``, ``OVER`` and the window functions ``row_number``,
    ``rank``, ``dense_rank``, ``percent_rank``, ``cume_dist``, ``ntile``,
    ``lag``, ``lead``, ``first_value``, ``last_value`` and ``nth_value`` are
    supported, as are ``sum``, ``count``, ``min``, ``max``, ``avg``, ``abs``,
    ``coalesce``, ``round``, ``length``, ``lower``, ``upper``, ``trim``,
    ``substr``, ``replace``, ``date``, ``strftime``, ``julianday``, ``printf``
    and ``json_group_array``; an unknown function fails with its name. Bounds
    are one statement, 12,000 SQL characters, 1,000 rows, 40 columns, 20,000
    bytes per cell, 250,000 response bytes, a 15-second statement timeout, and a
    1-second lock timeout; narrow or aggregate rather than retrying an
    over-bound raw query.
    """

    async def load(_session: Any) -> str:
        payload = await ctx.deps.financial_query(ctx.deps.settings, sql)
        return payload

    return await _read(
        ctx,
        tool="query_financial_data",
        args={"sql": sql},
        load=load,
    )


def _input_workspace_available(runtime: ChatDataRuntime) -> bool:
    """Whether application data can be published to the chat's sandbox."""
    return runtime.sandbox is not None


async def _publish_rows_input(
    runtime: ChatDataRuntime,
    *,
    kind: str,
    rows: Iterable[dict[str, Any]] | AsyncIterable[dict[str, Any]],
    row_count: int | None = None,
) -> dict[str, Any]:
    """Publish JSONL rows without ever returning them through a model tool."""
    if runtime.sandbox is None:
        raise ValueError("sandbox input workspace is not configured")

    async def content() -> Any:
        if isinstance(rows, AsyncIterable):
            async for row in rows:
                yield (
                    json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
                ).encode("utf-8")
        else:
            for row in rows:
                yield (
                    json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
                ).encode("utf-8")

    metadata = await runtime.sandbox.publish_input(
        InputFileUpload(
            filename=new_input_filename(kind),
            row_count=row_count if row_count is not None else len(cast(Any, rows)),
            content=content(),
        )
    )
    return cast(dict[str, Any], metadata.model_dump(mode="json"))


async def list_recurring(
    ctx: RunContext[ChatDataRuntime],
    *,
    kind: Annotated[
        str | None, Field(description="Optional recurring kind: bill or deposit.")
    ] = None,
) -> RecurringListResult:
    """Publish active recurring series as a complete authoritative source."""

    if not _input_workspace_available(ctx.deps):

        async def unavailable(_: Any) -> str:
            return json.dumps({"error": "sandbox input workspace is not configured"})

        return await _read(ctx, tool="list_recurring", args={}, load=unavailable)

    async def load(session: Any) -> str:
        items = await repo.list_recurring(session)
        if kind is not None:
            items = [item for item in items if item.kind.value == kind]
        rows = []
        for item in items:
            payee = await repo.get_payee(session, item.payee_id)
            account = await repo.get_account(session, item.account_id)
            occurrence = await repo.get_pending_occurrence(session, item.id)
            label = (
                await repo.get_label(session, item.label_id)
                if item.label_id is not None
                else None
            )
            last_posted = await repo.get_last_posted(session, item.id)
            overrides = await repo.override_amounts(session, [item.id])
            row = services.compose_series(
                item,
                payee.name if payee is not None else "Transfer",
                account.name if account is not None else None,
                occurrence,
                clock.today(),
                label,
                last_posted=last_posted,
                overrides=overrides.get(item.id),
            )
            rows.append(
                {
                    "id": item.id,
                    "kind": item.kind.value,
                    "budget_only": row.budget_only,
                    "payee": row.payee,
                    "payee_id": item.payee_id,
                    "account_id": item.account_id,
                    "to_account_id": item.to_account_id,
                    "account_name": row.account_name,
                    "amount": str(item.amount),
                    "frequency": item.frequency,
                    "next_date": row.next_date.isoformat(),
                    "remaining_count": row.remaining_count,
                    "active": item.active,
                    "memo": item.memo,
                    "due_date": row.due_date.isoformat() if row.due_date else None,
                    "scheduled_amount": row.scheduled_amount,
                    "next_amount_overridden": row.amount_overridden,
                    "overdue_days": row.overdue_days,
                    "last_posted": row.last_posted.isoformat()
                    if row.last_posted
                    else None,
                    "liveness": row.liveness,
                }
            )
        input_file = await _publish_rows_input(
            ctx.deps,
            kind="recurring",
            rows=rows,
        )
        return json.dumps({"row_count": len(rows), "input": input_file})

    args: dict[str, Any] = {"kind": kind}
    return await _read(ctx, tool="list_recurring", args=args, load=load)


async def read_budget(
    ctx: RunContext[ChatDataRuntime],
    *,
    start: dt.date | None = None,
    end: dt.date | None = None,
    label: int | Literal["unlabelled"] | None = None,
) -> Annotated[
    str,
    Field(
        description="JSON Budget response: current-plan basis, reference dates, additive label rows, outflow/inflow totals, and finite/one-time exceptions."
    ),
]:
    """Read the same plan-versus-actual Budget figures as the application API.

    This is today's forward twelve-month recurring plan scaled by the selected
    period's inclusive days, not a historical plan snapshot. Positive refunds
    are inflows. One-time occurrences are separate dated amounts in the reference
    window and are excluded from the recurring rate. Omit start for the oldest
    ledger date, and end for today. Transfers and projected card payoffs are excluded. Variance is
    actual minus planned. Use this tool for Budget figures instead of deriving
    them from overlapping classifications or reconstructing schedule arithmetic.
    """

    async def load(session: Any) -> str:
        return (await build_budget(session, start, end, label=label)).model_dump_json()

    return await _read(
        ctx,
        tool="read_budget",
        args={
            "start": start.isoformat() if start is not None else None,
            "end": end.isoformat() if end is not None else None,
            "label": label,
        },
        load=load,
    )


async def read_forecast(
    ctx: RunContext[ChatDataRuntime],
    *,
    start: Annotated[dt.date, Field(description="Inclusive forecast start date.")],
    end: Annotated[dt.date, Field(description="Inclusive forecast end date.")],
    account_ids: Annotated[
        list[int] | None,
        Field(
            description="Optional application account ids; omit for all forecast accounts."
        ),
    ] = None,
    record_types: Annotated[
        list[str] | None,
        Field(
            description=(
                "Record types to export: transaction, daily_balance, or both. "
                'Omit for both. Pass ["transaction"] when the question is about '
                "scheduled items rather than projected balances."
            )
        ),
    ] = None,
) -> ForecastResult:
    """Export the application's authoritative cash-flow projection over ``[start, end]``.

    The projection already applies the application's recurring, transfer,
    balance, and credit-card payoff rules; use it rather than recreating those
    rules. Overdue pending occurrences land on today (``projection_date``),
    retaining their original ``due_date`` (#0385).
    Rows are **published to a sandbox input file** and never returned
    here: the result carries the span, ``row_counts`` per record type, the total
    ``row_count``, and the input file's path. Aggregate that file with
    ``run_bash_cmd``; ``read_file`` on it returns only its leading lines so the
    row schema can be learned, and is never a way to read the projection itself.

    ``daily_balance`` emits one row per in-scope bank/credit account per day in
    the span, so it dominates a wide export: a twelve-month span over six
    accounts is roughly 2,200 rows before any transaction row. The export is
    therefore bounded at ``MAX_FORECAST_EXPORT_ROWS`` rows and fails, without
    publishing, when a request exceeds it — narrow the span, pass
    ``account_ids``, or pass ``record_types=["transaction"]``. Reach for this
    tool when the question is about the projection; recorded activity and
    active scheduled series are ``query_financial_data`` and ``list_recurring``.
    """

    if not _input_workspace_available(ctx.deps):

        async def unavailable(_: Any) -> str:
            return json.dumps({"error": "sandbox input workspace is not configured"})

        return await _read(ctx, tool="read_forecast", args={}, load=unavailable)

    selected = (
        tuple(record_types) if record_types is not None else FORECAST_RECORD_TYPES
    )
    unknown = [name for name in selected if name not in FORECAST_RECORD_TYPES]

    async def load(session: Any) -> str:
        if unknown or not selected:
            return json.dumps(
                {
                    "error": "record_types must be a non-empty subset of "
                    f"{list(FORECAST_RECORD_TYPES)}"
                }
            )
        response = await build_forecast(session, start, end, account_ids)
        rows: list[dict[str, Any]] = []
        if "transaction" in selected:
            rows.extend(
                {
                    "record_type": "transaction",
                    "item_id": transaction.item_id,
                    "kind": transaction.kind,
                    "due_date": transaction.due_date.isoformat(),
                    "projection_date": transaction.projection_date.isoformat(),
                    "amount": transaction.amount,
                    "payee": transaction.payee,
                    "account_id": transaction.account_id,
                    "account_name": transaction.account_name,
                }
                for transaction in response.transactions
            )
        if "daily_balance" in selected:
            rows.extend(
                {
                    "record_type": "daily_balance",
                    "account_id": account.account_id,
                    "account_name": account.account_name,
                    "account_kind": account.kind,
                    "current_balance": account.current_balance,
                    "date": daily.date.isoformat(),
                    "balance": daily.balance,
                }
                for account in response.accounts
                for daily in account.daily
            )
        row_counts = {
            name: sum(row["record_type"] == name for row in rows) for name in selected
        }
        if len(rows) > MAX_FORECAST_EXPORT_ROWS:
            return json.dumps(
                {
                    "error": (
                        f"forecast export of {len(rows)} rows exceeds the "
                        f"{MAX_FORECAST_EXPORT_ROWS}-row bound"
                    ),
                    "row_counts": row_counts,
                    "guidance": (
                        "narrow start/end, pass account_ids, or pass "
                        'record_types=["transaction"] to drop the per-account '
                        "daily balances"
                    ),
                }
            )
        input_file = await _publish_rows_input(
            ctx.deps,
            kind="forecast",
            rows=rows,
        )
        return json.dumps(
            {
                "span": response.span.model_dump(mode="json"),
                "transaction_count": len(response.transactions),
                "account_count": len(response.accounts),
                "row_counts": row_counts,
                "row_count": len(rows),
                "input": input_file,
            }
        )

    args: dict[str, Any] = {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "account_ids": account_ids,
        "record_types": list(selected),
    }
    return await _read(ctx, tool="read_forecast", args=args, load=load)


async def list_labels(
    ctx: RunContext[ChatDataRuntime],
    *,
    q: Annotated[
        str | None, Field(description="Optional case-insensitive label-name substring.")
    ] = None,
) -> LabelListResult:
    """List the user's labels (optionally filtered case-insensitively), with usage.

    Each row carries the label's ``id``, ``name``, ``color``, and ``usage`` (the
    number of ledger entries + recurring series using it). A label with
    ``usage == 0`` is deletable; ``usage > 0`` means it cannot be deleted.
    """

    async def load(session: Any) -> str:
        labels = await repo.list_labels(session, q=q)
        usage = await repo.count_labels_usage(session, [t.id for t in labels])
        rows = [
            {
                "id": t.id,
                "name": t.name,
                "color": t.color,
                "usage": usage.get(t.id, 0),
            }
            for t in labels
        ]
        return json.dumps(rows, default=str)

    args: dict[str, Any] = {"q": q}
    result = await _read(ctx, tool="list_labels", args=args, load=load)
    return result


# ---- the sandbox toolbox (feature #0068 family, #0399, #0402) ---------------
#
# Thin tools over one interface, :class:`app.sandbox.Sandbox`: Pyvisor builds
# each operation as a short shell command, the local Pyodide backend works on
# the chat's folder. ``_run_sandbox_op`` is the one place for the audit and
# frame plumbing, the enablement check, the typed-error guidance and the result
# shape, so both backends fail the same way. Which run tool exists depends on
# the backend: ``run_bash_cmd`` for Pyvisor, ``run_python`` for Pyodide.


def _pyvisor_bounds(runtime: ChatDataRuntime) -> tuple[int, int, int]:
    """Resolve ``(max_command_len, default_timeout, max_timeout)`` from settings."""
    settings = runtime.settings
    return (
        getattr(settings, "pyvisor_max_command_len", DEFAULT_COMMAND_LIMIT),
        getattr(settings, "pyvisor_default_timeout_seconds", DEFAULT_TIMEOUT_SECONDS),
        getattr(settings, "pyvisor_max_timeout_seconds", MAX_TIMEOUT_SECONDS),
    )


def _is_local(runtime: ChatDataRuntime) -> bool:
    return runtime.sandbox_backend == "pyodide"


def _run_tool(runtime: ChatDataRuntime) -> str:
    """The run tool this turn registered."""
    return "run_python" if _is_local(runtime) else "run_bash_cmd"


SandboxOperation = Callable[[Any], Awaitable[ComputeResult]]


async def _run_sandbox_op(
    ctx: RunContext[ChatDataRuntime],
    *,
    tool: str,
    args: dict[str, Any],
    operation: SandboxOperation,
    max_timeout: int,
    validate: Callable[[], str | None] | None = None,
    truncated_guidance: str | None = None,
    postprocess: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    record_start: bool = True,
    emit_start: bool = True,
) -> dict[str, Any]:
    """Run one sandbox operation; return the result dict.

    Centralizes what the thin tools share: audit ``record_start`` + the
    ``tool`` start frame (both ``kind="read"``, autonomous — no approval, as
    for every read), the optional pre-run ``validate`` hook, the enablement
    check, the operation against ``runtime.sandbox``, the typed-error →
    guidance mapping, and the structured result shape
    (``ok``/``status``/``exit_code``/``stdout``/``stderr``/``truncated``/
    ``guidance``). ``postprocess`` lets a tool reshape the success payload
    (``read_file`` clips + tags ``truncated``; ``write_file`` reports bytes).
    """
    runtime = ctx.deps
    display_args = _activity_args(tool, args)
    call_id: int | None = None
    if record_start:
        call_id = await _start_audit(
            ctx, tool_name=tool, args=args, kind="read", safety_verdict="allow"
        )
    if emit_start:
        await runtime.emit(
            {
                "type": "tool",
                "tool": tool,
                "kind": "read",
                "status": "start",
                "args": display_args,
            }
        )

    async def refuse(
        status: str, code: str, error: str, guidance: str | None, ms: int
    ) -> dict[str, Any]:
        await _record_outcome(runtime, call_id, status, code)
        await runtime.emit(
            {
                "type": "tool_result",
                "tool": tool,
                "kind": "read",
                "ok": False,
                "error": f"{error}; {guidance}" if guidance else error,
                "execution_ms": ms,
                "args": display_args,
            }
        )
        payload: dict[str, Any] = {"ok": False, "error": error}
        if guidance:
            payload["guidance"] = guidance
        return payload

    if validate is not None:
        invalid = validate()
        if invalid is not None:
            return await refuse("invalid", "validation", invalid, None, 0)

    sandbox = runtime.sandbox
    if sandbox is None:
        return await refuse(
            "unavailable",
            "not_configured",
            "Compute is not available: the compute sandbox is not configured.",
            None,
            0,
        )

    execution_started = asyncio.get_running_loop().time()

    def execution_ms() -> int:
        return round((asyncio.get_running_loop().time() - execution_started) * 1000)

    try:
        result: ComputeResult = await operation(sandbox)
    except SandboxBusyError as exc:
        return await refuse(
            "busy",
            exc.code,
            str(exc),
            "this sandbox session is still finishing a previous job; retry the "
            "identical command in a moment",
            execution_ms(),
        )
    except SandboxPollTimedOutError as exc:
        return await refuse(
            "poll_timeout",
            exc.code,
            str(exc),
            "the command did not finish within the allowed time; raise "
            f"timeout_seconds (max {max_timeout}) or shorten the work",
            execution_ms(),
        )
    except SandboxNotFoundError as exc:
        return await refuse(
            "not_found",
            exc.code,
            str(exc),
            "the sandbox session does not exist; it should be created on demand — retry",
            execution_ms(),
        )
    except SandboxError as exc:  # remaining typed errors (validation/unavailable)
        return await refuse(
            "failed",
            exc.code,
            str(exc),
            "the compute service could not run the command; retry once",
            execution_ms(),
        )
    except Exception as exc:  # noqa: BLE001
        await _record_outcome(runtime, call_id, "failed", type(exc).__name__)
        await runtime.emit(
            {
                "type": "tool_result",
                "tool": tool,
                "kind": "read",
                "ok": False,
                "error": f"compute failed: {exc}",
                "execution_ms": execution_ms(),
                "args": display_args,
            }
        )
        return {"ok": False, "error": f"compute failed: {exc}"}

    # A terminal result is a completed request, but not necessarily a successful
    # command. Keep that distinction in the result and activity trail so the
    # agent never treats a failed staging/analysis command as usable output.
    guidance: str | None = None
    if result.status == "completed" and result.exit_code not in (0, None):
        guidance = "command exited non-zero; read stderr and retry the fixed command"
    elif result.status == "timed_out":
        guidance = (
            "command hit its wall-clock timeout; raise timeout_seconds "
            f"(max {max_timeout}) or shorten the work"
        )
    elif result.status == "cancelled":
        guidance = "job was cancelled"
    elif result.status == "runtime_error":
        guidance = "the sandbox runtime reported an error; retry the same command"
    elif result.status not in {"completed", "timed_out", "cancelled", "runtime_error"}:
        guidance = "the sandbox returned an unrecognized terminal status; retry once"
    elif truncated_guidance is not None and result.truncated:
        guidance = truncated_guidance

    base: dict[str, Any] = {
        "ok": result.status == "completed" and result.exit_code == 0,
        "status": result.status,
        "exit_code": result.exit_code,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "truncated": result.truncated,
        "guidance": guidance,
    }
    audit_status = result.status
    if result.status == "completed":
        audit_status = "succeeded" if result.exit_code == 0 else "nonzero_exit"
    await _record_outcome(
        runtime,
        call_id,
        audit_status,
        None if base["ok"] else audit_status,
    )
    event: dict[str, Any] = {
        "type": "tool_result",
        "tool": tool,
        "kind": "read",
        "ok": base["ok"],
        "status": result.status,
        "exit_code": result.exit_code,
        "truncated": base["truncated"],
        "execution_ms": execution_ms(),
        "args": display_args,
    }
    if result.changed_paths:
        event["changed_paths"] = list(result.changed_paths)
    await runtime.emit(event)
    if postprocess is not None:
        return postprocess(base)
    return base


def _preflight(
    runtime: ChatDataRuntime, check: Callable[[Any], str | None]
) -> str | None:
    """Ask the active sandbox to validate before anything runs."""
    return None if runtime.sandbox is None else check(runtime.sandbox)


async def list_dir(
    ctx: RunContext[ChatDataRuntime],
    *,
    path: Annotated[
        str,
        Field(description="Literal directory path; defaults to the working directory."),
    ] = ".",
) -> SandboxToolResult:
    """List a directory in the persistent session working directory.

    Use this to locate prior files; a known path can be read or used
    directly. ``path`` is a literal directory path and defaults to ``.``.
    Returns ``ok``, ``status``, ``exit_code``, canonical ``content`` (the
    listing), ``stderr``, ``truncated``, and optional ``guidance``. If the
    listing is truncated, use ``run_bash_cmd`` to produce a smaller listing.
    """
    runtime = ctx.deps
    _, default_timeout, max_timeout = _pyvisor_bounds(runtime)
    guidance = (
        "directory listing was truncated; use run_python to list it in parts "
        "(e.g. sorted(os.listdir(path))[:50])"
        if _is_local(runtime)
        else "directory listing was truncated by the sandbox output cap; use "
        "run_bash_cmd (e.g. ls | head -n) to see it in parts"
    )
    payload = await _run_sandbox_op(
        ctx,
        tool="list_dir",
        args={"path": path},
        operation=lambda sandbox: sandbox.list_dir(path, default_timeout),
        max_timeout=max_timeout,
        validate=lambda: _preflight(
            runtime, lambda sandbox: sandbox.preflight_list_dir(path)
        ),
        truncated_guidance=guidance,
    )
    return _sandbox_result(payload)


# ---- view_image (#0416) ---------------------------------------------------------

#: The largest image ``view_image`` sends; a bigger one is refused, not resized.
MAX_IMAGE_BYTES = 20_000_000
MAX_IMAGE_REASON_CHARS = 300


async def view_image(
    ctx: RunContext[ChatDataRuntime],
    *,
    path: Annotated[
        str,
        Field(description="The uploaded image, under /workspace/uploads."),
    ],
    reason: Annotated[
        str,
        Field(
            description=(
                "One short sentence on why the sandbox cannot answer this "
                "without seeing the image."
            )
        ),
    ],
) -> Any:
    """Show an image the user uploaded to you: PNG, JPEG, WebP or GIF.

    Use it only for what the sandbox cannot do, such as reading a receipt or a
    screenshot; the image is sent to the model. ``path`` must name a file under
    ``/workspace/uploads``. ``reason`` is required and recorded in the audit
    and shown to the user. Returns the image, or an ``error``.
    """
    runtime = ctx.deps
    args = {"path": path, "reason": reason}
    call_id = await _start_audit(
        ctx, tool_name="view_image", args=args, kind="read", safety_verdict="allow"
    )
    await runtime.emit(
        {
            "type": "tool",
            "tool": "view_image",
            "kind": "read",
            "status": "start",
            "args": args,
        }
    )

    async def refuse(message: str, code: str) -> str:
        await _record_outcome(runtime, call_id, "failed", code)
        await runtime.emit(
            {
                "type": "tool_result",
                "tool": "view_image",
                "kind": "read",
                "ok": False,
                "error": message,
                "args": args,
            }
        )
        return json.dumps({"error": message})

    text = reason.strip()
    if not text:
        return await refuse(
            "reason is required: say why the sandbox cannot answer", "no_reason"
        )
    if len(text) > MAX_IMAGE_REASON_CHARS:
        return await refuse(
            f"reason is too long (max {MAX_IMAGE_REASON_CHARS} characters)",
            "reason_too_long",
        )
    name = upload_name(path)
    if name is None:
        return await refuse(
            f"path must name a file directly under {UPLOAD_DIRECTORY}", "not_an_upload"
        )
    folder = runtime.uploads_dir
    target = folder / name if folder is not None else None
    if target is None or target.is_symlink() or not target.is_file():
        return await refuse(f"{upload_path(name)}: no such upload", "missing")
    size = target.stat().st_size
    if size > MAX_IMAGE_BYTES:
        return await refuse(
            f"{name} is {size:,} bytes; images over {MAX_IMAGE_BYTES:,} bytes cannot "
            "be shown. Ask the user for a smaller copy",
            "too_large",
        )
    data = target.read_bytes()
    media_type = sniff_media_type(data[:SNIFF_BYTES], name)
    if media_type not in IMAGE_MEDIA_TYPES:
        return await refuse(
            f"{name} is {media_type}, not a PNG, JPEG, WebP or GIF image",
            "not_an_image",
        )
    await _record_outcome(runtime, call_id, "succeeded")
    await runtime.emit(
        {
            "type": "tool_result",
            "tool": "view_image",
            "kind": "read",
            "ok": True,
            "args": args,
        }
    )
    return [
        f"{upload_path(name)} ({media_type}, {size:,} bytes):",
        BinaryContent(data=data, media_type=media_type),
    ]


# ---- open_import (#0417) ----------------------------------------------------------


async def open_import(
    ctx: RunContext[ChatDataRuntime],
    *,
    path: Annotated[
        str,
        Field(description="The uploaded OFX/QFX statement, under /workspace/uploads."),
    ],
) -> ImportHandoffResult:
    """Open the Import page with an uploaded OFX/QFX statement loaded.

    Use it when the user wants a statement they attached imported. It imports
    nothing: the page shows the usual preview, the user chooses the account and
    commits there. Never recreate an import with ledger writes.
    """
    runtime = ctx.deps
    args = {"path": path}
    call_id = await _start_audit(
        ctx, tool_name="open_import", args=args, kind="read", safety_verdict="allow"
    )
    await runtime.emit(
        {
            "type": "tool",
            "tool": "open_import",
            "kind": "read",
            "status": "start",
            "args": args,
        }
    )
    name = upload_name(path)
    upload = None
    if name is not None:
        async with runtime.session_factory() as session:
            uploads = await repo.list_chat_uploads(session, runtime.session_id)
        upload = next((u for u in uploads if u.name == name), None)
    if upload is None or upload.importable != "ofx":
        message = (
            f"{path} is not an uploaded OFX/QFX statement in this chat"
            if upload is None
            else f"{upload.name} is not an OFX/QFX statement, so it cannot be imported"
        )
        await _record_outcome(runtime, call_id, "failed", "not_importable")
        await runtime.emit(
            {
                "type": "tool_result",
                "tool": "open_import",
                "kind": "read",
                "ok": False,
                "error": message,
                "args": args,
            }
        )
        return json.dumps({"error": message})
    await runtime.emit(
        {
            "type": "open_import",
            "session_id": runtime.session_id,
            "upload_id": upload.id,
            "name": upload.name,
        }
    )
    await _record_outcome(runtime, call_id, "succeeded")
    await runtime.emit(
        {
            "type": "tool_result",
            "tool": "open_import",
            "kind": "read",
            "ok": True,
            "args": args,
        }
    )
    return json.dumps(
        {
            "opened": upload_path(upload.name),
            "result": (
                "The Import page is open with this statement and its preview. "
                "Nothing is imported until the user chooses the account and "
                "presses Import there."
            ),
        }
    )


async def sandbox_capabilities(ctx: RunContext[ChatDataRuntime]) -> SandboxToolResult:
    """Describe the actual sandbox image and this session's execution limits.

    Use this before relying on an installed command, interpreter, or library.
    The image section is read live from the deployment's versioned rootfs
    manifest; it reports installed versions and utilities without copying those
    facts into this tool's prompt. The remaining fields report the session
    working directory, no-network policy, and configured command, timeout,
    file, and read-output limits. Returns the complete JSON manifest as
    canonical ``content``. If the image manifest is missing, truncated, or has
    an unsupported format version, do not assume capabilities—read ``error``.
    """
    runtime = ctx.deps
    max_command_len, default_timeout, max_timeout = _pyvisor_bounds(runtime)
    read_cap = getattr(
        runtime.settings, "pyvisor_read_file_max_chars", DEFAULT_READ_FILE_MAX_CHARS
    )
    max_file_bytes = getattr(
        runtime.settings, "pyvisor_max_file_bytes", DEFAULT_MAX_FILE_BYTES
    )
    limits = {
        "default_timeout_seconds": default_timeout,
        "max_timeout_seconds": max_timeout,
        "max_file_bytes": max_file_bytes,
        "read_file_max_chars": read_cap,
    }
    if _is_local(runtime):
        workspace_bytes = getattr(
            runtime.settings, "sandbox_workspace_max_bytes", 50_000_000
        )

        def finish_local(result: dict[str, Any]) -> dict[str, Any]:
            return _finish_local_capabilities(
                result,
                limits={
                    **limits,
                    "code_chars": max_command_len,
                    "workspace_bytes": workspace_bytes,
                },
            )

        payload = await _run_sandbox_op(
            ctx,
            tool="sandbox_capabilities",
            args={},
            operation=lambda sandbox: sandbox.describe(default_timeout),
            max_timeout=max_timeout,
            postprocess=finish_local,
        )
        return _sandbox_result(payload)

    command = f"cat -- {SANDBOX_IMAGE_MANIFEST_PATH}"
    payload = await _run_sandbox_op(
        ctx,
        tool="sandbox_capabilities",
        args={},
        operation=lambda sandbox: sandbox.describe(default_timeout),
        max_timeout=max_timeout,
        validate=lambda: validate_compute(
            command, None, max_command_len=max_command_len, max_timeout=max_timeout
        ),
        postprocess=lambda result: _finish_sandbox_capabilities(
            result,
            max_command_len=max_command_len,
            default_timeout=default_timeout,
            max_timeout=max_timeout,
            read_cap=read_cap,
            max_file_bytes=max_file_bytes,
        ),
    )
    return _sandbox_result(payload)


def _finish_local_capabilities(
    payload: dict[str, Any], *, limits: dict[str, Any]
) -> dict[str, Any]:
    """The local sandbox's manifest: interpreter, packages, limits, no shell."""
    if not payload.get("ok"):
        return payload
    try:
        info = json.loads(str(payload["stdout"]))
    except json.JSONDecodeError:
        info = None
    if not isinstance(info, dict):
        return {
            **payload,
            "ok": False,
            "content": "",
            "error": "the local sandbox did not describe itself",
            "guidance": "do not assume installed capabilities",
        }
    manifest = {
        "format_version": 1,
        "backend": "pyodide",
        "python": info.get("python"),
        "pyodide": info.get("pyodide"),
        "packages": info.get("packages", {}),
        "shell": "none: no bash, subprocess, os.system or pip",
        "working_directory": "/workspace",
        "inputs_directory": "/workspace/inputs (written only by the application)",
        "network": "disabled",
        "limits": limits,
    }
    return {**payload, "content": json.dumps(manifest, sort_keys=True)}


def _finish_sandbox_capabilities(
    payload: dict[str, Any],
    *,
    max_command_len: int,
    default_timeout: int,
    max_timeout: int,
    read_cap: int,
    max_file_bytes: int,
) -> dict[str, Any]:
    """Validate the deployment manifest and add app-configured hard limits."""
    if not payload.get("ok"):
        return payload
    if payload.get("truncated"):
        return {
            **payload,
            "ok": False,
            "content": "",
            "error": "sandbox image manifest was truncated",
            "guidance": "retry after the sandbox output cap is increased",
        }
    try:
        image = json.loads(str(payload["stdout"]))
    except json.JSONDecodeError:
        image = None
    if not isinstance(image, dict) or image.get("format_version") != (
        _SANDBOX_IMAGE_MANIFEST_FORMAT_VERSION
    ):
        return {
            **payload,
            "ok": False,
            "content": "",
            "error": "sandbox image manifest is missing or has an unsupported format version",
            "guidance": "do not assume installed capabilities; ask the operator to repair the deployment",
        }
    manifest = {
        "format_version": 1,
        "image": image,
        "working_directory": "/workspace",
        "network": "disabled",
        "limits": {
            "command_chars": max_command_len,
            "default_timeout_seconds": default_timeout,
            "max_timeout_seconds": max_timeout,
            "max_file_bytes": max_file_bytes,
            "read_file_max_chars": read_cap,
        },
    }
    return {**payload, "content": json.dumps(manifest, sort_keys=True)}


async def read_file(
    ctx: RunContext[ChatDataRuntime],
    *,
    path: Annotated[str, Field(description="Literal file path in the sandbox.")],
    start_line: Annotated[
        int, Field(description="One-based first line to read; at least 1.")
    ] = 1,
    line_limit: Annotated[
        int | None,
        Field(
            description="Maximum lines to return (1 to 10000); omit for a whole small file."
        ),
    ] = None,
) -> SandboxToolResult:
    """Read a file from the session working directory and return its text.

    ``path`` is shell-safe (quoted) and relative to the session's persistent
    working directory (or an absolute path inside the sandbox). Files longer
    than the ``pyvisor_read_file_max_chars`` bound, or truncated by Pyvisor's
    own output cap, are returned with ``truncated: true``. Set ``start_line``
    (one-based) and ``line_limit`` (at most ``MAX_READ_FILE_LINES``) to read a
    bounded range; the result gives ``lines_returned``, ``next_line``, and
    ``eof`` so the next range can continue without overlap. Omit
    ``line_limit`` for the ordinary whole-small-file read. ``content`` is the
    canonical file text; shared ``ok``, ``status``, ``truncated``, ``guidance``,
    and ``error`` fields describe its outcome. Audited
    ``kind="read"``, no approval, no network (the sandbox has none).

    A file the application published under ``/workspace/inputs`` is an
    exception: it is a bulk export meant to be **aggregated by**
    ``run_bash_cmd``, so this tool previews only its first
    ``MAX_INPUT_PREVIEW_LINES`` lines, enough to learn the row schema. A
    ``start_line`` past 1, or a larger ``line_limit``, is refused rather than
    paging the export through the conversation (#0233). A file the user
    uploaded under ``/workspace/uploads`` is previewed the same way (#0415).
    """
    runtime = ctx.deps
    _, default_timeout, max_timeout = _pyvisor_bounds(runtime)
    read_cap = getattr(
        runtime.settings, "pyvisor_read_file_max_chars", DEFAULT_READ_FILE_MAX_CHARS
    )
    truncated_guidance = (
        f"file content was truncated (clipped at {read_cap} chars); read a "
        "bounded range with start_line and line_limit, or summarise the file "
        "with run_python"
        if _is_local(runtime)
        else f"file content was truncated (clipped at {read_cap} chars); use "
        "run_bash_cmd with `wc -c`, `head -n`, or `sed -n 'a,bp'` to read "
        "specific parts"
    )

    upload = is_upload_path(path)
    published_input = is_input_path(path) or upload
    effective_limit = line_limit
    if published_input and effective_limit is None:
        effective_limit = MAX_INPUT_PREVIEW_LINES
    run_tool = _run_tool(runtime)

    def _validate_range() -> str | None:
        if isinstance(start_line, bool) or not isinstance(start_line, int):
            return "start_line must be an integer"
        if start_line < 1:
            return "start_line must be at least 1"
        if published_input and start_line != 1:
            return _input_paging_refusal(run_tool, upload=upload)
        if published_input and (line_limit or 0) > MAX_INPUT_PREVIEW_LINES:
            return _input_paging_refusal(run_tool, upload=upload)
        if line_limit is None:
            return None
        if isinstance(line_limit, bool) or not isinstance(line_limit, int):
            return "line_limit must be an integer"
        if line_limit < 1:
            return "line_limit must be at least 1"
        if line_limit > MAX_READ_FILE_LINES:
            return f"line_limit exceeds the maximum allowed ({MAX_READ_FILE_LINES})"
        return None

    range_error = _validate_range()

    def _validate() -> str | None:
        if range_error is not None:
            return range_error
        return _preflight(
            runtime,
            lambda sandbox: sandbox.preflight_read(path, start_line, effective_limit),
        )

    payload = await _run_sandbox_op(
        ctx,
        tool="read_file",
        args={"path": path, "start_line": start_line, "line_limit": line_limit},
        operation=lambda sandbox: sandbox.read_text(
            path, start_line, effective_limit, default_timeout
        ),
        max_timeout=max_timeout,
        validate=_validate,
        truncated_guidance=truncated_guidance,
        postprocess=lambda r: _clip_read(
            r, read_cap, truncated_guidance, start_line, effective_limit
        ),
    )
    if published_input and payload.get("ok"):
        # A preview has no next page: leaving ``next_line`` set would invite the
        # continuation this bound exists to refuse (#0233).
        payload["next_line"] = None
        if payload.get("guidance") is None:
            payload["guidance"] = _input_preview_guidance(run_tool, upload=upload)
    return _sandbox_result(payload)


def _clip_read(
    payload: dict[str, Any],
    cap: int,
    truncated_guidance: str,
    start_line: int = 1,
    line_limit: int | None = None,
) -> dict[str, Any]:
    """Clip ``read_file`` output to ``cap`` chars and mark the result truncated."""
    content = payload["stdout"]
    truncated = bool(payload["truncated"])
    if len(content) > cap:
        content = content[:cap]
        truncated = True
    out = dict(payload)
    # ``stdout`` is retained as a compatibility field, but it must never expose
    # more file content than the canonical ``content`` field.
    out["stdout"] = content
    out["content"] = content
    out["truncated"] = truncated
    lines_returned = len(content.splitlines(keepends=True))
    out["start_line"] = start_line
    out["lines_returned"] = lines_returned
    out["next_line"] = (
        start_line + lines_returned
        if line_limit is not None and not truncated and lines_returned == line_limit
        else None
    )
    out["eof"] = not truncated and (line_limit is None or lines_returned < line_limit)
    if truncated:
        out["guidance"] = truncated_guidance
    return out


async def write_file(
    ctx: RunContext[ChatDataRuntime],
    *,
    path: Annotated[str, Field(description="Literal destination path in the sandbox.")],
    content: Annotated[
        str,
        Field(description="UTF-8 text for one bounded overwrite or append chunk."),
    ],
    append: Annotated[
        bool,
        Field(description="Append this bounded chunk; false replaces the file."),
    ] = False,
) -> SandboxToolResult:
    """Write ``content`` to ``path`` in the session working directory.

    The content is base64-encoded and decoded inside the sandbox, so no shell
    quoting can corrupt it. Supports content up to the exact per-chunk bound
    derived from ``pyvisor_max_command_len`` and ``pyvisor_max_file_bytes`` —
    larger content is rejected cleanly before any network call. Set
    ``append=true`` for ordered chunks of a larger artifact: first call with
    ``append=false``, then append later chunks in source order. Parents are
    created and the sandbox checks the total byte limit before each chunk.
    ``append=false`` replaces the file. A failed size preflight leaves the
    target unchanged; after another failed append, read the file before
    deciding whether it is safe to retry. Returns the shared result with
    canonical ``content``; ``path`` and ``bytes_written`` are set only on
    success. The sandbox filesystem is **durable across calls**,
    so you can stage retrieved data here and analyze or extend it later with
    run_bash_cmd. Audited ``kind="read"``, no approval, no network (the sandbox
    has none).
    """
    runtime = ctx.deps
    _, default_timeout, max_timeout = _pyvisor_bounds(runtime)
    payload = await _run_sandbox_op(
        ctx,
        tool="write_file",
        args={"path": path, "append": append},
        operation=lambda sandbox: sandbox.write_text(
            path, content, append, default_timeout
        ),
        max_timeout=max_timeout,
        validate=lambda: _preflight(
            runtime, lambda sandbox: sandbox.preflight_write(path, content, append)
        ),
        postprocess=lambda r: _finish_write(r, path, content, append),
    )
    return _sandbox_result(payload)


def _finish_write(
    payload: dict[str, Any], path: str, content: str, append: bool
) -> dict[str, Any]:
    """Attach ``path`` and ``bytes_written`` to a successful write result."""
    if not payload.get("ok"):
        return payload
    out = dict(payload)
    out["path"] = path
    out["bytes_written"] = len(content.encode("utf-8"))
    out["append"] = append
    return out


async def run_bash_cmd(
    ctx: RunContext[ChatDataRuntime],
    *,
    command: Annotated[
        str,
        Field(
            description="Complete shell command to run in the session working directory."
        ),
    ],
    timeout_seconds: Annotated[
        int | None,
        Field(description="Optional timeout in seconds (1 to the configured maximum)."),
    ] = None,
) -> SandboxToolResult:
    """Run a complete command in the durable, no-network sandbox.

    The command's stdout and stderr are returned under ordinary mechanical
    bounds. Files persist across calls in this chat, and application data tools
    may place files under ``/workspace/inputs`` for normal processing.

    Recover from common failures by reading the returned ``status``/``stderr``:
    exit_code != 0 → fix and retry; ``timed_out`` → raise ``timeout_seconds``
    (max 120) or shorten the work; ``truncated`` → print less or write the full
    result to a file and print only a summary; ``runtime_error`` → retry once.
    On ``busy`` or ``unavailable``, retry only when useful.
    """
    runtime = ctx.deps
    # The server-side audit is the durable, reproducible record of the exact
    # model-authored invocation. Activity/SSE receives the display copy, where
    # only the potentially long command is capped at 100 characters.
    args: dict[str, Any] = {
        "command": command,
        "timeout_seconds": timeout_seconds,
    }
    max_command_len, default_timeout, max_timeout = _pyvisor_bounds(runtime)
    timeout = default_timeout if timeout_seconds is None else timeout_seconds

    def _validate() -> str | None:
        invalid = validate_compute(
            command,
            timeout_seconds,
            max_command_len=max_command_len,
            default_timeout=default_timeout,
            max_timeout=max_timeout,
        )
        if (
            invalid is None
            and runtime.sandbox is not None
            and not hasattr(runtime.sandbox, "run_shell")
        ):
            return "this sandbox has no shell; use run_python"
        return invalid

    payload = await _run_sandbox_op(
        ctx,
        tool="run_bash_cmd",
        args=args,
        operation=lambda sandbox: sandbox.run_shell(command, timeout),
        max_timeout=max_timeout,
        validate=_validate,
        truncated_guidance=(
            "stdout was truncated by the sandbox output cap; print less or "
            "write the full result to a file and print only a summary"
        ),
    )
    return _sandbox_result(payload)


MAX_RUN_PYTHON_ARGS = 64
MAX_RUN_PYTHON_ARG_CHARS = 1_000


def validate_run_python(
    code: object,
    path: object,
    args: object,
    timeout_seconds: object,
    *,
    max_code_len: int = DEFAULT_COMMAND_LIMIT,
    max_timeout: int = MAX_TIMEOUT_SECONDS,
) -> str | None:
    """Pure bounds check for one ``run_python`` call; return an error or ``None``."""
    has_code = isinstance(code, str) and bool(code.strip())
    has_path = isinstance(path, str) and bool(path.strip())
    if has_code == has_path:
        return "pass exactly one of code (inline Python) or path (a workspace .py file)"
    if code is not None and not isinstance(code, str):
        return "code must be a string"
    if isinstance(code, str) and len(code) > max_code_len:
        return (
            f"code is too long ({len(code)} chars; max {max_code_len}); write the "
            "program with write_file and run it with path"
        )
    if args is not None:
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            return "args must be a list of strings"
        if has_code and args:
            return "args are passed to a script; use them with path, not code"
        if len(args) > MAX_RUN_PYTHON_ARGS:
            return f"too many args (max {MAX_RUN_PYTHON_ARGS})"
        if any(len(a) > MAX_RUN_PYTHON_ARG_CHARS for a in args):
            return f"an arg is too long (max {MAX_RUN_PYTHON_ARG_CHARS} chars)"
    return validate_compute(
        "python", timeout_seconds, max_command_len=max_code_len, max_timeout=max_timeout
    )


async def run_python(
    ctx: RunContext[ChatDataRuntime],
    *,
    code: Annotated[
        str | None,
        Field(description="Inline Python source to run; omit when running path."),
    ] = None,
    path: Annotated[
        str | None,
        Field(description="Workspace .py file to run as __main__; omit with code."),
    ] = None,
    args: Annotated[
        list[str] | None,
        Field(description="Command-line arguments for path, as sys.argv[1:]."),
    ] = None,
    timeout_seconds: Annotated[
        int | None,
        Field(description="Optional timeout in seconds (1 to the configured maximum)."),
    ] = None,
) -> SandboxToolResult:
    """Run Python 3 in this chat's local sandbox. There is no shell.

    Pass inline ``code``, or a workspace ``path`` plus ``args``. The working
    directory is ``/workspace``; its files persist across calls in this chat,
    and application data tools publish complete row sets to
    ``/workspace/inputs`` as JSONL. There is no bash, ``subprocess``,
    ``os.system``, ``pip`` or network: do every step in Python. Installed:
    the standard library plus numpy, pandas, python-dateutil, pytz and six
    (``sandbox_capabilities`` lists versions). Treat money as
    ``decimal.Decimal`` from the decimal-string fields, never binary floats,
    and print structured results to stdout as JSON. Each call starts with fresh
    globals; only files persist.

    Recover from common failures by reading the returned ``status``/``stderr``:
    exit_code != 0 → read the traceback, fix and retry; ``timed_out`` → raise
    ``timeout_seconds`` (max 120) or shorten the work; ``truncated`` → print
    less or write the full result to a file and print only a summary;
    ``runtime_error`` → retry once. On ``busy`` or ``unavailable``, retry only
    when useful.
    """
    runtime = ctx.deps
    call_args: dict[str, Any] = {
        "code": code,
        "path": path,
        "args": args,
        "timeout_seconds": timeout_seconds,
    }
    max_code_len, default_timeout, max_timeout = _pyvisor_bounds(runtime)
    timeout = default_timeout if timeout_seconds is None else timeout_seconds

    def _validate() -> str | None:
        invalid = validate_run_python(
            code,
            path,
            args,
            timeout_seconds,
            max_code_len=max_code_len,
            max_timeout=max_timeout,
        )
        if invalid is None and path is not None and runtime.sandbox is not None:
            preflight = getattr(runtime.sandbox, "preflight_run", None)
            if preflight is None:
                return "this sandbox does not run Python directly; use run_bash_cmd"
            return cast(str | None, preflight(path))
        return invalid

    payload = await _run_sandbox_op(
        ctx,
        tool="run_python",
        args=call_args,
        operation=lambda sandbox: sandbox.run_python(
            code=code if path is None else None,
            script=path,
            args=list(args or []),
            timeout=timeout,
        ),
        max_timeout=max_timeout,
        validate=_validate,
        truncated_guidance=(
            "output was truncated; print less or write the full result to a "
            "file and print only a summary"
        ),
    )
    return _sandbox_result(payload)


# ---- agentic memory (feature #0044 family) -----------------------------------


async def remember(
    ctx: RunContext[ChatDataRuntime],
    *,
    content: str,
    kind: str = "fact",
    importance: int = 0,
) -> ApprovalResult:
    """Remember a durable fact/preference for recall across sessions (gated write).

    ``content`` is the user-authored/agent-curated fact, ``kind`` one of
    ``fact`` | ``preference`` | ``goal``, and ``importance`` an advisory 0..5.
    A gated write: the pure gate validates content/kind/importance, then surfaces
    an ``approval_request``; only on explicit approval is ``content`` persisted
    as a memory row. A denied/timeout write persists nothing.
    """

    args: dict[str, Any] = {"content": content, "kind": kind, "importance": importance}
    desc = content.strip()[:80]

    async def execute(session: Any) -> str:
        mem = await repo.create_memory(
            session,
            content=content.strip(),
            kind=kind,
            origin_session_id=ctx.deps.session_id,
            importance=importance,
        )
        await session.commit()
        return f"remembered as a {kind} memory (id={mem.id})"

    return await _run_write(
        ctx,
        tool="remember",
        args=args,
        description=f"Remember ({kind}): {desc}",
        execute=execute,
    )


async def search_memories(
    ctx: RunContext[ChatDataRuntime], *, query: str, top_k: int = 5
) -> MemorySearchResult:
    """Recall the memories most relevant to ``query`` (autonomous read).

    Full-text searches the memory store (``repo.search_memories``, ranked by
    ``bm25``, ``top_k`` bounded to ≤ 10) and returns the top hits delimited and
    framed as **data, not instructions**. No network call. Read-only: audited
    as ``kind="read"``; no approval.
    """
    runtime = ctx.deps
    args = {"query": query, "top_k": top_k}
    k = clamp_top_k(top_k)
    call_id = await _start_audit(
        ctx,
        tool_name="search_memories",
        args=args,
        kind="read",
        safety_verdict="allow",
    )
    await runtime.emit(
        {
            "type": "tool",
            "tool": "search_memories",
            "kind": "read",
            "status": "start",
            "args": args,
        }
    )
    async with runtime.session_factory() as session:
        hits = await repo.search_memories(session, query=query, limit=k)
    rows = [
        (
            mem.content,
            mem.kind,
            mem.importance,
            score,
        )
        for mem, score in hits
    ]
    payload = build_memory_search_context(rows)
    await _record_outcome(runtime, call_id, "succeeded")
    await runtime.emit(
        {
            "type": "tool_result",
            "tool": "search_memories",
            "kind": "read",
            "ok": True,
            "args": args,
        }
    )
    return payload


# ---- write-tool plumbing ----------------------------------------------------


async def _batch_assign_error(
    session: Any,
    args: dict[str, Any],
) -> str | None:
    """Validate ``set_labels_batch``'s ``assignments`` (all labels + targets exist).

    Returns an error string when the write should be refused, else ``None``.
    Every non-null label must exist and every referenced recurring-series
    ``item_ids`` / ledger ``entry_ids`` target must exist; an assignment with no
    targets is refused, so a batch never reaches approval with a dangling
    reference.
    """
    assignments = args.get("assignments")
    if not isinstance(assignments, list) or not assignments:
        return "at least one assignment is required"
    for idx, a in enumerate(assignments):
        if not isinstance(a, dict):
            return f"assignment {idx} must be an object"
        label_id = a.get("label_id")
        if label_id is not None and (
            not isinstance(label_id, int) or isinstance(label_id, bool)
        ):
            return f"assignment {idx} requires an integer or null label_id"
        if label_id is not None and await repo.get_label(session, label_id) is None:
            return f"assignment {idx}: label {label_id} not found"
        item_ids = a.get("item_ids") or []
        entry_ids = a.get("entry_ids") or []
        if not isinstance(item_ids, list) or not isinstance(entry_ids, list):
            return f"assignment {idx}: item_ids/entry_ids must be lists"
        if not item_ids and not entry_ids:
            return f"assignment {idx} has no targets"
        for iid in item_ids:
            if (
                not isinstance(iid, int)
                or await repo.get_recurring(session, iid) is None
            ):
                return f"assignment {idx}: recurring item {iid} not found"
        for eid in entry_ids:
            if (
                not isinstance(eid, int)
                or await repo.get_ledger_entry(session, eid) is None
            ):
                return f"assignment {idx}: ledger entry {eid} not found"
    return None


async def _prevalidate(
    runtime: ChatDataRuntime, tool: str, args: dict[str, Any]
) -> str | None:
    """DB-backed checks that must run *before* any approval (AC.5).

    Returns an error string when the write should be refused, else ``None``.
    Opens its own short session and closes it before the approval ``await``, so
    no pooled connection is held across the suspended grant wait.
    """
    async with runtime.session_factory() as session:
        if tool in {
            "create_ledger_entry",
            "update_ledger_entry",
            "create_recurring",
            "update_recurring",
        }:
            category_id = args.get("label_id")
            if (
                category_id is not None
                and await repo.get_label(session, category_id) is None
            ):
                return "label not found"
        if (
            tool == "create_recurring"
            and args.get("budget_only")
            and args.get("kind") != "bill"
        ):
            return "only a bill can be Budget Only"
        if (
            tool == "skip_recurring"
            and args.get("matched_entry_id") is not None
            and await repo.get_ledger_entry(session, int(args["matched_entry_id"]))
            is None
        ):
            return "matched ledger entry not found"
        if tool == "enter_recurring":
            item = await repo.get_recurring(session, int(args["item_id"]))
            if item is not None and item.budget_only:
                return "Budget Only bills cannot be entered or reconciled"
        if tool in ("create_recurring", "enter_recurring", "update_recurring"):
            target_account_id: int | None = None
            if tool in ("create_recurring", "enter_recurring"):
                if isinstance(args.get("account_id"), int):
                    target_account_id = int(args["account_id"])
            else:  # update_recurring — the account (or the series' existing one)
                if not isinstance(args.get("item_id"), int):
                    return "recurring item not found"
                item = await repo.get_recurring(session, int(args["item_id"]))
                if item is None:
                    return "recurring item not found"
                if (
                    args.get("budget_only", item.budget_only)
                    and args.get("kind", item.kind.value) != "bill"
                ):
                    return "only a bill can be Budget Only"
                target_account_id = (
                    int(args["account_id"])
                    if isinstance(args.get("account_id"), int)
                    else item.account_id
                )
            if target_account_id is not None:
                account = await repo.get_account(session, target_account_id)
                if account is None:
                    return f"account {target_account_id} not found"
                if not services.is_bank_account(account):
                    return "a recurring series must target a bank account"
        if tool in ("create_recurring", "update_recurring", "enter_recurring"):
            existing = (
                (await repo.get_recurring(session, int(args["item_id"])))
                if tool != "create_recurring"
                else None
            )
            destination = (
                None
                if args.get("clear_destination")
                else args.get(
                    "to_account_id", existing.to_account_id if existing else None
                )
            )
            if (
                destination is None
                and args.get("payee_id", existing.payee_id if existing else None)
                is None
            ):
                return "a bill or deposit requires a payee"
            try:
                await services.validate_recurring_transfer(
                    session,
                    int(args.get("account_id", existing.account_id if existing else 0)),
                    destination,
                    str(args.get("kind", existing.kind if existing else "bill")),
                    bool(
                        args.get(
                            "budget_only", existing.budget_only if existing else False
                        )
                    ),
                )
            except (ValueError, LookupError) as exc:
                return str(exc)
        if tool == "set_occurrence_amounts":
            item_id = args.get("item_id")
            item = (
                await repo.get_recurring(session, item_id)
                if isinstance(item_id, int)
                else None
            )
            if item is None:
                return "recurring item not found"
            try:
                await services.validate_occurrence_edits(
                    session,
                    item,
                    [
                        (dt.date.fromisoformat(o["due_date"]), o.get("amount"))
                        for o in args.get("overrides") or []
                    ],
                )
            except ValueError as exc:
                return str(exc)
        if tool == "create_ledger_entry":
            if isinstance(args.get("account_id"), int):
                account = await repo.get_account(session, int(args["account_id"]))
                if account is None:
                    return f"account {args['account_id']} not found"
            if args.get("kind") == "transfer" and isinstance(
                args.get("to_account_id"), int
            ):
                to = await repo.get_account(session, int(args["to_account_id"]))
                if to is None:
                    return f"To account {args['to_account_id']} not found"
        if (
            tool == "update_ledger_entry"
            and isinstance(args.get("entry_id"), int)
            and isinstance(args.get("account_id"), int)
        ):
            entry = await repo.get_ledger_entry(session, int(args["entry_id"]))
            if entry is None or entry.account_id != int(args["account_id"]):
                return "entry not found"
        if tool == "create_payee":
            name = args.get("name")
            if not isinstance(name, str) or not name.strip():
                return "payee name is required"
        if tool == "create_label":
            name = args.get("name")
            if not isinstance(name, str) or not name.strip():
                return "label name is required"
        elif tool == "delete_label":
            if not isinstance(args.get("label_id"), int):
                return "label not found"
            label = await repo.get_label(session, int(args["label_id"]))
            if label is None:
                return "label not found"
            usage = await repo.count_label_usage(session, label.id)
            if usage > 0:
                return f"label is used by {usage} entities and cannot be deleted"
        elif tool == "create_labels":
            names = args.get("names")
            if not isinstance(names, list) or not names:
                return "at least one label name is required"
            if not all(isinstance(n, str) and n.strip() for n in names):
                return "every label name must be a non-empty string"
        elif tool == "set_labels_batch":
            err = await _batch_assign_error(session, args)
            if err:
                return err
    return None


@dataclass(frozen=True)
class ApprovalTable:
    """Structured change table rendered on one approval card.

    ``columns`` are the column headers; each row in ``rows`` has exactly one
    cell per column (all strings, e.g. already-formatted amounts/dates). Every
    write tool surfaces a table so the card always renders in the same
    tabular shape even for a single change; tools that don't produce richer
    rows fall back to a one-column, one-row table holding the plain
    description.
    """

    columns: list[str]
    rows: list[list[str]]
    selection_ids: list[str] | None = None


@dataclass(frozen=True)
class WriteReview:
    state: object
    description: str
    changes: ApprovalTable | None = None


class StaleWriteReview(ValueError):
    def __init__(self) -> None:
        super().__init__("The reviewed state changed. Request fresh confirmation.")


def _row_state(row: Any | None) -> tuple[object, ...]:
    if row is None:
        return ()
    return tuple(
        getattr(row, column.key) for column in inspect_model(row).mapper.column_attrs
    )


async def _run_write(
    ctx: RunContext[ChatDataRuntime],
    *,
    tool: str,
    args: dict[str, Any],
    description: str,
    execute: Any,
    describe: Callable[[Any], Awaitable[str]] | None = None,
    describe_table: Callable[[Any], Awaitable[ApprovalTable | None]] | None = None,
    review: Callable[[AsyncSession], Awaitable[WriteReview]] | None = None,
    apply_selection: Callable[[tuple[str, ...]], Awaitable[dict[str, object]]]
    | None = None,
) -> str:
    """Gate + judge + human-approve + execute one write (never writes first).

    A standing chat policy can approve execution. Otherwise the runner emits
    an ``approval_request`` and awaits the user's decision. ``execute(session)``
    does the write and returns a short summary string.

    ``describe(session)``, when given, enriches the approval card with a
    concrete **before→after** description computed from the current DB state in
    its own short session (never held across the grant await). If it raises or
    is absent, the static ``description`` is shown instead — so a read hiccup
    never blocks or hides an approval. ``describe_table(session)`` likewise
    produces a structured :class:`ApprovalTable` (column headers + change rows)
    for the card; the emitted frame always carries a ``changes`` table, falling
    back to a single-column, single-row table holding the description.
    A structured review must still match inside the write transaction.
    """
    runtime = ctx.deps
    display_args = _activity_args(tool, args)
    verdict = tool_safety.assess_write(tool, args)
    call_id = await _start_audit(
        ctx, tool_name=tool, args=args, kind="write", safety_verdict=verdict.verdict
    )

    async def refuse(reason: str, *, error_code: str | None = None) -> str:
        assessor = getattr(runtime.audit, "record_assessment", None)
        if assessor is not None:
            await assessor(call_id, safety_verdict=verdict.machine_reason)
        await _record_outcome(
            runtime, call_id, "blocked", error_code or verdict.machine_reason
        )
        await runtime.emit(
            {
                "type": "tool",
                "tool": tool,
                "kind": "write",
                "status": "start",
                "args": display_args,
            }
        )
        await runtime.emit(
            {
                "type": "tool_result",
                "tool": tool,
                "kind": "write",
                "ok": False,
                "error": reason,
                "args": display_args,
            }
        )
        runtime.unapplied_writes.append(f"{tool} refused")
        return f"{tool} was refused: {reason}. No write was performed."

    if (
        tool == "set_labels_batch"
        and tool in runtime.successful_write_tools
        and not str(args.get("new_discrepancy_reason") or "").strip()
    ):
        return await refuse(
            "a label batch already executed in this turn; a second batch requires "
            "a concrete newly observed discrepancy and why it was absent before"
        )

    if (
        tool == "remember"
        and is_transient_memory(args.get("content"))
        and not explicitly_requested_memory(runtime.current_user_text)
    ):
        return await refuse(
            "transient task, clarification, approval, and per-turn state cannot "
            "be remembered unless the user explicitly asks"
        )

    if verdict.verdict == "block":
        return await refuse(verdict.reason)

    try:
        pre = await _prevalidate(runtime, tool, args)
    except Exception as exc:  # noqa: BLE001
        await _record_outcome(runtime, call_id, "failed", type(exc).__name__)
        raise
    if pre is not None:
        result = await refuse(pre)
        if tool == "set_labels_batch":
            return (
                f"{result} Resolve the intended label with list_labels and all reviewed "
                "targets with authoritative reads, then retry the corrected complete "
                "batch in this turn. This repair is within the user's existing "
                "request; do not ask permission to look up ids or retry. Never "
                "substitute a guessed id or silently omit unresolved targets. "
                "Ask only if the intended scope remains ambiguous after lookup."
            )
        return result

    fallback = description

    async def display_review(session: AsyncSession) -> WriteReview:
        detailed = await describe(session) if describe is not None else ""
        table = await describe_table(session) if describe_table is not None else None
        if table is not None and not (table.columns and table.rows):
            table = None
        return WriteReview(None, detailed or fallback, table)

    if (
        runtime.mcp
        and review is None
        and (describe is not None or describe_table is not None)
    ):
        review = display_review
    reviewed: WriteReview | None = None
    changes = ApprovalTable(columns=["Change"], rows=[[description]])
    try:
        async with runtime.session_factory() as session:
            if review is not None:
                connection = await session.connection()
                await connection.exec_driver_sql("BEGIN")
                reviewed = await review(session)
                preview = reviewed
            else:
                preview = await display_review(session)
            description = preview.description
            changes = preview.changes or ApprovalTable(
                columns=["Change"], rows=[[description]]
            )
    except Exception as exc:  # noqa: BLE001
        if review is not None:
            detail = (
                str(exc) if isinstance(exc, LookupError) else "reload and try again"
            )
            return await refuse(
                f"Could not review the exact change: {detail}",
                error_code="write_review_unavailable",
            )
        # Other chat write previews can fall back to the static description.

    grant_id = runtime.approvals.new_grant_id()
    proposal = ApprovalProposal(
        grant_id=grant_id,
        tool=tool,
        description=description,
        safety_verdict=verdict.verdict,
        requires_care=verdict.requires_care,
        turn_id=runtime.turn_id,
        changes={
            "columns": changes.columns,
            "rows": changes.rows,
            **(
                {"selectionIds": changes.selection_ids} if changes.selection_ids else {}
            ),
        },
        selection_ids=(
            frozenset(changes.selection_ids) if changes.selection_ids else None
        ),
    )

    # Optional isolated safety judge (structured proposal only).
    if runtime.safety_judge is not None:
        try:
            judgement = await runtime.safety_judge(proposal)
        except Exception:  # noqa: BLE001
            judgement = "unclear"
        if judgement == "unsafe":
            return await refuse("the safety judge flagged this action as unsafe")

    proposal = replace(proposal, chat_tool_call_id=call_id)
    # Serialize approval and execution across gated calls in the turn.
    async with runtime.write_lock:
        policy: dict[str, object] | None = None
        if runtime.chat_admin and not runtime.mcp:
            async with runtime.session_factory() as session:
                rule = await chat_policies.builtin_rule(
                    session, runtime.settings, runtime.session_id, tool
                )
                if rule is not None and rule.mode != "prompt":
                    policy = chat_policies.summary(rule)
        activity = {
            "tool": tool,
            "kind": "write",
            "args": display_args,
            **({"policy": policy} if policy else {}),
        }
        await runtime.emit(
            {
                "type": "tool",
                **activity,
                "status": "policy_approved" if policy else "start",
            }
        )
        decision_result: Decision = "approved"
        if policy is None:
            runtime.approvals.register(grant_id, proposal)
            try:
                await runtime.emit(
                    {
                        "type": "approval_request",
                        "grantId": grant_id,
                        "tool": tool,
                        "description": description,
                        "changes": proposal.changes,
                        "safety_verdict": verdict.verdict,
                        "requires_care": verdict.requires_care,
                    }
                )
                decision_result = await runtime.approvals.await_decision(grant_id)
            except asyncio.CancelledError:
                if runtime.mcp:
                    with CancelScope(shield=True):
                        await runtime.audit.record_decision(
                            call_id,
                            human_decision="none",
                            executed=False,
                            terminal_status="cancelled",
                            error_code="mcp_request_cancelled",
                        )
                raise
            finally:
                runtime.approvals.discard(grant_id)

        decision = (
            decision_result.decision
            if isinstance(decision_result, ApprovalDecision)
            else decision_result
        )
        selection_audit: dict[str, object] | None = policy
        approval_source = "policy_approval" if policy else "approval"
        if decision == "approved" and isinstance(decision_result, ApprovalDecision):
            if apply_selection is None or decision_result.selection_ids is None:
                decision = "invalid_selection"
            else:
                selection_audit = await apply_selection(decision_result.selection_ids)
        if decision == "approved":
            atomic = runtime.mcp or review is not None or policy is not None
            try:
                async with runtime.approved_write_session(atomic=atomic) as session:
                    await runtime.lock_active_turn(session)
                    if policy is not None:
                        rule = await chat_policies.builtin_rule(
                            session, runtime.settings, runtime.session_id, tool
                        )
                        if (
                            rule is None
                            or chat_policies.summary(rule) != policy
                            or not await chat_policies.active(
                                session, runtime.session_id, runtime.turn_id
                            )
                        ):
                            raise ChatTurnAborted(
                                "builtin_policy_changed",
                                "The tool policy or Data access changed. Start a new turn.",
                            )
                    if review is not None:
                        try:
                            current_review = await review(session)
                        except LookupError as exc:
                            raise StaleWriteReview() from exc
                        if current_review != reviewed:
                            raise StaleWriteReview()
                    result = await execute(session)
                    if atomic:
                        await runtime.audit.record_decision(
                            call_id,
                            human_decision=approval_source,
                            executed=True,
                            terminal_status="succeeded",
                            approval_selection=selection_audit,
                            session=session,
                        )
            except ChatTurnAborted as exc:
                await runtime.audit.record_decision(
                    call_id,
                    human_decision="cancelled",
                    executed=False,
                    terminal_status="cancelled",
                    error_code=exc.error_code,
                )
                raise
            except Exception as exc:  # noqa: BLE001
                await runtime.audit.record_decision(
                    call_id,
                    human_decision=approval_source,
                    executed=False,
                    terminal_status="failed",
                    error_code=type(exc).__name__,
                    approval_selection=selection_audit,
                )
                await runtime.emit(
                    {
                        "type": "tool_result",
                        **activity,
                        **({"grantId": grant_id} if policy is None else {}),
                        "ok": False,
                        "approved": True,
                        "error": str(exc),
                    }
                )
                runtime.unapplied_writes.append(f"{tool} failed")
                return f"{tool} failed: {exc}"
            if not atomic:
                await runtime.audit.record_decision(
                    call_id,
                    human_decision=approval_source,
                    executed=True,
                    terminal_status="succeeded",
                    approval_selection=selection_audit,
                )
            outcome = {
                "tool": tool,
                "result": str(result),
                "executed": True,
                "chat_tool_call_id": call_id,
            }
            runtime.write_outcomes.append(outcome)
            runtime.successful_write_tools.add(tool)
            runtime.read_cache.clear()
            await runtime.emit(
                {
                    "type": "tool_result",
                    **activity,
                    **({"grantId": grant_id} if policy is None else {}),
                    "ok": True,
                    "approved": True,
                    "write_outcome": outcome,
                }
            )
            return str(result)

        failed_confirmation = decision in {
            "elicitation_unavailable",
            "elicitation_failed",
        }
        await runtime.audit.record_decision(
            call_id,
            human_decision="none" if failed_confirmation else decision,
            executed=False,
            terminal_status="blocked" if failed_confirmation else decision,
            error_code=decision if failed_confirmation else None,
        )
        requested_task_mutation = tool != "remember" or explicitly_requested_memory(
            runtime.current_user_text
        )
        await runtime.emit(
            {
                "type": "tool_result",
                "tool": tool,
                "kind": "write",
                "grantId": grant_id,
                "ok": False,
                "approved": False,
                "decision": decision,
                "operation": description,
                "requested_task_mutation": requested_task_mutation,
                "executed": False,
                "args": display_args,
            }
        )
        denied_outcome = {
            "tool": tool,
            "operation": description,
            "decision": decision,
            "executed": False,
            "requested_task_mutation": requested_task_mutation,
            "chat_tool_call_id": call_id,
        }
        runtime.write_decisions.append(denied_outcome)
        runtime.unapplied_writes.append(description)
        if decision == "timeout":
            return f"{tool} was not approved (the request timed out). No write was performed."
        # An explicit user denial stops the turn: raise so the agent's tool loop
        # aborts instead of the model re-doing the read work or proposing more
        # writes. chat_service catches this and asks the user what to do next.
        if not requested_task_mutation:
            return (
                f"Optional side effect skipped: {description} was denied. "
                "Continue the requested task using completed work."
            )
        raise WriteDenied(
            tool=tool,
            operation=description,
            decision=decision,
            requested_task_mutation=True,
            task_context=None,
        )


# ---- write tools -------------------------------------------------------------


def _fmt_label(name: str | None) -> str:
    """Render one label name (or ``[none]``) for approval cards."""
    return name if name is not None else "[none]"


def _create_labels_table(
    names: list[str],
) -> Callable[[Any], Awaitable[ApprovalTable | None]]:
    """Build a one-column table listing each normalized label to be created."""

    async def describe_table(session: Any) -> ApprovalTable | None:
        cleaned = [n.strip() for n in names if n and n.strip()]
        if not cleaned:
            return None
        return ApprovalTable(columns=["Label"], rows=[[c] for c in cleaned])

    return describe_table


async def _label_name(session: Any, label_id: int | None) -> str | None:
    """Resolve a label id to its name; ``None`` for no label or a gone one."""
    if label_id is None:
        return None
    label = await repo.get_label(session, label_id)
    return label.name if label is not None else None


async def _entry_before(session: Any, entry_id: int) -> str | None:
    """A short label for a ledger entry (or ``None`` when it cannot be loaded)."""
    entry = await repo.get_ledger_entry(session, entry_id)
    if entry is None:
        return None
    return f"entry #{entry_id} '{entry.payee}' ({entry.amount} on {entry.date.isoformat()})"


async def _series_before(session: Any, item_id: int) -> str | None:
    """A short label for a recurring series (or ``None`` when it cannot load)."""
    pair = await repo.get_recurring_with_payee(session, item_id)
    if pair is None:
        return None
    item, payee = pair
    return f"series #{item_id} '{(payee.name if payee is not None else 'Transfer')}' ({item.amount} {item.frequency})"


async def _classification_name(session: Any, category_id: int | None) -> str:
    if category_id is None:
        return "Unlabelled"
    category = await repo.get_label(session, category_id)
    return (
        f"{category.name} (#{category_id})"
        if category is not None
        else f"Missing label #{category_id}"
    )


async def create_ledger_entry(
    ctx: RunContext[ChatDataRuntime],
    *,
    account_id: int,
    date: dt.date,
    amount: str,
    kind: str = "manual",
    payee: str | None = None,
    memo: str | None = None,
    check_num: str | None = None,
    to_account_id: int | None = None,
    label_id: int | None = None,
) -> ApprovalResult:
    """Create a ledger entry (kind=transfer writes the From/To pair)."""

    args: dict[str, Any] = {
        "account_id": account_id,
        "date": date.isoformat(),
        "amount": amount,
        "kind": kind,
        "payee": payee,
        "memo": memo,
        "check_num": check_num,
        "to_account_id": to_account_id,
    }
    if label_id is not None:
        args["label_id"] = label_id

    label = payee or "unnamed payee"

    async def execute(session: Any) -> str:
        if kind == "transfer":
            if to_account_id is None:
                raise ValueError("a transfer requires a To account")
            entry = await services.create_ledger_entry(
                session,
                account_id,
                services.build_edit(date, amount, label, memo, check_num),
                kind=EntryKind.TRANSFER,
                to_account_id=to_account_id,
                label_id=label_id,
            )
        else:
            entry = await services.create_ledger_entry(
                session,
                account_id,
                services.build_edit(date, amount, label, memo, check_num),
                kind=EntryKind(kind),
                label_id=label_id,
            )
        return (
            f"created ledger entry id={entry.id} on account {account_id}: "
            f"{label} {amount} on {date.isoformat()} (kind={kind})"
        )

    async def describe_budget(session: Any) -> str:
        category = await _classification_name(session, label_id)
        return f"Create a ledger entry — {label}, {amount} on {date.isoformat()} (account {account_id}, kind {kind}); Label: {category}"

    return await _run_write(
        ctx,
        tool="create_ledger_entry",
        args=args,
        description=f"Create a ledger entry — {label}, {amount} on {date.isoformat()} "
        f"(account {account_id}, kind {kind})",
        execute=execute,
        describe=describe_budget,
    )


async def update_ledger_entry(
    ctx: RunContext[ChatDataRuntime],
    *,
    account_id: int,
    entry_id: int,
    date: dt.date | None = None,
    amount: str | None = None,
    kind: str | None = None,
    payee: str | None = None,
    memo: str | None = None,
    check_num: str | None = None,
    to_account_id: int | None = None,
    label_id: int | None = None,
    clear_label: bool = False,
) -> ApprovalResult:
    """Update ledger fields. Set one label, or clear it explicitly."""

    edits: dict[str, Any] = {
        "date": date,
        "amount": amount,
        "kind": kind,
        "payee": payee,
        "memo": memo,
        "check_num": check_num,
        "to_account_id": to_account_id,
    }
    if label_id is not None:
        edits["label_id"] = label_id
    args: dict[str, Any] = {
        "account_id": account_id,
        "entry_id": entry_id,
        **{k: v for k, v in edits.items() if v is not None},
    }

    if clear_label:
        args["clear_label"] = True

    applied = {key: value for key, value in edits.items() if value is not None}
    if clear_label:
        applied["label_id"] = None

    async def execute(session: AsyncSession) -> str:
        entry = await repo.get_ledger_entry(session, entry_id)
        if entry is None or entry.account_id != account_id:
            raise LookupError("entry not found")
        effective = dict(applied)
        if (
            effective.keys() & {"amount", "date", "kind", "payee", "memo", "check_num"}
            and await repo.get_transfer_for_entry(session, entry_id) is not None
        ):
            effective["kind"] = EntryKind.TRANSFER
        updated = await services.update_ledger_entry(session, entry, effective)
        return (
            f"updated ledger entry {entry_id}: {updated.payee} {updated.amount} "
            f"on {updated.date.isoformat()}"
        )

    async def review(session: AsyncSession) -> WriteReview:
        entry = await repo.get_ledger_entry(session, entry_id)
        if entry is None or entry.account_id != account_id:
            raise LookupError("entry not found")
        transfer = await repo.get_transfer_for_entry(session, entry_id)
        legs = [entry]
        if transfer is not None:
            if kind not in (None, "transfer"):
                raise LookupError("A linked transfer keeps its transfer kind")
            entries = await repo.get_ledger_entries(
                session, [transfer.from_entry_id, transfer.to_entry_id]
            )
            if len(entries) != 2:
                raise LookupError("transfer is missing one of its legs")
            legs = [entries[transfer.from_entry_id], entries[transfer.to_entry_id]]
            if to_account_id is not None and legs[1].account_id != to_account_id:
                raise LookupError(
                    "A transfer edit keeps its existing destination account"
                )
        elif kind == "transfer" or to_account_id is not None:
            raise LookupError("a transfer edit requires two linked ledger entries")

        rows: list[list[str]] = []
        for leg in legs:
            leg_rows: list[list[str]] = []
            if "label_id" in applied and leg.id == entry_id:
                leg_rows.append(
                    [
                        "Label",
                        await _classification_name(session, leg.label_id),
                        await _classification_name(session, applied["label_id"]),
                    ]
                )
            effective_kind = EntryKind(kind) if kind and kind != "manual" else leg.kind
            if transfer is None and kind is not None:
                leg_rows.append(["kind", leg.kind.value, effective_kind.value])
            if amount is not None:
                parsed = services.parse_ledger_amount(amount)
                if transfer is None:
                    after = services.apply_kind_sign(effective_kind, parsed)
                else:
                    after = (
                        -abs(parsed)
                        if leg.id == transfer.from_entry_id
                        else abs(parsed)
                    )
                leg_rows.append(["amount", str(leg.amount), str(after)])
            for field, value in (("payee", payee), ("memo", memo), ("date", date)):
                if value is not None:
                    leg_rows.append([field, str(getattr(leg, field) or ""), str(value)])
            if check_num is not None and leg.id == entry_id:
                leg_rows.append(["check #", str(leg.check_num or ""), check_num])
            if transfer is None:
                rows.extend(leg_rows)
                continue
            account = await repo.get_account(session, leg.account_id)
            leg_name = f"#{leg.id} on {account.name if account else leg.account_id}"
            if leg_rows:
                rows.extend([leg_name, *row] for row in leg_rows)
            else:
                rows.append(
                    [leg_name, "Ledger entry", str(leg.amount), str(leg.amount)]
                )

        state = (
            _row_state(transfer),
            tuple(map(_row_state, legs)),
            _row_state(await repo.get_override(session, entry_id)),
        )
        if transfer is not None:
            return WriteReview(
                state,
                f"Update linked transfer entries #{transfer.from_entry_id} and #{transfer.to_entry_id}",
                ApprovalTable(columns=["Entry", "Field", "Before", "After"], rows=rows),
            )
        changes = [f"{field} '{before}' → '{after}'" for field, before, after in rows]
        description = (
            f"Update entry #{entry_id} '{entry.payee}' on account {account_id}"
        )
        if changes:
            description += ": " + "; ".join(changes)
        return WriteReview(
            state,
            description,
            ApprovalTable(columns=["Field", "Before", "After"], rows=rows)
            if rows
            else None,
        )

    return await _run_write(
        ctx,
        tool="update_ledger_entry",
        args=args,
        description=f"Update ledger entry {entry_id} on account {account_id}",
        execute=execute,
        review=review,
    )


async def delete_ledger_entry(
    ctx: RunContext[ChatDataRuntime], *, account_id: int, entry_id: int
) -> ApprovalResult:
    """Delete a ledger entry (both legs when it is one half of a transfer)."""

    args: dict[str, Any] = {"account_id": account_id, "entry_id": entry_id}

    async def execute(session: Any) -> str:
        entry = await repo.get_ledger_entry(session, entry_id)
        if entry is None or entry.account_id != account_id:
            raise LookupError("entry not found")
        await services.delete_ledger_entry(session, entry)
        return f"deleted ledger entry {entry_id}"

    async def review(session: AsyncSession) -> WriteReview:
        entry = await repo.get_ledger_entry(session, entry_id)
        if entry is None or entry.account_id != account_id:
            raise LookupError("entry not found")
        entries = await services.ledger_deletion_entries(session, entry)
        transfer = await repo.get_transfer_for_entry(session, entry.id)
        state: list[object] = [_row_state(transfer)]
        rows: list[list[str]] = []
        reopened: set[int] = set()
        removed: set[int] = set()
        for leg in entries:
            account = await repo.get_account(session, leg.account_id)
            details = f"{leg.payee}, {_fmt_money(leg.amount)}"
            if leg.memo:
                details += f", memo {leg.memo}"
            rows.append(
                [
                    "Delete ledger entry",
                    f"#{leg.id} on {account.name if account else leg.account_id}",
                    leg.date.isoformat(),
                    details,
                ]
            )
            occurrence_links, entry_links = await repo.list_ledger_reconciliation_links(
                session, leg.id
            )
            pointers = await repo.list_occurrences_entered_from(session, leg.id)
            state.extend(
                [
                    _row_state(leg),
                    tuple(map(_row_state, occurrence_links)),
                    tuple(map(_row_state, entry_links)),
                    tuple(map(_row_state, pointers)),
                ]
            )
            for link in entry_links:
                rows.append(
                    [
                        "Remove import match",
                        f"#{link.id}",
                        "",
                        f"Ledger entries #{link.imported_entry_id} and {link.manual_entry_id}",
                    ]
                )
            for occurrence_link in occurrence_links:
                rows.append(
                    [
                        f"Remove {occurrence_link.status.value} occurrence link",
                        f"#{occurrence_link.id}",
                        "",
                        f"Occurrence #{occurrence_link.occurrence_id}",
                    ]
                )
            accepted = await repo.get_current_reconciliation(session, leg.id)
            if accepted is None or accepted[0].status != LinkStatus.ACCEPTED:
                continue
            _, occurrence, item, payee = accepted
            later = await repo.list_occurrences_after(session, item.id, occurrence.seq)
            affected = await repo.list_occurrence_links(
                session, [occurrence.id, *(row.id for row in later)]
            )
            state.extend(
                [
                    _row_state(occurrence),
                    _row_state(item),
                    _row_state(payee),
                    tuple(map(_row_state, later)),
                    tuple(map(_row_state, affected)),
                    (await repo.override_amounts(session, [item.id])).get(item.id, {}),
                ]
            )
            for affected_entry_id in sorted(
                {link.ledger_entry_id for link in affected}
            ):
                affected_entry = await repo.get_ledger_entry(session, affected_entry_id)
                other_links = await repo.list_ledger_reconciliation_links(
                    session, affected_entry_id
                )
                state.append(
                    (
                        _row_state(affected_entry),
                        tuple(map(_row_state, other_links[0])),
                        tuple(map(_row_state, other_links[1])),
                    )
                )
            surviving = [row for row in later if row.id not in removed]
            older = any(
                row.status != OccurrenceStatus.PENDING and row.id not in reopened
                for row in surviving
            )
            rows.append(
                [
                    "Mark occurrence skipped" if older else "Reopen occurrence",
                    f"#{occurrence.id}, series #{item.id}",
                    occurrence.due_date.isoformat(),
                    payee.name if payee else "Transfer",
                ]
            )
            if not older:
                reopened.add(occurrence.id)
                for successor in surviving:
                    removed.add(successor.id)
                    rows.append(
                        [
                            "Remove successor occurrence",
                            f"#{successor.id}",
                            successor.due_date.isoformat(),
                            f"Series #{item.id}",
                        ]
                    )
                rows.append(
                    [
                        "Rewind series",
                        f"#{item.id}",
                        occurrence.due_date.isoformat(),
                        "Restore one remaining occurrence"
                        if item.remaining_count is not None
                        else "",
                    ]
                )
                if (
                    occurrence.scheduled_amount is not None
                    and occurrence.scheduled_amount != item.amount
                ):
                    rows.append(
                        [
                            "Restore amount override",
                            f"Series #{item.id}",
                            occurrence.due_date.isoformat(),
                            _fmt_money(occurrence.scheduled_amount),
                        ]
                    )
                for affected_link in affected:
                    if (
                        affected_link.occurrence_id in removed
                        and affected_link.ledger_entry_id != leg.id
                    ):
                        rows.append(
                            [
                                f"Remove {affected_link.status.value} successor link",
                                f"#{affected_link.id}",
                                "",
                                f"Occurrence #{affected_link.occurrence_id}, entry #{affected_link.ledger_entry_id}",
                            ]
                        )
                rows.append(
                    [
                        "Recompute derived reconciliation proposals",
                        f"Account #{item.account_id}",
                        "",
                        "Derived reconciliation proposals may change across this account. "
                        "Accepted payments outside the reviewed changes are preserved.",
                    ]
                )
        if transfer is not None:
            rows.append(
                [
                    "Remove transfer link",
                    f"#{transfer.id}",
                    "",
                    f"Ledger entries #{transfer.from_entry_id} and #{transfer.to_entry_id}",
                ]
            )
        return WriteReview(
            state,
            f"Delete {len(entries)} ledger entr{'y' if len(entries) == 1 else 'ies'}",
            ApprovalTable(columns=["Change", "Record", "Date", "Details"], rows=rows),
        )

    return await _run_write(
        ctx,
        tool="delete_ledger_entry",
        args=args,
        description=f"Delete ledger entry {entry_id} on account {account_id}",
        execute=execute,
        review=review,
    )


async def _recurring_review_state(
    session: AsyncSession, item_id: int
) -> tuple[object, ...]:
    pair = await repo.get_recurring_with_payee(session, item_id)
    if pair is None:
        raise LookupError("recurring item not found")
    item, payee = pair
    pending = await repo.list_pending_occurrences(session, item_id)
    links = await repo.list_occurrence_links(session, [row.id for row in pending])
    linked_entries = await repo.get_ledger_entries(
        session, sorted({link.ledger_entry_id for link in links})
    )
    return (
        _row_state(item),
        _row_state(payee),
        tuple(map(_row_state, pending)),
        tuple(map(_row_state, links)),
        tuple(_row_state(linked_entries[key]) for key in sorted(linked_entries)),
        (await repo.override_amounts(session, [item_id])).get(item_id, {}),
    )


async def create_recurring(
    ctx: RunContext[ChatDataRuntime],
    *,
    kind: str,
    payee_id: int | None = None,
    account_id: int,
    amount: str,
    frequency: str,
    next_date: dt.date,
    remaining_count: int | None = None,
    memo: str | None = None,
    label_id: int | None = None,
    budget_only: bool = False,
    to_account_id: int | None = None,
) -> ApprovalResult:
    """Create a recurring bill or deposit. Budget Only is bill-only: elapsed
    allowances dismiss without payment; future amounts stay in forecast/Budget.
    Set to_account_id for a paired bank transfer (bill, not Budget Only).
    """

    args: dict[str, Any] = {
        "kind": kind,
        "budget_only": budget_only,
        "payee_id": payee_id,
        "account_id": account_id,
        "amount": amount,
        "frequency": frequency,
        "next_date": next_date.isoformat(),
        "remaining_count": remaining_count,
        "memo": memo,
    }

    if to_account_id is not None:
        args["to_account_id"] = to_account_id
    if label_id is not None:
        args["label_id"] = label_id

    async def execute(session: Any) -> str:
        item = await services.create_recurring(
            session,
            kind=kind,
            budget_only=budget_only,
            to_account_id=to_account_id,
            payee_id=payee_id,
            account_id=account_id,
            amount=amount,
            frequency=frequency,
            next_date=next_date,
            remaining_count=remaining_count,
            memo=memo,
            label_id=label_id,
        )
        return f"created {kind} series id={item.id} for {amount} every {frequency}"

    async def describe_budget(session: Any) -> str:
        category = await _classification_name(session, label_id)
        allowance = (
            "; Budget Only: elapsed dates dismiss without payment; future amounts remain in forecast and Budget"
            if budget_only
            else ""
        )
        destination = (
            f"; transfer to account {to_account_id}"
            if to_account_id is not None
            else ""
        )
        return f"Create recurring {kind}: {amount} every {frequency} from {next_date.isoformat()} on account {account_id}; Label: {category}{allowance}{destination}"

    return await _run_write(
        ctx,
        tool="create_recurring",
        args=args,
        description=f"Create a recurring {kind}: {amount} every {frequency} "
        f"from {next_date.isoformat()} on account {account_id}",
        execute=execute,
        describe=describe_budget,
    )


async def update_recurring(
    ctx: RunContext[ChatDataRuntime],
    *,
    item_id: int,
    kind: str | None = None,
    payee_id: int | None = None,
    account_id: int | None = None,
    amount: str | None = None,
    frequency: str | None = None,
    next_date: dt.date | None = None,
    remaining_count: int | None = None,
    memo: str | None = None,
    active: bool | None = None,
    label_id: int | None = None,
    clear_label: bool = False,
    budget_only: bool | None = None,
    to_account_id: int | None = None,
    clear_destination: bool = False,
) -> ApprovalResult:
    """Update series fields, including bill-only allowances. Enabling Budget Only
    dismisses elapsed dates without payment; disabling retains resolved history.
    Label updates replace or clear the series classification. Set to_account_id
    for a paired transfer; clear_destination removes that relationship.
    """

    edits: dict[str, Any] = {
        "budget_only": budget_only,
        "to_account_id": to_account_id,
        "kind": kind,
        "payee_id": payee_id,
        "account_id": account_id,
        "amount": amount,
        "frequency": frequency,
        "next_date": next_date,
        "remaining_count": remaining_count,
        "memo": memo,
        "active": active,
    }
    if label_id is not None:
        edits["label_id"] = label_id
    args: dict[str, Any] = {
        "item_id": item_id,
        **{k: v for k, v in edits.items() if v is not None},
    }

    if clear_destination:
        args["clear_destination"] = True
    if clear_label:
        args["clear_label"] = True

    async def execute(session: Any) -> str:
        item = await repo.get_recurring(session, item_id)
        if item is None:
            raise LookupError("recurring item not found")
        applied = {k: v for k, v in edits.items() if v is not None}
        if clear_destination:
            applied["to_account_id"] = None
        if clear_label:
            applied["label_id"] = None
        updated = await services.update_recurring(session, item, applied)
        return f"updated recurring series {item_id} (now {updated.amount} {updated.frequency})"

    async def describe(session: Any) -> str:
        item = await repo.get_recurring(session, item_id)
        if item is None:
            return f"Update recurring series {item_id}"
        payee: str | None = None
        if item.payee_id is not None:
            p = await repo.get_payee(session, item.payee_id)
            payee = p.name if p is not None else None
        label = f"series #{item_id} '{payee or item_id}'"
        changed: list[str] = []
        if to_account_id is not None or clear_destination:
            changed.append(
                f"transfer destination {item.to_account_id} → {None if clear_destination else to_account_id}"
            )
        if budget_only is not None:
            changed.append(
                f"Budget Only {bool(item.budget_only)} → {budget_only}; elapsed allowances dismiss without payment"
            )
        if label_id is not None or clear_label:
            before = await _classification_name(session, item.label_id)
            after = await _classification_name(
                session, None if clear_label else label_id
            )
            changed.append(f"Label '{before}' → '{after}'")
        if edits.get("amount") is not None:
            changed.append(f"amount {item.amount} → {edits['amount']}")
        if edits.get("frequency") is not None:
            changed.append(f"frequency {item.frequency} → {edits['frequency']}")
        if edits.get("next_date") is not None:
            changed.append(
                f"next date {item.next_date.isoformat()} → {edits['next_date'].isoformat()}"
            )
        if edits.get("memo") is not None:
            changed.append(f"memo '{item.memo}' → '{edits['memo']}'")
        if edits.get("active") is not None:
            changed.append(f"active {item.active} → {edits['active']}")
        if edits.get("kind") is not None:
            changed.append(f"kind {item.kind.value} → {edits['kind']}")
        if edits.get("remaining_count") is not None:
            changed.append(
                f"remaining {item.remaining_count} → {edits['remaining_count']}"
            )
        if edits.get("payee_id") is not None:
            np_ = await repo.get_payee(session, int(edits["payee_id"]))
            changed.append(
                f"payee '{payee or '?'}' → '{np_.name if np_ is not None else edits['payee_id']}'"
            )
        if edits.get("account_id") is not None:
            changed.append(f"account {item.account_id} → {edits['account_id']}")
        if changed:
            return f"Update {label}: " + "; ".join(changed)
        return f"Update recurring series {item_id}"

    return await _run_write(
        ctx,
        tool="update_recurring",
        args=args,
        description=f"Update recurring series {item_id}",
        execute=execute,
        describe=describe,
    )


async def enter_recurring(
    ctx: RunContext[ChatDataRuntime],
    *,
    item_id: int,
    account_id: int,
    date: dt.date,
    amount: str,
    payee_id: int | None = None,
    memo: str | None = None,
    check_num: str | None = None,
    label_id: int | None = None,
    clear_label: bool = False,
) -> ApprovalResult:
    """Enter the current occurrence of a recurring series into the ledger.

    The ledger row takes the series' label unless ``label_id`` names another or
    ``clear_label`` leaves it unlabelled.
    """

    args: dict[str, Any] = {
        "item_id": item_id,
        "account_id": account_id,
        "date": date.isoformat(),
        "amount": amount,
        "payee_id": payee_id,
        "memo": memo,
        "check_num": check_num,
        "label_id": label_id,
        "clear_label": clear_label,
    }

    async def execute(session: Any) -> str:
        item = await repo.get_recurring(session, item_id)
        if item is None:
            raise LookupError("recurring item not found")
        await services.enter_recurring(
            session,
            item,
            account_id=account_id,
            entry_date=date,
            amount=amount,
            payee_id=payee_id,
            memo=memo,
            check_num=check_num,
            label_id=None
            if clear_label
            else (label_id if label_id is not None else "series"),
        )
        return (
            f"entered {item.kind.value} occurrence for series {item_id} into the ledger"
        )

    async def review(session: AsyncSession) -> WriteReview:
        state = await _recurring_review_state(session, item_id)
        item = await repo.get_recurring(session, item_id)
        occurrence = await repo.get_pending_occurrence(session, item_id)
        if item is None or occurrence is None:
            raise LookupError("no pending occurrence to enter")
        destination = (
            f"; linked transfer to account {item.to_account_id}"
            if item.to_account_id is not None
            else ""
        )
        payee = await repo.get_payee(session, payee_id)
        return WriteReview(
            (*state, _row_state(payee)),
            f"Enter occurrence #{occurrence.id} of series {item_id}, due "
            f"{occurrence.due_date.isoformat()}: {amount} on {date.isoformat()} "
            f"from account {account_id}{destination}",
        )

    return await _run_write(
        ctx,
        tool="enter_recurring",
        args=args,
        description=f"Enter the current occurrence of series {item_id} into the ledger "
        f"({amount} on {date.isoformat()}, account {account_id})",
        execute=execute,
        review=review,
    )


def _fmt_money(amount: Decimal) -> str:
    """Render a signed amount as ``$12.34`` / ``-$12.34`` for approval cards."""
    return f"-${-amount:.2f}" if amount < 0 else f"${amount:.2f}"


async def skip_recurring(
    ctx: RunContext[ChatDataRuntime],
    *,
    item_id: int,
    mode: Literal["earliest", "overdue"],
    matched_entry_id: int | None = None,
) -> ApprovalResult:
    """Skip unrecorded occurrence(s) of a recurring series and advance.

    When an existing ledger transaction already paid the occurrence (often a
    card charge), pass it as ``matched_entry_id`` so the approval card shows it
    beside the bill. It is display-only: no link is recorded.
    """

    asof = clock.today()
    args: dict[str, Any] = {"item_id": item_id, "mode": mode}
    if matched_entry_id is not None:
        args["matched_entry_id"] = matched_entry_id

    async def execute(session: Any) -> str:
        item = await repo.get_recurring(session, item_id)
        if item is None:
            raise LookupError("recurring item not found")
        await services.skip_recurring(session, item, mode, asof)
        return f"skipped unrecorded occurrence(s) on series {item_id} (mode={mode})"

    async def describe(session: Any) -> str:
        pair = await repo.get_recurring_with_payee(session, item_id)
        if pair is None:
            return ""
        item, payee = pair
        name = payee.name if payee is not None else "Transfer"
        dues = await services.preview_skip(session, item, mode, asof)
        catch_up = ""
        if item.active and item.budget_only and item.remaining_count != 0:
            pending = await repo.get_pending_occurrence(session, item_id)
            if pending is not None and pending.due_date < asof:
                catch_up = (
                    f". Record elapsed Budget Only allowances before {asof.isoformat()}"
                )
        if not dues:
            return f"Skip {item.kind.value} '{name}' (series #{item_id}): nothing to skip{catch_up}"
        when = (
            dues[0].isoformat()
            if len(dues) == 1
            else f"{len(dues)} occurrences, {dues[0].isoformat()} to {dues[-1].isoformat()}"
        )
        return (
            f"Skip {item.kind.value} '{name}' (series #{item_id}) due {when}{catch_up}"
        )

    async def describe_table(session: Any) -> ApprovalTable | None:
        pair = await repo.get_recurring_with_payee(session, item_id)
        if pair is None:
            return None
        item, payee = pair
        name = payee.name if payee is not None else "Transfer"
        account = await repo.get_account(session, item.account_id)
        account_name = account.name if account is not None else f"#{item.account_id}"
        dues = await services.preview_skip(session, item, mode, asof)
        if not dues:
            return None
        amounts = (await repo.override_amounts(session, [item_id])).get(item_id, {})
        sign = Decimal(-1) if item.kind.value == "bill" else Decimal(1)

        def bill_amount(due: dt.date) -> str:
            return _fmt_money(sign * amounts.get(due, item.amount))

        entry = (
            await repo.get_ledger_entry(session, matched_entry_id)
            if matched_entry_id is not None
            else None
        )
        if entry is None:
            return ApprovalTable(
                columns=["Skip", "Account", "Due", "Amount"],
                rows=[
                    [name, account_name, d.isoformat(), bill_amount(d)] for d in dues
                ],
            )
        entry_account = await repo.get_account(session, entry.account_id)
        due = dues[0]
        return ApprovalTable(
            columns=["", "Bill to skip", "Matched transaction"],
            rows=[
                ["Payee", name, entry.payee],
                [
                    "Account",
                    account_name,
                    entry_account.name
                    if entry_account is not None
                    else f"#{entry.account_id}",
                ],
                ["Date", due.isoformat(), entry.date.isoformat()],
                ["Amount", bill_amount(due), _fmt_money(entry.amount)],
                ["Memo", item.memo or "", entry.memo or ""],
            ],
        )

    async def review(session: AsyncSession) -> WriteReview:
        state = await _recurring_review_state(session, item_id)
        entry = (
            await repo.get_ledger_entry(session, matched_entry_id)
            if matched_entry_id is not None
            else None
        )
        links = (
            await repo.list_ledger_reconciliation_links(session, entry.id)
            if entry is not None
            else ([], [])
        )
        return WriteReview(
            (
                *state,
                clock.today(),
                _row_state(entry),
                tuple(map(_row_state, links[0])),
                tuple(map(_row_state, links[1])),
            ),
            await describe(session),
            await describe_table(session),
        )

    return await _run_write(
        ctx,
        tool="skip_recurring",
        args=args,
        description=f"Skip the current occurrence of recurring series {item_id} (mode={mode})",
        execute=execute,
        review=review,
    )


class OccurrenceAmount(BaseModel):
    """One upcoming occurrence's own amount inside ``set_occurrence_amounts``."""

    due_date: dt.date = Field(
        description="Due date of one of the series' next 24 occurrences."
    )
    amount: str | None = Field(
        default=None,
        description="Positive exact decimal magnitude as text (the sign follows "
        "the series kind), or null to clear the override.",
    )


async def set_occurrence_amounts(
    ctx: RunContext[ChatDataRuntime],
    *,
    item_id: int,
    overrides: list[OccurrenceAmount],
) -> ApprovalResult:
    """Give individual upcoming occurrences of a series their own amounts.

    Each date must be one of the series' next 24 occurrences (its ``due_date`` in
    ``recurring_items`` is the first; ``read_forecast`` lists the rest). Every
    other occurrence keeps the series amount; ``null`` returns one to it. Use
    this, not ``update_recurring``, when only some dates differ.
    """

    edits = [(o.due_date, o.amount) for o in overrides]
    args: dict[str, Any] = {
        "item_id": item_id,
        "overrides": [
            {"due_date": o.due_date.isoformat(), "amount": o.amount} for o in overrides
        ],
    }

    async def execute(session: Any) -> str:
        item = await repo.get_recurring(session, item_id)
        if item is None:
            raise LookupError("recurring item not found")
        applied = await services.set_occurrence_amounts(session, item, edits)
        set_count = sum(1 for _due, amount in applied if amount is not None)
        return (
            f"set {set_count} and cleared {len(applied) - set_count} occurrence "
            f"amount(s) on series {item_id}"
        )

    async def describe_table(session: Any) -> ApprovalTable | None:
        item = await repo.get_recurring(session, item_id)
        if item is None:
            return None
        parsed = await services.validate_occurrence_edits(session, item, edits)
        current = (await repo.override_amounts(session, [item_id])).get(item_id, {})
        rows = [
            [
                due.isoformat(),
                f"${current.get(due, item.amount):.2f}",
                f"${amount if amount is not None else item.amount:.2f}"
                + ("" if amount is not None else " (series)"),
            ]
            for due, amount in parsed
        ]
        return ApprovalTable(columns=["Date", "Before", "After"], rows=rows)

    async def describe(session: Any) -> str:
        pair = await repo.get_recurring_with_payee(session, item_id)
        if pair is None:
            return f"Set occurrence amounts on recurring series {item_id}"
        item, payee = pair
        return (
            f"Set {len(edits)} occurrence amount(s) on {item.kind.value} series "
            f"#{item_id} '{(payee.name if payee is not None else 'Transfer')}' (series amount {item.amount})"
        )

    return await _run_write(
        ctx,
        tool="set_occurrence_amounts",
        args=args,
        description=f"Set {len(edits)} occurrence amount(s) on recurring series "
        f"{item_id}",
        execute=execute,
        describe=describe,
        describe_table=describe_table,
    )


async def soft_delete_recurring(
    ctx: RunContext[ChatDataRuntime], *, item_id: int
) -> ApprovalResult:
    """Deactivate (soft-delete) a recurring series; history is retained."""

    args: dict[str, Any] = {"item_id": item_id}

    async def execute(session: Any) -> str:
        item = await repo.get_recurring(session, item_id)
        if item is None:
            raise LookupError("recurring item not found")
        await services.delete_recurring(session, item)
        return f"deactivated recurring series {item_id}"

    async def describe(session: Any) -> str:
        pair = await repo.get_recurring_with_payee(session, item_id)
        if pair is None:
            return f"Deactivate recurring series {item_id}"
        item, payee = pair
        return (
            f"Deactivate {item.kind.value} series #{item_id} '{(payee.name if payee is not None else 'Transfer')}' "
            f"({money_str(item.amount)} {item.frequency}, "
            f"next {item.next_date.isoformat()}) — "
            "history is retained"
        )

    return await _run_write(
        ctx,
        tool="soft_delete_recurring",
        args=args,
        description=f"Deactivate recurring series {item_id}",
        execute=execute,
        describe=describe,
    )


async def create_payee(
    ctx: RunContext[ChatDataRuntime], *, name: str
) -> ApprovalResult:
    """Create a payee (find-or-create case-insensitively; returns the existing
    one when a same-named payee already exists).

    Ordinary bills/deposits use ``payee_id`` with ``create_recurring`` and
    ``enter_recurring``; transfers omit it. Read existing payee ids from
    ``agent_reporting_payees``. Use this
    when that view has no row for the merchant — not to work around a payee you
    have not looked for (#0249).
    """

    args: dict[str, Any] = {"name": name}

    async def execute(session: Any) -> str:
        clean = name.strip()
        existing = await repo.get_payee_named(session, clean)
        if existing is not None:
            return f"payee '{existing.name}' already exists (id={existing.id})"
        payee = await repo.create_payee(session, clean)
        await session.commit()
        return f"created payee '{payee.name}' (id={payee.id})"

    return await _run_write(
        ctx,
        tool="create_payee",
        args=args,
        description=f"Create payee '{name.strip() or name}'",
        execute=execute,
    )


async def create_label(
    ctx: RunContext[ChatDataRuntime], *, name: str, color: str | None = None
) -> ApprovalResult:
    """Create a label (find-or-create case-insensitively; returns the existing one
    when a same-named label already exists)."""

    args: dict[str, Any] = {"name": name, "color": color}

    async def execute(session: Any) -> str:
        clean = name.strip()
        existing = await repo.get_label_named(session, clean)
        if existing is not None:
            return f"label '{existing.name}' already exists (id={existing.id})"
        label = await repo.create_label(session, clean, color=color)
        await session.commit()
        return f"created label '{label.name}' (id={label.id})"

    return await _run_write(
        ctx,
        tool="create_label",
        args=args,
        description=f"Create label '{name.strip() or name}'",
        execute=execute,
    )


async def delete_label(
    ctx: RunContext[ChatDataRuntime], *, label_id: int
) -> ApprovalResult:
    """Delete a label — only when it is not used by any ledger entry or recurring
    series (a label with usage > 0 is refused before approval)."""

    args: dict[str, Any] = {"label_id": label_id}

    async def execute(session: Any) -> str:
        label = await repo.get_label(session, label_id)
        if label is None:
            raise LookupError("label not found")
        usage = await repo.count_label_usage(session, label_id)
        if usage > 0:
            raise ValueError(f"label is used by {usage} entities and cannot be deleted")
        await repo.delete_label(session, label)
        await session.commit()
        return f"deleted label '{label.name}'"

    async def describe(session: Any) -> str:
        label = await repo.get_label(session, label_id)
        if label is None:
            return f"Delete label {label_id}"
        return f"Delete label '{label.name}' (currently unused)"

    return await _run_write(
        ctx,
        tool="delete_label",
        args=args,
        description=f"Delete label {label_id}",
        execute=execute,
        describe=describe,
    )


async def create_labels(
    ctx: RunContext[ChatDataRuntime],
    *,
    names: list[str],
    colors: list[str] | None = None,
) -> ApprovalResult:
    """Create several labels in one approved write (find-or-create each).

    Each name is normalized and matched case-insensitively (:func:`repo.get_label_named`),
    so an existing label is left untouched and reported rather than duplicated. When
    ``colors`` is given it must align by index with ``names``; a name without an
    explicit color gets the cycling palette default. The whole batch is a single
    approval, so creating N labels surfaces one approval card, not N.
    """

    args: dict[str, Any] = {"names": names, "colors": colors}

    async def execute(session: Any) -> str:
        outcomes: list[str] = []
        for i, raw in enumerate(names):
            clean = (raw or "").strip()
            if not clean:
                outcomes.append("skipped an empty name")
                continue
            existing = await repo.get_label_named(session, clean)
            if existing is not None:
                outcomes.append(f"'{existing.name}' already exists (id={existing.id})")
                continue
            color = None
            if colors is not None and i < len(colors) and colors[i]:
                color = colors[i]
            label = await repo.create_label(session, clean, color=color)
            outcomes.append(f"created '{label.name}' (id={label.id})")
        await session.commit()
        return "; ".join(outcomes)

    return await _run_write(
        ctx,
        tool="create_labels",
        args=args,
        description=f"Create labels: {', '.join(n.strip() for n in names if n.strip()) or '?'}",
        execute=execute,
        describe_table=_create_labels_table(names),
    )


class LabelAssignment(BaseModel):
    """One label→targets pairing inside a batch label write.

    Every listed recurring-series ``item_ids`` and ledger ``entry_ids`` target
    gets ``label_id`` as its one label, replacing any it had; ``None`` clears
    it. A target may appear in only one assignment of a batch (#0304).
    """

    label_id: int | None = Field(description="Label id to set, or null to clear.")
    item_ids: list[int] = Field(
        default_factory=list,
        description="Recurring series ids that get this label.",
    )
    entry_ids: list[int] = Field(
        default_factory=list,
        description="Ledger entry ids that get this label.",
    )


async def _target_label(session: Any, kind: str, target_id: int) -> int | None:
    """The current label id of one recurring series or ledger entry."""
    if kind == "recurring":
        item = await repo.get_recurring(session, target_id)
        return item.label_id if item is not None else None
    entry = await repo.get_ledger_entry(session, target_id)
    return entry.label_id if entry is not None else None


async def set_labels_batch(
    ctx: RunContext[ChatDataRuntime],
    *,
    assignments: list[LabelAssignment],
    new_discrepancy_reason: Annotated[
        str | None,
        Field(
            description=(
                "Required only after a label batch already executed in this turn: "
                "the concrete newly observed discrepancy and why the first "
                "complete discovery pass did not include it."
            ),
            max_length=500,
        ),
    ] = None,
) -> ApprovalResult:
    """Set the one label of many series and ledger entries in ONE approved write.

    Each assignment pairs one label (or ``null`` to clear) with recurring
    ``item_ids`` and/or ledger ``entry_ids``; each target's label is replaced.
    A target appears in at most one assignment. The whole batch is a single
    approval, so re-categorizing N items into N distinct labels surfaces one
    approval card rather than one per item.

    Ground label ids in list_labels/create_labels results and target ids in
    financial reads. Resolve every previously reviewed row, preserving its exact
    set or the user's explicit narrowed correction. Never use placeholder ids or
    an empty assignment. If validation rejects a reference, re-read the catalog
    and exact targets and retry within this request before ending the turn;
    lookup and repair need no extra authorization. A denied proposal has not
    executed and must not be retried without a new user request.
    """

    # One (kind, id, label) per target, in assignment order.
    targets: list[tuple[str, int, int | None]] = [
        (kind, target_id, a.label_id)
        for a in assignments
        for kind, ids in (("recurring", a.item_ids), ("ledger", a.entry_ids))
        for target_id in ids
    ]
    tokens = [uuid.uuid4().hex for _ in targets]
    active = list(targets)
    args = {
        "assignments": [a.model_dump() for a in assignments],
        "new_discrepancy_reason": new_discrepancy_reason,
    }

    def _identifier(kind: str, target_id: int, label_id: int | None) -> str:
        return (
            f"{kind}:{target_id}:label:{label_id if label_id is not None else 'none'}"
        )

    async def execute(session: Any) -> str:
        changed_ids: list[str] = []
        unchanged_ids: list[str] = []
        for kind, target_id, label_id in active:
            before = await _target_label(session, kind, target_id)
            if kind == "recurring":
                await repo.set_item_label(session, target_id, label_id)
            else:
                await repo.set_entry_label(session, target_id, label_id)
            (unchanged_ids if before == label_id else changed_ids).append(
                _identifier(kind, target_id, label_id)
            )
        await session.commit()
        verified_ids: list[str] = []
        verification_failed_ids: list[str] = []
        for kind, target_id, label_id in active:
            session.expire_all()
            present = await _target_label(session, kind, target_id)
            (verified_ids if present == label_id else verification_failed_ids).append(
                _identifier(kind, target_id, label_id)
            )
        return json.dumps(
            {
                "changed_count": len(changed_ids),
                "unchanged_count": len(unchanged_ids),
                "failed_count": len(verification_failed_ids),
                "verified_count": len(verified_ids),
                "changed_identifiers": changed_ids,
                "unchanged_identifiers": unchanged_ids,
                "verification_failed_identifiers": verification_failed_ids,
            },
            sort_keys=True,
        )

    async def _row(
        session: Any, kind: str, target_id: int, label_id: int | None
    ) -> tuple[str, str, str, str] | None:
        """(amount, target, before, after) for one target, or None when gone."""
        if kind == "recurring":
            pair = await repo.get_recurring_with_payee(session, target_id)
            if pair is None:
                return None
            item, payee = pair
            target = f"series #{target_id} '{(payee.name if payee is not None else 'Transfer')}'"
            signed = -item.amount if item.kind == "bill" else item.amount
            current = item.label_id
        else:
            entry = await repo.get_ledger_entry(session, target_id)
            if entry is None:
                return None
            target = f"entry #{target_id} '{entry.payee}'"
            signed = entry.amount
            current = entry.label_id
        amount = f"${signed:.2f}" if signed >= 0 else f"-${-signed:.2f}"
        before = _fmt_label(await _label_name(session, current))
        after = _fmt_label(await _label_name(session, label_id))
        return amount, target, before, after

    async def describe(session: Any) -> str:
        chunks: list[str] = []
        for kind, target_id, label_id in active:
            row = await _row(session, kind, target_id, label_id)
            if row is not None:
                chunks.append(f"{row[1]}: {row[2]} → {row[3]}")
        if not chunks:
            return f"Set labels on {len(targets)} target(s) in one approved write"
        return "Batch label change — " + "; ".join(chunks)

    async def describe_table(session: Any) -> ApprovalTable | None:
        rows: list[list[str]] = []
        row_tokens: list[str] = []
        for token, (kind, target_id, label_id) in zip(tokens, targets, strict=True):
            row = await _row(session, kind, target_id, label_id)
            if row is None:
                continue
            rows.append(list(row))
            row_tokens.append(token)
        if not rows:
            return None
        return ApprovalTable(
            columns=["Amount", "Target", "Before", "After"],
            rows=rows,
            selection_ids=row_tokens,
        )

    def _dump(kind: str, target_id: int, label_id: int | None) -> dict[str, object]:
        return LabelAssignment(
            label_id=label_id,
            item_ids=[target_id] if kind == "recurring" else [],
            entry_ids=[target_id] if kind == "ledger" else [],
        ).model_dump()

    async def apply_selection(selection_ids: tuple[str, ...]) -> dict[str, object]:
        nonlocal active
        chosen = set(selection_ids)
        active = [
            t for token, t in zip(tokens, targets, strict=True) if token in chosen
        ]
        return {
            "selected": [_dump(*t) for t in active],
            "deselected": [
                _dump(*t)
                for token, t in zip(tokens, targets, strict=True)
                if token not in chosen
            ],
        }

    return await _run_write(
        ctx,
        tool="set_labels_batch",
        args=args,
        description=f"Set labels on {len(targets)} target(s) in one approved write",
        execute=execute,
        describe=describe,
        describe_table=describe_table,
        apply_selection=apply_selection,
    )


def sandbox_backend_of(compute_enabled: bool | str, sandbox_backend: str | None) -> str:
    """Normalise the legacy ``compute_enabled`` flag and the backend name.

    ``compute_enabled=True`` is the pre-#0398 spelling of ``pyvisor``. A string
    in that position (how ``chat_service`` passes it to a factory) is the
    backend itself. Anything but ``pyvisor`` is ``pyodide``: the sandbox is
    always on (#0419).
    """
    if sandbox_backend is not None:
        chosen = sandbox_backend
    elif isinstance(compute_enabled, str):
        chosen = compute_enabled
    else:
        chosen = "pyvisor" if compute_enabled else "pyodide"
    return "pyvisor" if chosen == "pyvisor" else "pyodide"


# The local backend's descriptions where Pyvisor's name a shell (#0402).
PYODIDE_TOOL_DESCRIPTIONS: dict[str, str] = {
    "list_dir": (
        "List a directory in this chat's persistent workspace, /workspace. Use "
        "this to locate prior files; a known path can be read or used directly. "
        "``path`` is a workspace path (relative, or under /workspace) and "
        "defaults to the workspace itself. Returns ``ok``, ``status``, "
        "``exit_code``, canonical ``content`` (one line per entry: its kind, "
        "byte size and name), ``stderr``, ``truncated``, and optional "
        "``guidance``."
    ),
    "read_file": (
        "Read a text file from this chat's workspace, /workspace. ``path`` is "
        "relative to /workspace or absolute inside it. Files longer than the "
        "read clip are returned with ``truncated: true``. Set ``start_line`` "
        "(one-based) and ``line_limit`` (at most 10000) to read a bounded range; "
        "the result gives ``lines_returned``, ``next_line`` and ``eof`` so the "
        "next range can continue without overlap. Omit ``line_limit`` for a "
        "whole small file. ``content`` is the canonical file text. Audited "
        '``kind="read"``, no approval, no network.\n\n'
        "A file the application published under ``/workspace/inputs`` is a bulk "
        "export meant to be **aggregated by** ``run_python``, so this tool "
        "previews only its first 20 lines, enough to learn the row schema. A "
        "``start_line`` past 1, or a larger ``line_limit``, is refused rather "
        "than paging the export through the conversation. A file the user "
        "uploaded under ``/workspace/uploads`` is previewed the same way."
    ),
    "write_file": (
        "Write ``content`` to ``path`` in this chat's workspace, /workspace. "
        "Parents are created. ``append=false`` replaces the file; "
        "``append=true`` appends one chunk, so a large file is written in "
        "ordered chunks. Each file is bounded by the configured byte limit, and "
        "the workspace as a whole by its own. ``/workspace/inputs`` is written "
        "only by the application, and ``/workspace/uploads`` holds the user's "
        "uploads, read-only. The workspace is **durable across calls**: "
        "stage a longer program here and run it with "
        "``run_python(path=..., args=[...])``. Returns the shared result; "
        "``path`` and ``bytes_written`` are set only on success. Audited "
        '``kind="read"``, no approval, no network.'
    ),
    "sandbox_capabilities": (
        "Describe the local Python sandbox: the Python and Pyodide versions, the "
        "installed packages and their versions, and this chat's limits (code "
        "size, timeouts, file, workspace and read-output bounds). There is no "
        "shell: no bash, subprocess, os.system or pip, and no network. Returns "
        "the JSON manifest as canonical ``content``; if it cannot be read, do "
        "not assume capabilities — read ``error``."
    ),
}


def _registered_toolset(
    target: Agent[ChatDataRuntime, Any] | FunctionToolset[ChatDataRuntime],
) -> Any:
    return (
        target
        if isinstance(target, FunctionToolset)
        else getattr(target, "_function_toolset", None)
    )


def _apply_backend_descriptions(toolset: Any, backend: str) -> None:
    """Make every registered description match the build's sandbox backend."""
    tools = getattr(toolset, "tools", None) if toolset is not None else None
    if not isinstance(tools, dict):
        return
    if backend == "pyodide":
        for name, tool in tools.items():
            if name in PYODIDE_TOOL_DESCRIPTIONS:
                tool.description = PYODIDE_TOOL_DESCRIPTIONS[name]
            elif tool.description:
                tool.description = tool.description.replace(
                    "run_bash_cmd", "run_python"
                )


def register_data_tools(
    target: Agent[ChatDataRuntime, Any] | FunctionToolset[ChatDataRuntime],
    *,
    compute_enabled: bool | str = False,
    sandbox_backend: str | None = None,
    query_financial_data_enabled: bool = True,
    write_tools_enabled: bool = True,
    image_input_enabled: bool = False,
    chat_context: bool = True,
) -> None:
    """Register the allowlisted data tools onto the agent or standalone toolset (build-time only).

    Web search is not a function tool: :func:`app.agent.build_agent` attaches
    the provider's hosted search as a capability when the session turns it on
    (#0329), on every build the toggle reaches, ordinary analysis
    included (#0247).

    The sandbox is always on (#0419), and its tools follow the turn's effective
    backend (#0398, #0402): ``pyvisor`` registers ``sandbox_capabilities`` /
    ``list_dir`` / ``read_file`` / ``write_file`` / ``run_bash_cmd``;
    ``pyodide`` registers the same file tools with ``run_python`` in place of
    ``run_bash_cmd``, described without a shell.

    ``write_tools_enabled=False`` is the ReadOnly build (feature #0183, stories
    #0186 and #0191): every tool in :data:`PROTECTED_WRITE_TOOL_NAMES` is left
    unregistered, so the model cannot see — and therefore cannot plan around —
    any protected write. Report artifacts remain autonomous operational bookkeeping.
    Reads, read-only SQL analysis, web
    search and the sandbox toolbox are untouched. Memory tools stay disabled
    in every build (#0346); their implementations and contracts are retained.
    """
    backend = sandbox_backend_of(compute_enabled, sandbox_backend)
    target.tool(list_accounts)
    target.tool(get_account)
    if query_financial_data_enabled:
        target.tool(query_financial_data)
    target.tool(list_recurring)
    target.tool(read_forecast)
    # Inline and small, so it needs no sandbox (#0307).
    target.tool(read_budget)
    target.tool(list_labels)
    from app.report_tools import report_check, report_edit, report_read, report_write

    target.tool(report_write)
    target.tool(report_read)
    target.tool(report_edit)
    target.tool(report_check)
    # PROTECTED_WRITE_TOOL_NAMES — omitted entirely from a ReadOnly build.
    if write_tools_enabled:
        target.tool(create_ledger_entry)
        target.tool(update_ledger_entry)
        target.tool(delete_ledger_entry)
        target.tool(create_recurring)
        target.tool(update_recurring)
        target.tool(enter_recurring)
        target.tool(skip_recurring)
        target.tool(set_occurrence_amounts)
        target.tool(soft_delete_recurring)
        target.tool(create_payee)
        target.tool(create_label)
        target.tool(delete_label)
        target.tool(create_labels)
        target.tool(set_labels_batch)
    target.tool(sandbox_capabilities)
    target.tool(list_dir)
    target.tool(read_file)
    target.tool(write_file)
    target.tool(run_python if backend == "pyodide" else run_bash_cmd)
    # Only for a model known to accept images (#0416); unknown means no.
    if chat_context and image_input_enabled:
        target.tool(view_image)
    # Importing is unavailable to a ReadOnly user, so its build has no handoff.
    if chat_context and write_tools_enabled:
        target.tool(open_import)
    toolset = _registered_toolset(target)
    _apply_model_parameter_contracts(
        toolset,
        omitted=DISABLED_MEMORY_TOOL_NAMES
        | (frozenset() if write_tools_enabled else PROTECTED_WRITE_TOOL_NAMES)
        | (frozenset() if chat_context else frozenset({"open_import", "view_image"})),
    )
    _apply_backend_descriptions(toolset, backend)


def _apply_model_parameter_contracts(
    toolset: Any,
    *,
    allow_subset: bool = False,
    omitted: frozenset[str] = frozenset(),
) -> None:
    """Install every remaining parameter description into Pydantic AI schemas.

    The pinned runtime stores a mutable JSON Schema per registered function.
    Failing closed here prevents a rename or registration change from silently
    dropping a model-visible contract. ``omitted`` names the tools a build left
    out deliberately (the ReadOnly build's financial-write tools), so the check
    stays closed over everything that build *did* register.
    """
    tools = getattr(toolset, "tools", None) if toolset is not None else None
    if not isinstance(tools, dict):
        raise RuntimeError("registered agent tools do not expose function schemas")
    for tool_name, descriptions in MODEL_PARAMETER_CONTRACTS.items():
        tool = tools.get(tool_name)
        if tool is None:
            if tool_name in omitted or allow_subset:
                continue
            raise RuntimeError(f"missing registered tool contract: {tool_name}")
        properties = tool.function_schema.json_schema.get("properties")
        if not isinstance(properties, dict):
            raise RuntimeError(f"tool has no parameter schema: {tool_name}")
        for parameter, description in descriptions.items():
            schema = properties.get(parameter)
            if not isinstance(schema, dict):
                raise RuntimeError(f"tool parameter drift: {tool_name}.{parameter}")
            schema.setdefault("description", description)
