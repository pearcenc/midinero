"""Write the synthetic demo household to a new database file (#0421).

    cd backend && uv run python -m app.demo_db ../demo [--seed N] [--as-of DATE]

writes ``../demo/midinero.db`` and one QFX statement per account under
``../demo/statements/``. ``make demo-db`` runs it.

**It creates a file and never opens one that already exists.** An existing
database (or WAL sidecar) or statements directory is a refusal, not a wipe. It
takes an output directory rather than a URL and strips every ``MIDINERO_``
variable from the migration's environment, so it cannot be pointed at a database
somebody uses. The rows come from :func:`app.demo_household.generate`; this
module only inserts them through the models.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app import appdir, clock
from app.db import configure_sqlite_engine
from app.demo_household import DEMO_FID, Household, generate, render_qfx
from app.models import (
    LABEL_PALETTE,
    Account,
    AccountIdentifier,
    AccountKind,
    EntryKind,
    EntrySource,
    HelocSnapshot,
    IdentifierKind,
    Import,
    ImportBatch,
    Label,
    LedgerEntry,
    LedgerOccurrenceLink,
    LinkSource,
    LinkStatus,
    OccurrenceStatus,
    Payee,
    RecurringItem,
    RecurringKind,
    RecurringOccurrence,
    Transfer,
)

DATABASE_NAME = "midinero.db"
STATEMENTS_DIR = "statements"
DEFAULT_SEED = 421

_BACKEND = Path(__file__).resolve().parents[1]


class DemoExistsError(FileExistsError):
    """The output is already there; the generator never overwrites anything."""


def database_url(path: Path) -> str:
    return f"sqlite+aiosqlite:///{path}"


def refuse_existing(directory: Path, database_name: str = DATABASE_NAME) -> None:
    """Raise before anything is written if any output already exists."""
    database = directory / database_name
    for candidate in (database, Path(f"{database}-wal"), Path(f"{database}-shm")):
        if candidate.exists():
            raise DemoExistsError(f"{candidate} already exists; move it aside first")
    statements = directory / STATEMENTS_DIR
    if statements.exists():
        raise DemoExistsError(f"{statements} already exists; move it aside first")


def create_demo_database(
    directory: Path, *, seed: int, as_of: date, database_name: str = DATABASE_NAME
) -> Household:
    """Generate, migrate, write and export the household into *directory*."""
    directory = directory.resolve()
    refuse_existing(directory, database_name)
    household = generate(seed, as_of)
    directory.mkdir(parents=True, exist_ok=True)
    database = directory / database_name
    _migrate(database)
    asyncio.run(_write(database, household))
    write_statements(directory / STATEMENTS_DIR, household)
    return household


def write_statements(directory: Path, household: Household) -> list[Path]:
    """Write each account's QFX file; the directory must not exist yet."""
    directory.mkdir(parents=True)
    accounts = {account.key: account for account in household.accounts}
    written = []
    for statement in household.statements:
        path = directory / statement.filename
        path.write_text(render_qfx(statement, accounts[statement.account]), "ascii")
        written.append(path)
    return written


