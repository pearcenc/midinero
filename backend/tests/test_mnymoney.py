"""Unit tests for the self-contained MS Money parser (app.mnymoney).

``schema.py`` and ``bills.py`` are pure derivations, so they are tested (to
100% line coverage) without a database or a JVM — the ``MoneyBook`` in the
bills test is built from tiny CSV fixtures written to a temp dir, not from a
decrypted ``.mny``. ``docs/testing.md`` doctrine: derivations are pure and
unit-tested.
"""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest

from app.mnymoney import bills, schema
from app.mnymoney.tables import MoneyBook, money, parse_date

# ----------------------------------------------------------------------------
# schema.py — pure cadence / series decoding
# ----------------------------------------------------------------------------


def test_is_template() -> None:
    # 0x200000 == 2097152 is the schedule-template bit.
    assert schema.is_template("2097152") is True
    assert schema.is_template("0") is False
    assert schema.is_template("32") is False  # split-parent bit only
    assert schema.is_template(None) is False
    assert schema.is_template("not-a-number") is False  # int() raises


def test_series_open() -> None:
    # unlimited -> always open
    assert schema.series_open({"cInstMax": "-1"}) is True
    assert schema.series_open({"iinstNextUnpaid": "5"}) is True  # default unlimited
    # finite with instances remaining -> open
    assert schema.series_open({"cInstMax": "5", "iinstNextUnpaid": "3"}) is True
    # finite, all used up -> closed
    assert schema.series_open({"cInstMax": "3", "iinstNextUnpaid": "3"}) is False
    # unparseable cap -> conservative: open
    assert schema.series_open({"cInstMax": "abc", "iinstNextUnpaid": "0"}) is True


def test_cadence() -> None:
    assert schema.cadence("0", None) == ("one-time", None)
    assert schema.cadence("3", "1.0") == ("monthly", 30.44)
    assert schema.cadence("2", "0.5") == ("every 2 weeks", 14.0)
    assert schema.cadence("3", "2.0") == ("2x per month", 15.22)
    # unknown unit code -> label describes the raw pair, period None
    label, period = schema.cadence("9", "1")
    assert label == "frq=9/1"
    assert period is None
    # zero instances per unit -> not derivable
    assert schema.cadence("3", "0")[1] is None
    # non-numeric instances-per-unit falls back to 1.0
    assert schema.cadence("3", "abc") == ("monthly", 30.44)


def test_money_label() -> None:
    assert schema.money_label("0", None) == "Only once"
    assert schema.money_label("2", "1.0") == "Weekly"
    assert schema.money_label("5", "2.0") == "Twice a year"
    # unlisted combo falls back to the cadence label, capitalized
    assert schema.money_label("3", "3") == "3x per month"


def test_add_months() -> None:
    assert schema.add_months(datetime.date(2026, 1, 15), 1) == datetime.date(
        2026, 2, 15
    )
    assert schema.add_months(datetime.date(2026, 1, 31), 1) == datetime.date(
        2026, 2, 28
    )
    assert schema.add_months(datetime.date(2026, 12, 15), 2) == datetime.date(
        2027, 2, 15
    )


def test_step_date() -> None:
    d = datetime.date(2026, 1, 10)
    assert schema.step_date(None, "3", "1.0", 1) is None
    assert schema.step_date(d, "0", "1.0", 1) == d  # one-time: no step
    assert schema.step_date(d, "3", "1.0", 0) == d  # n<=0: no step
    assert schema.step_date(d, "9", "1.0", 1) == d  # unknown unit: no step
    # calendar month step, clamped
    assert schema.step_date(datetime.date(2026, 1, 31), "3", "1.0", 1) == datetime.date(
        2026, 2, 28
    )
    # fixed day-count step for week/daily
    assert schema.step_date(d, "1", "1.0", 2) == datetime.date(2026, 1, 12)
    # sub-month (every other week) falls back to day-count
    assert schema.step_date(d, "2", "0.5", 1) == datetime.date(2026, 1, 24)


