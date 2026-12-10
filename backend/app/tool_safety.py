"""Pure deterministic safety gate for the agent's write tools.

A pure, DB-free gate that validates each proposed write against hard invariants
*before* any model call or human approval (``docs/testing.md`` derivation
doctrine: 100% line coverage). It returns a :class:`SafetyVerdict`:

* ``block`` — refuse outright (never reaches approval or execution).
* ``flag`` — permissible but warrants care (still human-approved; the flag is
  advisory context for the approval card and the safety judge).
* ``allow`` — clears the gate.

The gate is deliberately narrow and mechanical. Anything requiring a database
(lookup the account is a bank, the entry exists, etc.) is validated separately
by the tool wrapper *before* surfacing an approval request — never by re-deriving
money/kind/transfer logic here.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from app import cadence, memory

# Maximum allowed magnitude for a single ledger/recurring write.
MAX_AMOUNT = Decimal("1_000_000")

# The approval-gated write tools. Reads are gated only by the registration
# allowlist (``DATA_TOOL_ALLOWLIST`` in :mod:`app.agent_tools`).
WRITE_TOOLS: frozenset[str] = frozenset(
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

# Destructive operations flagged ``requires_care`` (advisory; still gated).
DESTRUCTIVE_TOOLS: frozenset[str] = frozenset(
    {"delete_ledger_entry", "soft_delete_recurring", "delete_label"}
)

# Tools whose ``amount`` is mandatory vs optional (update tools may omit it).
_MANDATORY_AMOUNT: frozenset[str] = frozenset(
    {"create_ledger_entry", "create_recurring", "enter_recurring"}
)
_OPTIONAL_AMOUNT: frozenset[str] = frozenset(
    {"update_ledger_entry", "update_recurring"}
)

_VALID_LEDGER_KINDS: frozenset[str] = frozenset(
    {"manual", "withdrawal", "deposit", "transfer"}
)
_VALID_RECURRING_KINDS: frozenset[str] = frozenset({"bill", "deposit"})

SafetyVerdictValue = Literal["allow", "flag", "block"]


@dataclass(frozen=True)
class SafetyVerdict:
    """The gate's verdict for one proposed write.

    ``reason`` is a human-readable summary (shown on the approval card); the
    ``machine_reason`` is a short, stable code used in tests/audit.
    """

    verdict: SafetyVerdictValue
    reason: str
    machine_reason: str
    requires_care: bool = False


def _block(machine_reason: str, reason: str) -> SafetyVerdict:
    return SafetyVerdict("block", reason, machine_reason)


def _parse_decimal(value: Any) -> Decimal | None:
    """Parse a scalar to ``Decimal`` (never float), or ``None`` when invalid."""
    try:
        return Decimal(str(value))
    except InvalidOperation, ValueError, TypeError:
        return None


def _amount_verdict(tool: str, args: dict[str, Any]) -> SafetyVerdict | None:
    """A blocking verdict when the magnitude is missing/invalid/non-positive/too
    large, or ``None`` when the amount (absent or present) clears the check."""
    if tool in _MANDATORY_AMOUNT:
        present = True
        raw = args.get("amount")
    elif tool in _OPTIONAL_AMOUNT:
        raw = args.get("amount")
        present = "amount" in args and raw is not None
        if not present:
            return None
    else:
        return None
    value = _parse_decimal(raw)
    if value is None:
        return _block("bad_amount", "amount must be a positive decimal")
    if value <= 0:
        return _block("non_positive", "amount must be positive")
    if abs(value) > MAX_AMOUNT:
        return _block("amount_too_large", "amount exceeds the maximum allowed")
    return None


def _repeated_label_target(args: dict[str, Any]) -> bool:
    """Whether a label batch names one series or entry in two assignments (#0304).

    Each target carries one label, so a repeat would make the batch ambiguous.
    """
    seen: set[tuple[str, object]] = set()
    assignments = args.get("assignments")
    for assignment in assignments if isinstance(assignments, list) else []:
        if not isinstance(assignment, dict):
            continue
        for kind in ("item_ids", "entry_ids"):
            ids = assignment.get(kind)
            for target in ids if isinstance(ids, list) else []:
                key = (kind, target)
                if key in seen:
                    return True
                seen.add(key)
    return False


def assess_write(tool: str, args: dict[str, Any] | None = None) -> SafetyVerdict:
    """Assess one proposed write against the hard invariants (pure)."""
    args = dict(args or {})
    if tool not in WRITE_TOOLS:
        return _block("unknown_tool", f"unknown write tool: {tool}")

    if tool in {
        "create_ledger_entry",
        "update_ledger_entry",
        "create_recurring",
        "update_recurring",
    }:
        category_id = args.get("label_id")
        if category_id is not None and (
            type(category_id) is not int or category_id <= 0
        ):
            return _block("bad_label", "label must be a positive label id")
        if category_id is not None and args.get("clear_label"):
            return _block(
                "conflicting_label",
                "assign or clear a label, not both",
            )

    amt = _amount_verdict(tool, args)
    if amt is not None:
        return amt

    requires_care = tool in DESTRUCTIVE_TOOLS

    # --- ledger entries (incl. transfers) ---------------------------------
    if tool in ("create_ledger_entry", "update_ledger_entry"):
        kind = args.get("kind")
        if kind is not None and kind not in _VALID_LEDGER_KINDS:
            return _block("bad_kind", "unknown ledger kind")
        if kind == "transfer":
            to_id = args.get("to_account_id")
            if to_id is None:
                return _block("transfer_missing_to", "a transfer requires a To account")
            from_id = args.get("account_id")
            if from_id is not None and to_id == from_id:
                return _block(
                    "self_transfer",
                    "the transfer To account must differ from the From account",
                )

    # --- recurring series ---------------------------------------------------
    if tool == "create_recurring":
        if args.get("kind") not in _VALID_RECURRING_KINDS:
            return _block(
                "bad_recurring_kind", "a recurring series must be a bill or deposit"
            )
        if args.get("account_id") is None:
            return _block("missing_account", "a recurring series requires an account")
        freq = args.get("frequency")
        if freq is None or freq not in cadence.FREQUENCIES:
            return _block("bad_cadence", "unknown frequency key")
    elif tool == "update_recurring":
        kind = args.get("kind")
        if kind is not None and kind not in _VALID_RECURRING_KINDS:
            return _block(
                "bad_recurring_kind", "a recurring series must be a bill or deposit"
            )
        freq = args.get("frequency")
        if freq is not None and freq not in cadence.FREQUENCIES:
            return _block("bad_cadence", "unknown frequency key")

    if tool == "set_occurrence_amounts":
        overrides = args.get("overrides")
        if not isinstance(overrides, list) or not overrides:
            return _block("missing_overrides", "at least one occurrence is required")
        for override in overrides:
            raw = override.get("amount") if isinstance(override, dict) else None
            if raw is None:
                continue
            value = _parse_decimal(raw)
            if value is None or not value.is_finite():
                return _block("bad_amount", "amount must be a positive decimal")
            if value <= 0:
                return _block("non_positive", "amount must be positive")
            if value > MAX_AMOUNT:
                return _block("amount_too_large", "amount exceeds the maximum allowed")

    if tool == "set_labels_batch" and _repeated_label_target(args):
        return _block(
            "repeated_label_target",
            "a target may appear in only one label assignment of a batch",
        )

    if tool == "skip_recurring" and args.get("mode") not in ("earliest", "overdue"):
        return _block("bad_skip_mode", "skip mode must be 'earliest' or 'overdue'")
    if (
        tool == "skip_recurring"
        and args.get("matched_entry_id") is not None
        and args.get("mode") != "earliest"
    ):
        # One transaction pays one occurrence (#0451).
        return _block("bad_skip_match", "matched_entry_id requires mode 'earliest'")

    # --- agentic memory ------------------------------------------------------
    if tool == "remember":
        for check in (
            memory.validate_memory_content(args.get("content")),
            memory.validate_memory_kind(args.get("kind", "fact")),
            memory.validate_memory_importance(args.get("importance", 0)),
        ):
            if check is not None:
                return _block("bad_memory", check)

    if requires_care:
        return SafetyVerdict(
            "flag",
            "destructive operation — takes effect only on your approval",
            "requires_care",
            requires_care=True,
        )
    return SafetyVerdict("allow", "write passes the safety gate", "ok")
