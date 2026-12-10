"""Unit tests for the pure agent write-safety gate (100% line coverage).

``app/tool_safety.assess_write`` is pure (no DB/IO) and must be covered to 100%
per the repo's derivation doctrine (``docs/testing.md``).
"""

from __future__ import annotations

import pytest

from app.models import MEMORY_MAX_LENGTH
from app.tool_safety import (
    DESTRUCTIVE_TOOLS,
    MAX_AMOUNT,
    WRITE_TOOLS,
    SafetyVerdict,
    assess_write,
)


def test_unknown_write_tool_blocks() -> None:
    verdict = assess_write("fetch_url", {"url": "https://evil.com"})
    assert verdict == SafetyVerdict(
        "block", "unknown write tool: fetch_url", "unknown_tool"
    )


def test_non_write_tool_is_not_in_writeset() -> None:
    # Reads are not approval-gated; confirm they aren't in the write set.
    assert "list_accounts" not in WRITE_TOOLS


@pytest.mark.parametrize(
    "tool",
    ["create_ledger_entry", "create_recurring", "enter_recurring"],
)
def test_mandatory_amount_missing_blocks(tool: str) -> None:
    assert assess_write(tool, {}).machine_reason == "bad_amount"


@pytest.mark.parametrize(
    "tool",
    ["create_ledger_entry", "create_recurring", "enter_recurring"],
)
def test_mandatory_amount_non_positive_blocks(tool: str) -> None:
    assert assess_write(tool, {"amount": "0"}).machine_reason == "non_positive"
    assert assess_write(tool, {"amount": "-5"}).machine_reason == "non_positive"


def test_mandatory_amount_not_decimal_blocks() -> None:
    assert (
        assess_write("create_ledger_entry", {"amount": "abc"}).machine_reason
        == "bad_amount"
    )
    assert (
        assess_write("create_ledger_entry", {"amount": None}).machine_reason
        == "bad_amount"
    )


@pytest.mark.parametrize("tool", ["create_ledger_entry", "create_recurring"])
def test_amount_over_max_blocks(tool: str) -> None:
    over = str(MAX_AMOUNT + 1)
    assert assess_write(tool, {"amount": over}).machine_reason == "amount_too_large"


def test_optional_amount_absent_is_allowed() -> None:
    verdict = assess_write("update_ledger_entry", {"account_id": 1, "entry_id": 2})
    assert verdict.verdict == "allow"


def test_optional_amount_present_too_large_blocks() -> None:
    verdict = assess_write("update_ledger_entry", {"amount": str(MAX_AMOUNT + 1)})
    assert verdict.machine_reason == "amount_too_large"


def test_optional_amount_non_decimal_blocks() -> None:
    assert (
        assess_write("update_recurring", {"amount": "x"}).machine_reason == "bad_amount"
    )


def test_ledger_bad_kind_blocks() -> None:
    verdict = assess_write("create_ledger_entry", {"amount": "10", "kind": "alien"})
    assert verdict.machine_reason == "bad_kind"


def test_transfer_missing_to_blocks() -> None:
    verdict = assess_write(
        "create_ledger_entry", {"account_id": 1, "amount": "10", "kind": "transfer"}
    )
    assert verdict.machine_reason == "transfer_missing_to"


def test_self_transfer_blocks() -> None:
    verdict = assess_write(
        "create_ledger_entry",
        {"account_id": 1, "amount": "10", "kind": "transfer", "to_account_id": 1},
    )
    assert verdict.machine_reason == "self_transfer"


def test_create_recurring_bad_kind_blocks() -> None:
    verdict = assess_write(
        "create_recurring",
        {"kind": "gift", "account_id": 1, "amount": "10", "frequency": "monthly"},
    )
    assert verdict.machine_reason == "bad_recurring_kind"


def test_create_recurring_missing_account_blocks() -> None:
    verdict = assess_write(
        "create_recurring", {"kind": "bill", "amount": "10", "frequency": "monthly"}
    )
    assert verdict.machine_reason == "missing_account"


def test_create_recurring_bad_cadence_blocks() -> None:
    verdict = assess_write(
        "create_recurring",
        {"kind": "bill", "account_id": 1, "amount": "10", "frequency": "fortnightly"},
    )
    assert verdict.machine_reason == "bad_cadence"


def test_update_recurring_bad_kind_blocks() -> None:
    verdict = assess_write("update_recurring", {"kind": "gift"})
    assert verdict.machine_reason == "bad_recurring_kind"


def test_update_recurring_bad_cadence_blocks() -> None:
    verdict = assess_write("update_recurring", {"frequency": "nope"})
    assert verdict.machine_reason == "bad_cadence"