# ----------------------------------------------------------------------------
# tables.py — MoneyBook + value/date decoding
# ----------------------------------------------------------------------------


def test_parse_date_and_money() -> None:
    assert parse_date("") is None
    assert parse_date(schema.NULL_DATE) is None
    assert parse_date("2026-09-01") == datetime.date(2026, 9, 1)
    assert money("-123.45") == -123.45
    assert money("abc") == 0.0
    assert money(None) == 0.0


# --- CSV fixtures --------------------------------------------------------------


def _write(tmp: Path, name: str, header: str, rows: list[str]) -> None:
    body = "\n".join([header, *rows, ""])
    (tmp / f"{name}.csv").write_text(body, encoding="utf-8")


def test_source_labels_resolve_independent_hierarchies_and_missing_handles(tmp_path):
    _write(tmp_path, "TRN", "htrn", [])
    _write(
        tmp_path,
        "CAT",
        "hcat,szFull,hcatParent",
        ["1,Category,", "2,Child,1", "3,Project,", "4,Phase,3", "5,Region,"],
    )
    book = MoneyBook(tmp_path)
    assert book.source_labels({"hcat": "2", "lHcls1": "4", "lHcls2": "5"}) == {
        "category": "Category:Child",
        "classification1": "Project:Phase",
        "classification2": "Region",
    }
    assert book.source_labels({"hcat": "-1", "lHcls1": "0", "lHcls2": "999"}) == {}
    assert book.source_labels({}) == {}


def _book(tmp: Path) -> MoneyBook:
    _write(
        tmp,
        "ACCT",
        "hacct,szFull",
        ["1,Checking"],
    )
    _write(
        tmp,
        "PAY",
        "hpay,szFull",
        ["10,Acme Power", "11,Payroll"],
    )
    _write(
        tmp,
        "CAT",
        "hcat,szFull,hcatParent",
        ["20,Auto,22", "21,Income,", "22,EXPENSE,"],
    )
    _write(
        tmp,
        "TRN",
        "htrn,grftt,amt,lHpay,hacct,hcat,hbillHead,dt,memo",
        [
            "100,2097152,-100.00,10,1,20,,2025-01-01,",  # S1 head template
            "200,2097152,-123.45,10,1,20,1,2026-09-01,",  # S1 tpl
            "201,0,-123.45,10,1,20,1,2026-08-01,",  # S1 posting
            "300,2097152,-50.00,10,1,20,3,2026-09-01,",  # S3 tpl
            "400,2097152,,10,1,20,4,2026-09-01,",  # S4 tpl (empty amount)
            "500,2097152,2500.00,11,1,21,5,2026-09-01,",  # S5 tpl
            "501,0,2500.00,11,1,21,5,2026-08-21,",  # S5 posting
            "600,2097152,-10.00,10,1,20,6,2026-07-31,",  # S6 tpl
        ],
    )
    _write(
        tmp,
        "BILL",
        "hbill,hbillHead,iinstNextUnpaid,cInstMax,dt,dtMax,lHtrn,iinst,frq,cFrqInst",
        [
            # S1 open bill, current instance exists, no end date
            "1,1,5,-1,2025-01-01,,100,0,3,1.0",
            "5,1,5,-1,2026-09-01,,200,5,3,1.0",
            # S2 finished series (instances used up) -> skipped
            "2,2,3,3,,,102,0,3,1.0",
            # S3 open but past end date -> skipped
            "3,3,1,-1,,2020-01-01,103,0,3,1.0",
            "1,3,1,-1,2026-09-01,,300,1,3,1.0",
            # S4 open, but current instance has no amount -> skipped
            "4,4,1,-1,,2419-01-01,104,0,3,1.0",
            "1,4,1,-1,2026-09-01,,400,1,3,1.0",
            # S5 open deposit, instance exists, real posting -> kept
            "5,5,1,-1,,2419-01-01,105,0,5,2.0",
            "1,5,1,-1,2026-09-01,,500,1,5,2.0",
            # S6 open, current instance not materialised -> projected
            "6,6,7,-1,,2419-01-01,106,0,3,1.0",
            "1,6,7,-1,2026-07-31,,600,1,3,1.0",
        ],
    )
    _write(
        tmp,
        "TRN_SPLIT",
        "htrn,htrnParent,iSplit",
        ["200,100,0"],
    )
    return MoneyBook(str(tmp))


