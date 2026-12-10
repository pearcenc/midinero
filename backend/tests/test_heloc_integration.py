"""DB-enabled integration tests for the HELOC account (feature #0175).

Covers the three stories that need a real Postgres:

* **#0176** — terms and dated lender snapshots persist, history is preserved,
  the latest snapshot is selectable, and the API serializes both.
* **#0177** — a ``CREDITLINE`` OFX import creates/reconciles a HELOC with the
  credit sign convention intact, is idempotent across repeated and overlapping
  imports, retains zero-dollar rate-change events, and leaves checking, savings
  and credit-card imports untouched.
* **#0178/#0179** — the snapshot edit flow is atomic and the composed detail
  response keeps ledger facts, derivations and lender facts apart.

Marked ``integration`` and skipped unless ``MIDINERO_DATABASE_URL`` is set (see
``docs/testing.md`` and ``docs/database.md``: tests never touch prod).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from conftest import delete_tables
from sqlalchemy import text

from app import clock
from app.db import SessionFactory
from app.heloc import (
    SNAPSHOT_STALE_AFTER_DAYS,
    amount_owed,
    available_credit,
    utilization,
)
from app.main import app
from app.money import MONEY_SCALE, from_minor_units

_HAS_DB = bool(os.environ.get("MIDINERO_DATABASE_URL"))
_FIXTURES = Path(__file__).resolve().parent / "fixtures"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _HAS_DB, reason="MIDINERO_DATABASE_URL not set"),
]


@pytest.fixture(autouse=True)
async def _clean_db() -> None:
    if not _HAS_DB:
        yield
        return
    from app.db import engine

    async with SessionFactory() as session:
        await delete_tables(
            session,
            (
                "heloc_snapshots",
                # recurring_items references payees; with foreign keys enforced
                # (#0303) the whole chain has to be named rather than assumed
                # empty.
                "recurring_occurrences",
                "recurring_items",
                "ledger_occurrence_links",
                "ledger_entry_links",
                "ledger_import_overrides",
                "transfers",
                "ledger_entries",
                "imports",
                "import_batches",
                "account_identifiers",
                "accounts",
                "payees",
                "labels",
            ),
        )
        await session.commit()
    await engine.dispose()
    yield
    await engine.dispose()


@pytest.fixture
async def client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def _create_account(client, name: str, kind: str, **extra) -> dict:
    resp = await client.post(
        "/api/accounts", json={"name": name, "kind": kind, **extra}
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _commit(client, account_id: int, filename: str) -> httpx.Response:
    files = {"file": (filename, (_FIXTURES / filename).read_bytes(), "application/qfx")}
    return await client.post(
        "/api/import", files=files, data={"account_id": str(account_id)}
    )


async def _ledger(client, account_id: int) -> dict:
    resp = await client.get(f"/api/accounts/{account_id}/ledger", params={"limit": 100})
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---- #0176: terms and snapshot persistence ----------------------------------


async def test_heloc_account_persists_terms_with_exact_decimals(client) -> None:
    acct = await _create_account(
        client,
        "Home Equity Line",
        "heloc",
        credit_limit="100000.00",
        interest_rate="7.375",
    )
    assert acct["kind"] == "heloc"
    assert acct["credit_limit"] == "100000.00"
    assert acct["interest_rate"] == "7.375"
    # A HELOC is not a credit card: no statement-cycle defaults are invented.
    assert acct["statement_close_day"] is None
    assert acct["payment_due_day"] is None

    got = (await client.get(f"/api/accounts/{acct['id']}")).json()
    assert got["credit_limit"] == "100000.00"
    assert got["interest_rate"] == "7.375"


async def test_heloc_terms_reject_negative_values(client) -> None:
    resp = await client.post(
        "/api/accounts",
        json={"name": "Bad", "kind": "heloc", "credit_limit": "-1.00"},
    )
    assert resp.status_code == 422, resp.text
    assert (await client.get("/api/accounts")).json() == []


async def test_snapshot_history_is_appended_not_rewritten(client) -> None:
    acct = await _create_account(client, "Line", "heloc", credit_limit="100000")

    first = await client.post(
        f"/api/accounts/{acct['id']}/heloc/snapshots",
        json={"as_of": "2026-07-20", "amount_due": "400.00", "late_fees": "25.00"},
    )
    assert first.status_code == 201, first.text
    second = await client.post(
        f"/api/accounts/{acct['id']}/heloc/snapshots",
        json={"as_of": "2026-08-20", "amount_due": "412.18", "late_fees": "0"},
    )
    assert second.status_code == 201, second.text

    history = (await client.get(f"/api/accounts/{acct['id']}/heloc/snapshots")).json()
    assert [s["as_of"] for s in history] == ["2026-08-20", "2026-07-20"]
    # The older report survives verbatim — nothing was overwritten.
    assert history[1]["amount_due"] == "400.00"
    assert history[1]["late_fees"] == "25.00"

    # The detail view selects the latest by (as_of, id).
    detail = (await client.get(f"/api/accounts/{acct['id']}/heloc")).json()
    assert detail["snapshot"]["as_of"] == "2026-08-20"
    assert detail["snapshot"]["amount_due"] == "412.18"


async def test_snapshot_never_duplicates_the_ledger_balance(client) -> None:
    """The snapshot table has no balance or availability column: those stay
    owned by the ledger and by the pure derivations."""
    async with SessionFactory() as session:
        # `pragma_table_info` is SQLite's `information_schema.columns` (#0303).
        result = await session.execute(
            text("SELECT name FROM pragma_table_info('heloc_snapshots')")
        )
        columns = {row[0] for row in result}
    assert columns == {
        "id",
        "account_id",
        "as_of",
        "amount_due",
        "next_due_date",
        "payoff_amount",
        "payoff_through_date",
        "interest_ytd",
        "interest_prior_year",
        "late_fees",
        "created_at",
    }


async def test_deleting_a_heloc_cascades_to_its_snapshots(client) -> None:
    acct = await _create_account(client, "Line", "heloc")
    await client.post(
        f"/api/accounts/{acct['id']}/heloc/snapshots", json={"as_of": "2026-08-20"}
    )
    assert (await client.delete(f"/api/accounts/{acct['id']}")).status_code == 204
    async with SessionFactory() as session:
        remaining = (
            await session.execute(text("SELECT count(*) FROM heloc_snapshots"))
        ).scalar_one()
    assert remaining == 0


# ---- #0177: CREDITLINE import ------------------------------------------------


async def test_credit_line_import_preview_names_a_heloc_target(client) -> None:
    files = {
        "file": (
            "heloc_credit_line.qfx",
            (_FIXTURES / "heloc_credit_line.qfx").read_bytes(),
            "application/qfx",
        )
    }
    preview = (await client.post("/api/import/parse", files=files)).json()
    assert preview["source_kind"] == "heloc"
    assert preview["account_kind"] == "heloc"
    # The identifier natural key stays the bank one — a HELOC ships in the bank
    # container and is keyed on routing + account number like any bank source.
    assert preview["kind"] == "bank"
    assert preview["identifiers"]["routing_number"] == "000000000"
    # Signs are reported exactly as the file states them.
    assert preview["total_amount"] == "-750.00"


async def test_credit_line_import_preserves_debt_semantics(client) -> None:
    acct = await _create_account(client, "Line", "heloc", credit_limit="100000")
    resp = await _commit(client, acct["id"], "heloc_credit_line.qfx")
    assert resp.status_code == 200, resp.text
    assert resp.json()["inserted_count"] == 3

    page = await _ledger(client, acct["id"])
    by_payee = {e["payee"]: e for e in page["entries"]}
    # A draw lowers the signed balance; a payment raises it; the raw amounts,
    # dates, names and memos survive import unchanged.
    assert by_payee["ADVANCE"]["amount"] == "-1500.00"
    assert by_payee["ADVANCE"]["date"] == "2026-08-10"
    assert by_payee["ADVANCE"]["memo"] == "DRAW"
    assert by_payee["PAYMENT"]["amount"] == "750.00"
    # The zero-dollar rate-change event is kept as ledger history.
    assert by_payee["LOAN RATE CHANGE"]["amount"] == "0.00"

    got = (await client.get(f"/api/accounts/{acct['id']}")).json()
    # opening = LEDGERBAL - sum(inserted) = -42500 - (-750)
    assert got["opening_balance"] == "-41750.00"
    # The shared balance stays negative: debt is negative, never rewritten.
    assert got["current_balance"] == "-42500.00"


async def test_credit_line_available_balance_reconciles_with_the_derivation(
    client,
) -> None:
    """Story #0177: |AVAILBAL| == credit limit - derived amount owed, with no
    stored balance's sign changed and no availability treated as cash."""
    acct = await _create_account(client, "Line", "heloc", credit_limit="100000")
    await _commit(client, acct["id"], "heloc_credit_line.qfx")

    detail = (await client.get(f"/api/accounts/{acct['id']}/heloc")).json()
    assert detail["derived"]["balance"] == "-42500.00"
    assert detail["derived"]["amount_owed"] == "42500.00"
    # The export reported AVAILBAL as -57500.00.
    assert detail["derived"]["available_credit"] == "57500.00"
    assert detail["derived"]["utilization_percent"] == "42.500"