def test_skip_recurring_bad_mode_blocks() -> None:
    verdict = assess_write("skip_recurring", {"item_id": 1, "mode": "all"})
    assert verdict.machine_reason == "bad_skip_mode"


def test_skip_recurring_match_requires_earliest() -> None:
    args = {"item_id": 1, "mode": "overdue", "matched_entry_id": 7}
    assert assess_write("skip_recurring", args).machine_reason == "bad_skip_match"
    args["mode"] = "earliest"
    assert assess_write("skip_recurring", args).verdict != "block"


def test_allow_writes_pass() -> None:
    assert (
        assess_write(
            "create_ledger_entry",
            {"account_id": 1, "amount": "10", "kind": "withdrawal"},
        ).verdict
        == "allow"
    )
    assert (
        assess_write(
            "create_recurring",
            {
                "kind": "bill",
                "account_id": 1,
                "amount": "120.50",
                "frequency": "monthly",
            },
        ).verdict
        == "allow"
    )
    assert (
        assess_write("enter_recurring", {"item_id": 1, "amount": "10"}).verdict
        == "allow"
    )
    assert (
        assess_write("skip_recurring", {"item_id": 1, "mode": "overdue"}).verdict
        == "allow"
    )
    assert assess_write("update_recurring", {"amount": "5"}).verdict == "allow"
    assert assess_write("create_label", {"name": "Groceries"}).verdict == "allow"

    # Batch label tools pass the (non-destructive, amount-free) safety gate.
    assert assess_write("create_labels", {"names": ["a", "b"]}).verdict == "allow"
    assert (
        assess_write(
            "set_labels_batch",
            {
                "assignments": [
                    {"label_id": 2, "entry_ids": [1, 2], "item_ids": [1]},
                    # The same id as a series and as an entry is two targets.
                    {"label_id": None, "entry_ids": [3], "item_ids": [2, 3]},
                ]
            },
        ).verdict
        == "allow"
    )
    assert assess_write("set_labels_batch", {}).verdict == "allow"


@pytest.mark.parametrize(
    "assignments",
    [
        # Across assignments, including a set and a clear of one entry.
        [{"label_id": 1, "entry_ids": [7]}, {"label_id": None, "entry_ids": [7]}],
        # Within one assignment.
        [{"label_id": 1, "item_ids": [4, 4]}],
        # A malformed assignment is skipped, not trusted.
        ["junk", {"label_id": 1, "item_ids": [4]}, {"label_id": 2, "item_ids": [4]}],
    ],
)
def test_set_labels_batch_repeated_target_blocks(assignments: list) -> None:
    verdict = assess_write("set_labels_batch", {"assignments": assignments})
    assert verdict.verdict == "block"
    assert verdict.machine_reason == "repeated_label_target"


@pytest.mark.parametrize(
    "args",
    [
        {"assignments": "not a list"},
        {"assignments": ["junk", {"label_id": 1, "entry_ids": "7"}]},
    ],
)
def test_set_labels_batch_malformed_shapes_are_left_to_validation(args: dict) -> None:
    # Shape errors are refused later, by prevalidation; safety only sees repeats.
    assert assess_write("set_labels_batch", args).verdict == "allow"


def test_batch_label_tools_are_not_destructive() -> None:
    # Batch label writes are not in DESTRUCTIVE_TOOLS, so they are not flagged
    # requires_care (mirroring the single create_label/delete_label split).
    assert "create_labels" not in DESTRUCTIVE_TOOLS
    assert "set_labels_batch" not in DESTRUCTIVE_TOOLS
    assert "delete_label" in DESTRUCTIVE_TOOLS


def test_transfer_clears_when_distinct() -> None:
    verdict = assess_write(
        "create_ledger_entry",
        {"account_id": 1, "amount": "10", "kind": "transfer", "to_account_id": 2},
    )
    assert verdict.verdict == "allow"


@pytest.mark.parametrize("tool", sorted(DESTRUCTIVE_TOOLS))
def test_destructive_ops_flagged_requires_care(tool: str) -> None:
    args: dict = (
        {"account_id": 1, "entry_id": 3}
        if tool == "delete_ledger_entry"
        else {"item_id": 3}
    )
    verdict = assess_write(tool, args)
    assert verdict.verdict == "flag"
    assert verdict.requires_care is True
    assert verdict.machine_reason == "requires_care"


def test_allow_defaults_requires_care_false() -> None:
    verdict = assess_write(
        "create_ledger_entry", {"account_id": 1, "amount": "1", "kind": "manual"}
    )
    assert verdict.requires_care is False