def test_moneybook_methods(tmp_path: Path) -> None:
    book = _book(tmp_path)
    assert book.account("1") == "Checking"
    assert book.payee("11") == "Payroll"
    assert book.category("20") == "EXPENSE:Auto"
    assert book.category("21") == "Income"
    # postings() excludes schedule templates; templates() keeps them
    assert {r["htrn"] for r in book.postings()} == {"201", "501"}
    assert len(book.templates()) == 6
    assert book.split_parents() == {"200": "100"}
    assert book.by_htrn("200")["amt"] == "-123.45"
    assert book.by_htrn("9999") == {}
    hist = book.bill_history()
    assert hist["1"] == [(datetime.date(2026, 8, 1), -123.45)]
    assert hist["5"] == [(datetime.date(2026, 8, 21), 2500.0)]


# ----------------------------------------------------------------------------
# bills.py — the Bills-summary view
# ----------------------------------------------------------------------------


def test_build_bills_view(tmp_path: Path) -> None:
    rows = bills.build(_book(tmp_path), asof=datetime.date(2026, 8, 18))
    # S2 (finished), S3 (past end), S4 (no amount) are excluded -> S1, S6, S5.
    assert [r["hbill"] for r in rows] == ["1", "6", "5"]
    s1 = rows[0]
    assert s1["kind"] == "bill"
    assert s1["payee"] == "Acme Power"
    assert s1["amount"] == -123.45
    assert s1["frequency"] == "Monthly"
    assert s1["next_due"] == "2026-09-01"
    assert s1["last_posted"] == "2026-08-01"
    assert s1["account"] == "Checking"
    assert s1["category"] == "EXPENSE:Auto"
    assert s1["head_amount"] == -100.0
    assert s1["due_projected"] == ""  # instance exists

    s6 = rows[1]
    assert s6["due_projected"] == "yes"
    # projected: 2026-07-31 stepped by 6 months -> 2027-01-31
    assert s6["next_due"] == "2027-01-31"
    assert s6["last_posted"] == ""  # no real posting on this series

    s5 = rows[2]
    assert s5["kind"] == "deposit"
    assert s5["amount"] == 2500.0
    assert s5["frequency"] == "Twice a year"
    assert s5["category"] == "Income"
    assert s5["last_posted"] == "2026-08-21"