async def test_credit_line_import_is_idempotent_and_overlaps_cleanly(client) -> None:
    acct = await _create_account(client, "Line", "heloc", credit_limit="100000")
    await _commit(client, acct["id"], "heloc_credit_line.qfx")

    repeat = (await _commit(client, acct["id"], "heloc_credit_line.qfx")).json()
    assert repeat["inserted_count"] == 0
    assert repeat["skipped_count"] == 3

    overlap = (
        await _commit(client, acct["id"], "heloc_credit_line_overlap.qfx")
    ).json()
    # Two rows are new (a payment and a second rate change); three overlap.
    assert overlap["inserted_count"] == 2
    assert overlap["skipped_count"] == 2

    page = await _ledger(client, acct["id"])
    assert len(page["entries"]) == 5
    # Both zero-dollar rate events survive; neither was deduped into the other.
    zero_rows = [e for e in page["entries"] if e["amount"] == "0.00"]
    assert {e["date"] for e in zero_rows} == {"2026-07-15", "2026-08-15"}

    got = (await client.get(f"/api/accounts/{acct['id']}")).json()
    # -41750 opening + (-1500 + 750 + 0 + 500 + 0)
    assert got["current_balance"] == "-42000.00"


async def test_credit_line_statement_is_refused_by_other_account_kinds(
    client,
) -> None:
    for kind in ("checking", "savings", "credit"):
        acct = await _create_account(client, f"Not a line {kind}", kind)
        resp = await _commit(client, acct["id"], "heloc_credit_line.qfx")
        assert resp.status_code == 400, resp.text
        assert "HELOC" in resp.json()["detail"]
        assert (await _ledger(client, acct["id"]))["entries"] == []