def test_unknown_tool_ignores_args() -> None:
    assert assess_write("rm", {"ref": "x"}).machine_reason == "unknown_tool"


# ---- agentic memory: remember ------------------------------------------------


def test_remember_valid_allows_not_care() -> None:
    verdict = assess_write(
        "remember", {"content": "user prefers espresso", "kind": "preference"}
    )
    assert verdict.verdict == "allow"
    assert verdict.requires_care is False

    # Defaults (fact kind, importance 0) also pass.
    assert assess_write("remember", {"content": "payday is the 1st"}).verdict == "allow"
    assert (
        assess_write(
            "remember", {"content": "x", "kind": "goal", "importance": 5}
        ).verdict
        == "allow"
    )


def test_remember_empty_content_blocks() -> None:
    assert assess_write("remember", {"content": ""}).machine_reason == "bad_memory"
    assert assess_write("remember", {"content": "   "}).machine_reason == "bad_memory"
    assert assess_write("remember", {}).machine_reason == "bad_memory"
    assert assess_write("remember", {"content": None}).machine_reason == "bad_memory"


def test_remember_oversize_content_blocks() -> None:
    verdict = assess_write("remember", {"content": "x" * (MEMORY_MAX_LENGTH + 1)})
    assert verdict.machine_reason == "bad_memory"


def test_remember_bad_kind_blocks() -> None:
    verdict = assess_write("remember", {"content": "hi", "kind": "secret"})
    assert verdict.machine_reason == "bad_memory"
    # Non-string kind too.
    assert (
        assess_write("remember", {"content": "hi", "kind": 7}).machine_reason
        == "bad_memory"
    )


def test_remember_bad_importance_blocks() -> None:
    assert (
        assess_write("remember", {"content": "hi", "importance": -1}).machine_reason
        == "bad_memory"
    )
    assert (
        assess_write("remember", {"content": "hi", "importance": 6}).machine_reason
        == "bad_memory"
    )
    # bool is rejected as a non-score value.
    assert (
        assess_write("remember", {"content": "hi", "importance": True}).machine_reason
        == "bad_memory"
    )


def test_set_occurrence_amounts_gate() -> None:
    ok = {"item_id": 1, "overrides": [{"due_date": "2026-04-01", "amount": "5.00"}]}
    assert assess_write("set_occurrence_amounts", ok).verdict == "allow"
    cleared = {"item_id": 1, "overrides": [{"due_date": "2026-04-01", "amount": None}]}
    assert assess_write("set_occurrence_amounts", cleared).verdict == "allow"
    for overrides, reason in (
        ([], "missing_overrides"),
        (None, "missing_overrides"),
        ([{"due_date": "2026-04-01", "amount": "abc"}], "bad_amount"),
        ([{"due_date": "2026-04-01", "amount": "NaN"}], "bad_amount"),
        ([{"due_date": "2026-04-01", "amount": "-1"}], "non_positive"),
        ([{"due_date": "2026-04-01", "amount": "2000000"}], "amount_too_large"),
    ):
        verdict = assess_write(
            "set_occurrence_amounts", {"item_id": 1, "overrides": overrides}
        )
        assert (verdict.verdict, verdict.machine_reason) == ("block", reason)
    # A non-object entry carries no amount to check; prevalidation refuses it.
    odd = {"item_id": 1, "overrides": ["2026-04-01"]}
    assert assess_write("set_occurrence_amounts", odd).verdict == "allow"


@pytest.mark.parametrize(
    "tool",
    [
        "create_ledger_entry",
        "update_ledger_entry",
        "create_recurring",
        "update_recurring",
    ],
)
@pytest.mark.parametrize(
    "args, code",
    [
        ({"label_id": -1}, "bad_label"),
        ({"label_id": True}, "bad_label"),
        (
            {"label_id": 1, "clear_label": True},
            "conflicting_label",
        ),
    ],
)
def test_label_scope_rejects_invalid_or_conflicting_allocation(
    tool, args, code
) -> None:
    verdict = assess_write(tool, args)
    assert verdict.verdict == "block"
    assert verdict.machine_reason == code


def test_transfer_labels_do_not_bypass_transfer_validation() -> None:
    valid = {
        "account_id": 1,
        "to_account_id": 2,
        "kind": "transfer",
        "amount": "25.00",
        "label_id": 3,
    }
    assert assess_write("create_ledger_entry", valid).verdict == "allow"
    assert (
        assess_write("create_ledger_entry", {**valid, "to_account_id": 1}).verdict
        == "block"
    )