def _migrate(database: Path) -> None:
    """Bring the new file to head in a subprocess that sees only its URL.

    A subprocess because :mod:`app.config` reads its URL once, at import; and
    without the caller's ``MIDINERO_`` variables, so nothing else can leak in.
    """
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("MIDINERO_")
    }
    env["MIDINERO_DATABASE_URL"] = database_url(database)
    # A demo database has no app-wide settings to give, and its migration must
    # not create the app's own settings file (#0425).
    with tempfile.TemporaryDirectory(prefix="midinero-demo-") as scratch:
        env["MIDINERO_SETTINGS_FILE"] = str(Path(scratch) / "settings.json")
        env["MIDINERO_SETTINGS_COPY"] = "0"
        completed = subprocess.run(
            [sys.executable, "-m", "app.migrate"],
            cwd=_BACKEND,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    if completed.returncode != 0:
        raise RuntimeError("demo database migration failed:\n" + completed.stderr)


async def _write(database: Path, household: Household) -> None:
    engine = configure_sqlite_engine(create_async_engine(database_url(database)))
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            await write_household(session, household)
            await session.commit()
    finally:
        await engine.dispose()


async def write_household(session: AsyncSession, household: Household) -> None:
    """Insert *household* into an empty, migrated database. The caller commits."""
    labels = {
        name: Label(name=name, color=LABEL_PALETTE[n % len(LABEL_PALETTE)])
        for n, name in enumerate(household.labels, 1)
    }
    payees = {name: Payee(name=name) for name in household.payees}
    session.add_all([*labels.values(), *payees.values()])

    accounts: dict[str, Account] = {}
    for row in household.accounts:
        accounts[row.key] = Account(
            name=row.name,
            kind=AccountKind(row.kind),
            institution_name=row.institution,
            opening_balance=row.opening_balance,
            statement_close_day=row.statement_close_day,
            payment_due_day=row.payment_due_day,
            statement_balance=row.statement_balance,
            statement_balance_asof=row.statement_balance_asof,
            credit_limit=row.credit_limit,
            interest_rate=row.interest_rate,
        )
    session.add_all(accounts.values())
    await session.flush()

    identifiers = {
        row.key: AccountIdentifier(
            account_id=accounts[row.key].id,
            kind=IdentifierKind.CREDIT if row.kind == "credit" else IdentifierKind.BANK,
            routing_number=row.routing_number,
            account_number=row.account_number,
            institution_id=DEMO_FID,
        )
        for row in household.accounts
    }
    session.add_all(identifiers.values())
    await session.flush()

    imports: dict[int, Import] = {}
    for imp in household.imports:
        batch = ImportBatch(source="qfx", completed_at=imp.imported_at)
        session.add(batch)
        await session.flush()
        imports[imp.key] = Import(
            batch_id=batch.id,
            account_id=accounts[imp.account].id,
            identifier_id=identifiers[imp.account].id,
            imported_at=imp.imported_at,
            inserted_count=imp.inserted_count,
            skipped_count=0,
            first_date=imp.first_date,
            last_date=imp.last_date,
        )
    session.add_all(imports.values())
    await session.flush()

    entries = [
        LedgerEntry(
            account_id=accounts[row.account].id,
            date=row.date,
            amount=row.amount,
            payee=row.payee,
            payee_id=payees[row.payee].id if row.source == "manual" else None,
            memo=row.memo,
            check_num=row.check_num,
            kind=EntryKind(row.kind),
            source=EntrySource(row.source),
            fitid=row.fitid,
            import_id=imports[row.import_key].id
            if row.import_key is not None
            else None,
            label_id=labels[row.label].id if row.label is not None else None,
            created_at=row.recorded_at,
            updated_at=row.recorded_at,
        )
        for row in household.entries
    ]
    session.add_all(entries)
    await session.flush()
    session.add_all(
        Transfer(
            from_entry_id=entries[t.from_entry].id, to_entry_id=entries[t.to_entry].id
        )
        for t in household.transfers
    )

    items: dict[int, RecurringItem] = {}
    for series in household.recurring:
        items[series.key] = RecurringItem(
            kind=RecurringKind(series.kind),
            account_id=accounts[series.account].id,
            to_account_id=accounts[series.to_account].id if series.to_account else None,
            payee_id=payees[series.payee].id if series.payee is not None else None,
            amount=series.amount,
            frequency=series.frequency,
            next_date=series.next_date,
            anchor_day=series.anchor_day,
            remaining_count=None,
            memo=series.memo,
            active=series.active,
            budget_only=series.budget_only,
            label_id=labels[series.label].id if series.label is not None else None,
        )
    session.add_all(items.values())
    await session.flush()

    links: list[tuple[RecurringOccurrence, LedgerEntry, str, str]] = []
    for occ in household.occurrences:
        status = OccurrenceStatus(occ.status)
        entry = entries[occ.entry] if occ.entry is not None else None
        occurrence = RecurringOccurrence(
            item_id=items[occ.item].id,
            seq=occ.seq,
            due_date=occ.due_date,
            scheduled_amount=occ.scheduled_amount,
            status=status,
            ledger_entry_id=entry.id
            if entry is not None and status is OccurrenceStatus.ENTERED
            else None,
        )
        session.add(occurrence)
        if entry is not None and occ.link_source and occ.link_status:
            links.append((occurrence, entry, occ.link_source, occ.link_status))
    await session.flush()
    session.add_all(
        LedgerOccurrenceLink(
            ledger_entry_id=entry.id,
            occurrence_id=occurrence.id,
            source=LinkSource(source),
            status=LinkStatus(status),
        )
        for occurrence, entry, source, status in links
    )

    session.add_all(
        HelocSnapshot(
            account_id=accounts[snap.account].id,
            as_of=snap.as_of,
            amount_due=snap.amount_due,
            next_due_date=snap.next_due_date,
            payoff_amount=snap.payoff_amount,
            payoff_through_date=snap.payoff_through_date,
            interest_ytd=snap.interest_ytd,
            interest_prior_year=snap.interest_prior_year,
            late_fees=snap.late_fees,
        )
        for snap in household.heloc_snapshots
    )
    await session.flush()


def local_today() -> date:
    """Today in the zone the new file adopts when it is migrated (#0311)."""
    zone = appdir.system_timezone() or clock.timezone_name()
    return datetime.now(ZoneInfo(zone)).date()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "directory", type=Path, help="where to write; must not hold output"
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument(
        "--as-of",
        type=date.fromisoformat,
        default=None,
        help="the last day of history (default: today)",
    )
    args = parser.parse_args(argv)
    as_of = args.as_of or local_today()
    try:
        household = create_demo_database(args.directory, seed=args.seed, as_of=as_of)
    except DemoExistsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    directory = args.directory.resolve()
    print(
        f"wrote {len(household.entries)} ledger entries to {directory / DATABASE_NAME}\n"
        f"held back {household.cutoff + timedelta(days=1)} to {household.as_of}: "
        f"statements in {directory / STATEMENTS_DIR}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