async def test_ordinary_statements_are_refused_by_a_heloc_account(client) -> None:
    acct = await _create_account(client, "Line", "heloc")
    bank = await _commit(client, acct["id"], "bank_verbose.qfx")
    assert bank.status_code == 400
    assert "checking or savings" in bank.json()["detail"]
    card = await _commit(client, acct["id"], "credit_singleline.qfx")
    assert card.status_code == 400
    assert "credit account" in card.json()["detail"]


async def test_existing_bank_and_card_imports_are_unchanged(client) -> None:
    """Regression guard: adding the HELOC route must not disturb the three
    existing import paths."""
    checking = await _create_account(client, "Checking", "checking")
    assert (await _commit(client, checking["id"], "bank_verbose.qfx")).json()[
        "inserted_count"
    ] == 2
    assert (await client.get(f"/api/accounts/{checking['id']}")).json()[
        "current_balance"
    ] == "8276.74"

    savings = await _create_account(client, "Savings", "savings")
    assert (await _commit(client, savings["id"], "bank_savings.qfx")).json()[
        "inserted_count"
    ] == 5

    card = await _create_account(client, "Card", "credit")
    assert (await _commit(client, card["id"], "credit_singleline.qfx")).json()[
        "inserted_count"
    ] > 0


# ---- #0178: recording the lender snapshot ------------------------------------


