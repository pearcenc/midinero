"""Refusing to serve against the wrong schema (story #0214).

A container brings the code and its migrations together, so "the database is one
migration behind" stops being a thing a human noticed and becomes a thing the
boot has to answer. These are the unit tests for that answer; the integration
suite proves the live test database satisfies it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app import schema_version
from app.schema_version import SchemaVersionError

_REVISION = re.compile(r"^revision(?::\s*str)?\s*=\s*[\"']([^\"']+)[\"']", re.M)
_DOWN = re.compile(
    r"^down_revision(?::[^=]+)?\s*=\s*(?:[\"']([^\"']+)[\"']|None)", re.M
)


class _Result:
    def __init__(self, row: tuple[str] | None) -> None:
        self._row = row

    def first(self) -> tuple[str] | None:
        return self._row


class _Session:
    """Just enough session to answer (or refuse) the one revision query."""

    def __init__(self, row: tuple[str] | None = None, raises: Exception | None = None):
        self._row, self._raises = row, raises
        self.rolled_back = False

    async def execute(self, _statement: object) -> _Result:
        if self._raises is not None:
            raise self._raises
        return _Result(self._row)

    async def rollback(self) -> None:
        self.rolled_back = True


def test_the_head_is_the_one_revision_nothing_supersedes() -> None:
    """Derived from the scripts themselves, so a new migration moves it."""
    versions = Path(schema_version.ALEMBIC_INI).parent / "alembic" / "versions"
    revisions, supersede = set(), set()
    for script in sorted(versions.glob("[0-9]*.py")):
        text = script.read_text(encoding="utf-8")
        found = _REVISION.search(text)
        assert found, script.name
        revisions.add(found.group(1))
        down = _DOWN.search(text)
        if down and down.group(1):
            supersede.add(down.group(1))
    assert schema_version.head_revision() in revisions
    assert revisions - supersede == {schema_version.head_revision()}


async def test_a_database_at_head_is_accepted() -> None:
    session = _Session(row=(schema_version.head_revision(),))
    assert await schema_version.require_head(session) == (  # type: ignore[arg-type]
        schema_version.head_revision()
    )


#: A revision this build does not contain, standing in for "one behind". It is
#: deliberately not a real revision id: the chain is one baseline since #0303,
#: so there is no older revision to name.
_BEHIND = "0000_before_the_baseline"


async def test_a_database_behind_head_refuses_to_serve() -> None:
    """The unmigrated container: serving would fail one request at a time."""
    session = _Session(row=(_BEHIND,))
    with pytest.raises(SchemaVersionError) as exc:
        await schema_version.require_head(session)  # type: ignore[arg-type]
    assert _BEHIND in str(exc.value)
    assert schema_version.head_revision() in str(exc.value)
    assert "Refusing to serve" in str(exc.value)


async def test_a_database_ahead_of_head_also_refuses() -> None:
    """The rollback case: this build cannot know what it does not contain."""
    session = _Session(row=("9999_from_a_newer_image",))
    with pytest.raises(SchemaVersionError, match="9999_from_a_newer_image"):
        await schema_version.require_head(session)  # type: ignore[arg-type]


@pytest.mark.parametrize("error", ["operational", "programming"])
async def test_a_database_that_was_never_migrated_says_so(error: str) -> None:
    """Both spellings of "no such table": SQLite's and PostgreSQL's (#0303)."""
    from sqlalchemy.exc import OperationalError, ProgrammingError

    raised = OperationalError if error == "operational" else ProgrammingError
    session = _Session(
        raises=raised("SELECT version_num", None, Exception("no such table"))
    )
    assert await schema_version.stored_revision(session) is None  # type: ignore[arg-type]
    assert session.rolled_back is True
    with pytest.raises(
        SchemaVersionError, match=re.escape(schema_version.NEVER_MIGRATED)
    ):
        await schema_version.require_head(session)  # type: ignore[arg-type]


def test_the_refusal_says_what_to_do_about_it() -> None:
    """A boot failure nobody can act on is only half a check."""
    session = _Session(row=(_BEHIND,))
    import asyncio

    with pytest.raises(SchemaVersionError) as exc:
        asyncio.run(schema_version.require_head(session))  # type: ignore[arg-type]
    message = str(exc.value)
    assert "MIDINERO_MIGRATE_ON_START" in message
    assert "make migrate" in message
