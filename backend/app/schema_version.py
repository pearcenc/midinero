"""Refuse to serve against a schema that is not the one this build expects.

Story #0214. In a checkout the schema and the code move separately and a human
runs `make migrate` deliberately. In a container they arrive together, and
an image whose migrations were never applied would start, answer `/health`, and
then fail on the first query with an error that looks like a bug rather than a
missing step.

So the app asks one question at boot — *is this database at the revision this
build was written against?* — and refuses to serve when the answer is no. Both
directions are refused, for different reasons:

* **Behind head** (or never migrated): the code expects tables and columns that
  are not there. Serving would mean discovering that one request at a time.
* **Ahead of head, or an unknown revision**: this image cannot know what a
  migration it does not contain did to the schema. That is the rollback case:
  roll forward to a build whose head matches the database, or downgrade the
  schema deliberately from a checkout first. Guessing is exactly what must not
  happen quietly — and after v1.0 the file will be somebody's only copy, which
  is what makes this refusal the safety-critical part of the subsystem (#0303).

The check costs one small query at startup and nothing per request.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Final

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import DatabaseError
from sqlalchemy.ext.asyncio import AsyncSession

#: ``backend/alembic.ini``; the migration scripts ship with the image because
#: the entrypoint runs them.
ALEMBIC_INI: Final = Path(__file__).resolve().parents[1] / "alembic.ini"

NEVER_MIGRATED: Final = "(never migrated)"


class SchemaVersionError(RuntimeError):
    """The database is not at the revision this build was written against."""


@lru_cache(maxsize=1)
def head_revision() -> str:
    """The single head this build's migration scripts lead to."""
    heads = ScriptDirectory.from_config(Config(str(ALEMBIC_INI))).get_heads()
    if len(heads) != 1:
        raise SchemaVersionError(
            f"expected exactly one migration head, found {len(heads)}: "
            f"{', '.join(sorted(heads)) or '(none)'}"
        )
    return heads[0]


async def stored_revision(session: AsyncSession) -> str | None:
    """The revision the database records, or ``None`` if it has never run."""
    try:
        result = await session.execute(text("SELECT version_num FROM alembic_version"))
    except DatabaseError:
        # "no such table" is an OperationalError on SQLite and a ProgrammingError
        # on PostgreSQL; DatabaseError is the ancestor of both (#0303).
        await session.rollback()
        return None
    row = result.first()
    return str(row[0]) if row else None


async def require_head(session: AsyncSession) -> str:
    """Return the revision in place, or raise rather than serve against it."""
    expected = head_revision()
    actual = await stored_revision(session)
    if actual == expected:
        return expected
    raise SchemaVersionError(
        f"database schema is at {actual or NEVER_MIGRATED} but this build "
        f"expects {expected}. Refusing to serve: apply the migrations "
        "(the container entrypoint does this unless MIDINERO_MIGRATE_ON_START=0; "
        "a checkout uses `make migrate`), or run the image whose revision "
        "matches this database."
    )