async def test_snapshot_submission_records_terms_and_facts_atomically(client) -> None:
    acct = await _create_account(client, "Line", "heloc", credit_limit="90000")
    resp = await client.post(
        f"/api/accounts/{acct['id']}/heloc/snapshots",
        json={
            "as_of": "2026-08-20",
            "credit_limit": "100000.00",
            "interest_rate": "7.375",
            "amount_due": "412.18",
            "next_due_date": "2026-09-01",
            "payoff_amount": "42618.44",
            "payoff_through_date": "2026-09-05",
            "interest_ytd": "1820.37",
            "interest_prior_year": "2611.09",
            "late_fees": "0",
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["account"]["credit_limit"] == "100000.00"
    assert body["account"]["interest_rate"] == "7.375"
    assert body["snapshot"]["source"] == "lender_reported"
    assert body["snapshot"]["as_of"] == "2026-08-20"
    assert body["snapshot"]["payoff_amount"] == "42618.44"
    # A genuine zero serializes as an exact zero, never as absent.
    assert body["snapshot"]["late_fees"] == "0.00"


async def test_partial_snapshot_leaves_unreported_fields_absent(client) -> None:
    acct = await _create_account(client, "Line", "heloc")
    body = (
        await client.post(
            f"/api/accounts/{acct['id']}/heloc/snapshots",
            json={"as_of": "2026-08-20", "amount_due": "412.18"},
        )
    ).json()
    snapshot = body["snapshot"]
    assert snapshot["amount_due"] == "412.18"
    for absent in (
        "next_due_date",
        "payoff_amount",
        "payoff_through_date",
        "interest_ytd",
        "interest_prior_year",
        "late_fees",
    ):
        assert snapshot[absent] is None


async def test_zero_is_distinct_from_missing(client) -> None:
    acct = await _create_account(client, "Line", "heloc")
    body = (
        await client.post(
            f"/api/accounts/{acct['id']}/heloc/snapshots",
            json={"as_of": "2026-08-20", "late_fees": "0", "amount_due": None},
        )
    ).json()
    # A genuine zero serializes as an exact zero, never as absent.
    assert body["snapshot"]["late_fees"] == "0.00"
    assert body["snapshot"]["amount_due"] is None


async def test_sentinel_payoff_date_is_stored_as_absent(client) -> None:
    acct = await _create_account(client, "Line", "heloc")
    body = (
        await client.post(
            f"/api/accounts/{acct['id']}/heloc/snapshots",
            json={
                "as_of": "2026-08-20",
                "payoff_amount": "42618.44",
                "payoff_through_date": "1900-01-01",
                "next_due_date": "1900-01-01",
            },
        )
    ).json()
    assert body["snapshot"]["payoff_through_date"] is None
    assert body["snapshot"]["next_due_date"] is None


async def test_terms_can_be_cleared_through_the_account_boundary(client) -> None:
    acct = await _create_account(
        client, "Line", "heloc", credit_limit="100000", interest_rate="7.375"
    )
    resp = await client.patch(
        f"/api/accounts/{acct['id']}",
        json={"credit_limit": None, "interest_rate": None},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["credit_limit"] is None
    assert resp.json()["interest_rate"] is None
    detail = (await client.get(f"/api/accounts/{acct['id']}/heloc")).json()
    assert detail["derived"]["available_credit"] is None
    assert detail["derived"]["utilization_percent"] is None


@pytest.mark.parametrize(
    "payload",
    [
        {"as_of": "2026-08-20", "amount_due": "-1.00"},
        {"as_of": "2026-08-20", "payoff_amount": "not-a-number"},
        {"as_of": "2026-08-20", "credit_limit": "-5"},
        {"as_of": "not-a-date"},
        {"amount_due": "1.00"},
    ],
)
async def test_invalid_submission_makes_no_partial_change(client, payload) -> None:
    acct = await _create_account(client, "Line", "heloc", credit_limit="100000")
    resp = await client.post(
        f"/api/accounts/{acct['id']}/heloc/snapshots", json=payload
    )
    assert resp.status_code == 422, resp.text
    # No snapshot was written and the terms are untouched.
    assert (
        await client.get(f"/api/accounts/{acct['id']}/heloc/snapshots")
    ).json() == []
    assert (await client.get(f"/api/accounts/{acct['id']}")).json()[
        "credit_limit"
    ] == "100000.00"


async def test_snapshot_routes_reject_a_non_heloc_account(client) -> None:
    card = await _create_account(client, "Card", "credit")
    assert (await client.get(f"/api/accounts/{card['id']}/heloc")).status_code == 400
    resp = await client.post(
        f"/api/accounts/{card['id']}/heloc/snapshots", json={"as_of": "2026-08-20"}
    )
    assert resp.status_code == 400
    assert (await client.get("/api/accounts/999999/heloc")).status_code == 404


# ---- #0179: the composed detail response -------------------------------------


async def test_detail_composes_ledger_derivations_and_lender_facts(client) -> None:
    acct = await _create_account(client, "Line", "heloc", credit_limit="100000")
    await _commit(client, acct["id"], "heloc_credit_line.qfx")
    await client.post(
        f"/api/accounts/{acct['id']}/heloc/snapshots",
        json={
            "as_of": clock.today().isoformat(),
            "interest_rate": "7.375",
            "amount_due": "412.18",
            "next_due_date": "2026-09-01",
            "payoff_amount": "42618.44",
            "interest_ytd": "1820.37",
            "interest_prior_year": "2611.09",
            "late_fees": "0",
        },
    )

    detail = (await client.get(f"/api/accounts/{acct['id']}/heloc")).json()
    assert detail["account"]["current_balance"] == "-42500.00"
    assert detail["account"]["credit_limit"] == "100000.00"
    assert detail["account"]["interest_rate"] == "7.375"
    assert detail["derived"] == {
        "balance": "-42500.00",
        "amount_owed": "42500.00",
        "account_credit": "0.00",
        "available_credit": "57500.00",
        "utilization_percent": "42.500",
    }
    assert detail["snapshot"]["source"] == "lender_reported"
    assert detail["snapshot_stale"] is False
    assert detail["stale_after_days"] == SNAPSHOT_STALE_AFTER_DAYS


async def test_detail_marks_a_stale_snapshot_without_hiding_the_balance(
    client,
) -> None:
    acct = await _create_account(client, "Line", "heloc", credit_limit="100000")
    await _commit(client, acct["id"], "heloc_credit_line.qfx")
    stale_day = clock.today() - timedelta(days=SNAPSHOT_STALE_AFTER_DAYS + 1)
    await client.post(
        f"/api/accounts/{acct['id']}/heloc/snapshots",
        json={"as_of": stale_day.isoformat(), "amount_due": "412.18"},
    )

    detail = (await client.get(f"/api/accounts/{acct['id']}/heloc")).json()
    assert detail["snapshot_stale"] is True
    assert detail["derived"]["balance"] == "-42500.00"
    assert detail["derived"]["available_credit"] == "57500.00"


async def test_detail_reports_an_over_limit_facility_honestly(client) -> None:
    acct = await _create_account(client, "Line", "heloc", credit_limit="1000.00")
    await _commit(client, acct["id"], "heloc_credit_line.qfx")
    detail = (await client.get(f"/api/accounts/{acct['id']}/heloc")).json()
    assert Decimal(detail["derived"]["available_credit"]) < 0
    assert Decimal(detail["derived"]["utilization_percent"]) > 100


async def test_shared_account_list_shows_the_signed_balance(client) -> None:
    """Everywhere midinero labels a value "Balance", a HELOC that owes money
    reads negative — exactly as a credit card does."""
    acct = await _create_account(client, "Line", "heloc", credit_limit="100000")
    await _commit(client, acct["id"], "heloc_credit_line.qfx")
    listed = {a["name"]: a for a in (await client.get("/api/accounts")).json()}
    assert listed["Line"]["current_balance"] == "-42500.00"

    page = await _ledger(client, acct["id"])
    # Running balances stay signed too — no HELOC sign conversion anywhere.
    assert all(Decimal(e["running_balance"]) < 0 for e in page["entries"])


async def test_a_recurring_series_cannot_target_a_heloc(client) -> None:
    """A schedule only makes sense against money you spend or receive in a bank
    account — the new kind is excluded, like a credit card."""
    acct = await _create_account(client, "Line", "heloc")
    payee = await client.post("/api/payees", json={"name": "Lender"})
    assert payee.status_code in (200, 201), payee.text
    resp = await client.post(
        "/api/recurring",
        json={
            "kind": "bill",
            "payee_id": payee.json()["id"],
            "account_id": acct["id"],
            "amount": "412.18",
            "frequency": "monthly",
            "next_date": "2026-09-01",
        },
    )
    assert resp.status_code == 400, resp.text
    assert "bank account" in resp.json()["detail"]


# ---- #0180: what the chat agent can see --------------------------------------


async def test_account_tools_expose_the_facility_terms(client) -> None:
    """``list_accounts``/``get_account`` carry the HELOC's terms, so the agent
    is not left reasoning about availability from the balance alone."""
    from app import agent_tools
    from app import repositories as repo

    acct = await _create_account(
        client, "Line", "heloc", credit_limit="100000.00", interest_rate="7.375"
    )
    await _commit(client, acct["id"], "heloc_credit_line.qfx")

    async with SessionFactory() as session:
        account = await repo.get_account(session, acct["id"])
        assert account is not None
        balance = await repo.account_balance(session, acct["id"])
        summary = agent_tools._account_dict(account, balance)

    assert summary["kind"] == "heloc"
    assert summary["credit_limit"] == "100000.00"
    assert summary["interest_rate"] == "7.375"
    # The shared balance the agent reads stays signed.
    assert summary["current_balance"] == "-42500.00"
    # Least privilege is unchanged: no account identifiers in the summary.
    assert "account_number" not in summary
    assert "routing_number" not in summary


async def test_account_tools_report_absent_terms_as_absent(client) -> None:
    """The model must never infer a line or a rate midinero does not hold."""
    from app import agent_tools
    from app import repositories as repo

    acct = await _create_account(client, "Line", "heloc")
    card = await _create_account(client, "Card", "credit")
    async with SessionFactory() as session:
        for account_id in (acct["id"], card["id"]):
            account = await repo.get_account(session, account_id)
            assert account is not None
            summary = agent_tools._account_dict(account, Decimal("0"))
            assert summary["credit_limit"] is None
            assert summary["interest_rate"] is None


#: The reporting surface carries money as integer minor units in `_cents`
#: columns and utilization in thousandths of a percent (#0304), because that is
#: what keeps SQL arithmetic exact. The reconciliation these tests exist for is
#: against `app/heloc.py`'s decimals, so the row is converted back here, once,
#: rather than every assertion learning the storage unit.
_DECIMAL_COLUMNS = {
    "opening_balance_cents": ("opening_balance", MONEY_SCALE),
    "current_balance_cents": ("current_balance", MONEY_SCALE),
    "statement_balance_cents": ("statement_balance", MONEY_SCALE),
    "credit_limit_cents": ("credit_limit", MONEY_SCALE),
    "amount_owed_cents": ("amount_owed", MONEY_SCALE),
    "available_credit_cents": ("available_credit", MONEY_SCALE),
    "utilization_millipercent": ("utilization_percent", 3),
    "interest_rate_micros": ("interest_rate", 6),
    "amount_due_cents": ("amount_due", MONEY_SCALE),
    "payoff_amount_cents": ("payoff_amount", MONEY_SCALE),
    "interest_ytd_cents": ("interest_ytd", MONEY_SCALE),
    "interest_prior_year_cents": ("interest_prior_year", MONEY_SCALE),
    "late_fees_cents": ("late_fees", MONEY_SCALE),
}


def _decimals(row: Mapping[str, object]) -> dict:
    """A reporting row with its scaled integers read back as decimals."""
    out = dict(row)
    for stored, (name, scale) in _DECIMAL_COLUMNS.items():
        if stored in out:
            value = out.pop(stored)
            out[name] = None if value is None else from_minor_units(int(value), scale)
    return out


async def _reporting_row(account_id: int) -> dict:
    async with SessionFactory() as session:
        row = (
            (
                await session.execute(
                    text(
                        "SELECT * FROM agent_reporting_accounts WHERE account_id = :id"
                    ),
                    {"id": account_id},
                )
            )
            .mappings()
            .one()
        )
    return _decimals(row)


@pytest.mark.parametrize(
    ("limit", "expected_available"),
    [
        ("100000.00", "57500.00"),  # ordinary
        ("10000.00", "-32500.00"),  # over-limit: the overage, not a zero floor
        ("0", None),  # a zero line has no meaningful utilization
    ],
)
async def test_reporting_derivations_reconcile_with_the_python_twin(
    client, limit, expected_available
) -> None:
    """The ``agent_reporting`` SQL is a *twin* of ``app/heloc.py`` — same zero
    floor, same un-floored availability, same zero-limit rule — so a SQL answer
    and a screen answer cannot disagree."""
    acct = await _create_account(client, "Line", "heloc", credit_limit=limit)
    await _commit(client, acct["id"], "heloc_credit_line.qfx")

    row = await _reporting_row(acct["id"])
    balance = row["current_balance"]
    assert balance == Decimal("-42500.00")

    assert row["amount_owed"] == amount_owed(balance)
    assert row["available_credit"] == available_credit(Decimal(limit), balance)
    assert row["utilization_percent"] == utilization(Decimal(limit), balance)
    if expected_available is not None:
        assert row["available_credit"] == Decimal(expected_available)


async def test_reporting_derivations_follow_an_overpaid_facility(client) -> None:
    acct = await _create_account(client, "Line", "heloc", credit_limit="100000.00")
    entry = await client.post(
        f"/api/accounts/{acct['id']}/ledger",
        json={
            "date": "2026-08-01",
            "amount": "250.00",
            "payee": "Overpayment",
            "kind": "manual",
        },
    )
    assert entry.status_code in (200, 201), entry.text

    row = await _reporting_row(acct["id"])
    balance = row["current_balance"]
    assert balance == Decimal("250.00")
    # The zero floor holds in SQL too: an overpaid facility owes nothing.
    assert row["amount_owed"] == amount_owed(balance) == Decimal("0.00")
    assert row["available_credit"] == Decimal("100000.00")
    assert row["utilization_percent"] == Decimal("0.000")


async def test_reporting_omits_the_derivations_without_a_credit_limit(client) -> None:
    acct = await _create_account(client, "Line", "heloc")
    await _commit(client, acct["id"], "heloc_credit_line.qfx")
    row = await _reporting_row(acct["id"])
    assert row["credit_limit"] is None
    assert row["available_credit"] is None
    assert row["utilization_percent"] is None
    # Amount owed needs no limit, so it is still available.
    assert row["amount_owed"] == Decimal("42500.00")


async def test_reporting_derivations_are_null_for_non_heloc_accounts(client) -> None:
    """A card's balance can never be read as a HELOC's availability."""
    card = await _create_account(client, "Card", "credit")
    await _commit(client, card["id"], "credit_singleline.qfx")
    row = await _reporting_row(card["id"])
    assert row["account_kind"] == "credit"
    assert row["amount_owed"] is None
    assert row["available_credit"] is None
    assert row["utilization_percent"] is None
    assert row["credit_limit"] is None
    # The signed balance is untouched by the new columns.
    assert row["current_balance"] != 0


async def test_reporting_exposes_lender_snapshot_history_with_a_latest_flag(
    client,
) -> None:
    acct = await _create_account(client, "Line", "heloc", credit_limit="100000")
    for as_of, due in (("2026-07-20", "400.00"), ("2026-08-20", "412.18")):
        resp = await client.post(
            f"/api/accounts/{acct['id']}/heloc/snapshots",
            json={"as_of": as_of, "amount_due": due, "late_fees": "0"},
        )
        assert resp.status_code == 201, resp.text

    async with SessionFactory() as session:
        rows = (
            (
                await session.execute(
                    text(
                        "SELECT as_of, amount_due_cents, late_fees_cents, "
                        "is_latest, account_name "
                        "FROM agent_reporting_heloc_snapshots "
                        "ORDER BY as_of DESC"
                    )
                )
            )
            .mappings()
            .all()
        )

    decimals = [_decimals(r) for r in rows]
    assert [str(r["as_of"]) for r in decimals] == ["2026-08-20", "2026-07-20"]
    # History is visible, and the current report is directly selectable.
    # SQLite has no boolean type; the view's flag is 1/0.
    assert [bool(r["is_latest"]) for r in decimals] == [True, False]
    assert decimals[0]["amount_due"] == Decimal("412.18")
    # A genuine zero survives into the view as zero, not as absent.
    assert decimals[0]["late_fees"] == Decimal("0.00")
    assert decimals[0]["account_name"] == "Line"


async def test_reporting_snapshot_fields_stay_independently_absent(client) -> None:
    acct = await _create_account(client, "Line", "heloc")
    await client.post(
        f"/api/accounts/{acct['id']}/heloc/snapshots",
        json={"as_of": "2026-08-20", "amount_due": "412.18"},
    )
    async with SessionFactory() as session:
        row = _decimals(
            (
                await session.execute(
                    text("SELECT * FROM agent_reporting_heloc_snapshots")
                )
            )
            .mappings()
            .one()
        )
    assert row["amount_due"] == Decimal("412.18")
    for absent in ("payoff_amount", "payoff_through_date", "late_fees"):
        assert row[absent] is None


async def test_the_curated_surface_never_widens_to_a_base_table(client) -> None:
    """#0180 must not widen the model-facing boundary, and #0304 must not either.

    The `midinero_ro` role and its grants are gone; what enforces this now is
    the authorizer in `app/reporting.py`, so the test drives the agent's own
    executor rather than `SET ROLE`.
    """
    from app.config import Settings  # noqa: PLC0415
    from app.sql_query import (  # noqa: PLC0415
        FinancialQueryError,
        execute_financial_query,
    )

    settings = Settings(
        _env_file=None, database_url=os.environ["MIDINERO_DATABASE_URL"]
    )
    # The curated views are readable...
    await execute_financial_query(
        settings, "SELECT count(*) FROM agent_reporting_heloc_snapshots"
    )
    await execute_financial_query(
        settings, "SELECT amount_owed_cents FROM agent_reporting_accounts"
    )
    # ...the base table is not.
    with pytest.raises(FinancialQueryError):
        await execute_financial_query(settings, "SELECT * FROM heloc_snapshots")