def test_moneybook_requires_trn(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        MoneyBook(str(tmp_path))


def test_import_excludes_flagged_watch_accounts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import importmoney

    def dump(_path: Path, tables_dir: Path, *, quiet: bool) -> None:
        _write(
            tables_dir,
            "ACCT",
            "hacct,szFull,amtOpen,fWatch",
            [
                "1,Watchlist,100.00,false",
                "2,Watchlist,900.00,true",
                "3,Liste de suivi,800.00,-1",
                "4,Renamed watch account,700.00,1",
                "5,Investments to Watch,200.00,0",
                "6,Everyday Checking,300.00,",
            ],
        )
        _write(tables_dir, "PAY", "hpay,szFull", ["1,Example Payee"])
        _write(
            tables_dir,
            "TRN",
            "htrn,grftt,amt,hacct,dt,lHpay",
            [f"{handle},0,-10.00,{handle},2026-01-01,1" for handle in range(1, 7)]
            + [
                f"{handle + 10},2097152,-10.00,{handle},2026-01-01,1"
                for handle in range(1, 7)
            ],
        )
        _write(
            tables_dir,
            "BILL",
            "hbill,hbillHead,iinstNextUnpaid,cInstMax,dt,dtMax,lHtrn,iinst,frq,cFrqInst",
            [
                f"{handle},{handle},0,-1,2026-01-01,,{handle + 10},0,3,1.0"
                for handle in range(1, 7)
            ],
        )

    monkeypatch.setattr(importmoney.mny_export, "run", dump)

    parsed = importmoney.parse_money_all(b"unused by the stub", "test")

    assert parsed.account_openings == {
        "Watchlist": "100.00",
        "Investments to Watch": "200.00",
        "Everyday Checking": "300.00",
    }
    assert [row.fitid for row in parsed.postings] == ["mny:1", "mny:5", "mny:6"]
    assert sorted(row.money_account for row in parsed.series) == sorted(
        parsed.account_openings
    )


def test_native_category_boundaries_survive_parser(tmp_path):
    from app.importmoney import native_label_plan, parse_register_postings

    _write(tmp_path, "ACCT", "hacct,szFull", ["1,Checking"])
    _write(
        tmp_path,
        "CAT",
        "hcat,szFull,hcatParent",
        [
            "1,EXPENSE,",
            "2,Food & Drinks,1",
            "3,Groceries: fresh-food,2",
            "4,Project,",
            "5,Phase,4",
        ],
    )
    _write(
        tmp_path,
        "TRN",
        "htrn,hacct,hcat,lHcls1,dt,amt",
        [
            "1,1,3,5,2026-10-01,-2",
            "2,1,2,5,2026-10-01,-2",
            "3,1,-1,5,2026-10-01,-2",
        ],
    )
    postings = parse_register_postings(MoneyBook(tmp_path))
    assert postings[0].category_parts == (
        "EXPENSE",
        "Food & Drinks",
        "Groceries: fresh-food",
    )
    defaults, conflicts = native_label_plan(postings)
    assert defaults == {
        "category:EXPENSE:Food & Drinks:Groceries: fresh-food": "Food & Drinks-Groceries: fresh-food",
        "category:EXPENSE:Food & Drinks": "Food & Drinks",
    }
    assert conflicts == []
    assert postings[2].category_parts == ()


@pytest.mark.parametrize("rows", [["1,A,2", "2,B,1"], ["1,A,999"]])
def test_native_category_broken_hierarchy_is_refused(tmp_path, rows):
    _write(tmp_path, "TRN", "htrn", [])
    _write(tmp_path, "CAT", "hcat,szFull,hcatParent", rows)
    with pytest.raises(ValueError, match="Money category"):
        MoneyBook(tmp_path).category_parts("1")


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (("EXPENSE", "Food", "Groceries"), "Food-Groceries"),
        (("INCOME", "Work"), "Work"),
        (("My Parent", "A: B-C"), "My Parent-A: B-C"),
        (("Food", "INCOME"), "Food-INCOME"),
        (("EXPENSE",), None),
        (("A", "B", "C"), None),
        (("A", "  "), None),
    ],
)
def test_native_label_plan_depth_and_names(path, expected):
    from app.importmoney import MoneyPosting, native_label_plan

    posting = MoneyPosting(
        "Checking",
        "Vendor",
        None,
        "-1",
        datetime.date(2026, 10, 1),
        "mny:1",
        None,
        category_parts=path,
        source_labels={"category": ":".join(path)},
    )
    defaults, conflicts = native_label_plan([posting, posting])
    source = "category:" + ":".join(path)
    assert defaults == {source: expected}
    assert conflicts == ([source] if expected is None else [])


def test_native_label_plan_refuses_ambiguous_colon_source_keys():
    from app.importmoney import MoneyPosting, native_label_plan

    postings = [
        MoneyPosting(
            "Checking",
            "Vendor",
            None,
            "-1",
            datetime.date(2026, 10, 1),
            f"mny:{i}",
            None,
            category_parts=path,
        )
        for i, path in enumerate([("A:B", "C"), ("A", "B:C")])
    ]
    with pytest.raises(ValueError, match="ambiguous source key"):
        native_label_plan(postings)
