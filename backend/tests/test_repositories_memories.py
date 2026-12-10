"""Integration tests for the agentic-memory repository layer (AC.1/AC.3/AC.4).

Runs against ``MIDINERO_DATABASE_URL`` (the disposable test database) like
``tests/test_integration.py``. Exercises ``create_memory``/``search_memories``
over the ``memories_fts`` full-text index and the triggers that keep it in
step with ``memories`` (#0327).
"""

from __future__ import annotations

import os

import pytest
from sqlalchemy import text

import app.repositories as repo
from app.db import SessionFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("MIDINERO_DATABASE_URL"),
        reason="MIDINERO_DATABASE_URL not set",
    ),
]


@pytest.fixture(autouse=True)
async def _clean_db() -> None:
    from app.db import engine

    async with SessionFactory() as session:
        await session.execute(text("DELETE FROM memories"))
        await session.commit()
    await engine.dispose()
    yield
    await engine.dispose()


async def _found(query: str, *, archived: bool = False) -> list[str]:
    async with SessionFactory() as session:
        hits = await repo.search_memories(
            session, query=query, limit=5, archived=archived
        )
    return [memory.content for memory, _ in hits]


async def test_create_memory_roundtrip_and_search() -> None:
    """AC.3/AC.4 — a stored memory is found by a word it contains, with its
    metadata and a positive relevance score."""
    async with SessionFactory() as session:
        first = await repo.create_memory(
            session, content="prefers espresso", kind="preference", importance=2
        )
        await repo.create_memory(session, content="goal: save 10k", kind="goal")
        await session.commit()
        assert first.id > 0

        hits = await repo.search_memories(session, query="espresso", limit=5)
        assert [m.content for m, _ in hits] == ["prefers espresso"]
        mem, score = hits[0]
        assert mem.kind == "preference"
        assert mem.importance == 2
        assert score > 0
        assert await repo.count_memories(session) == 2


async def test_words_that_overlap_after_stemming_are_found() -> None:
    async with SessionFactory() as session:
        await repo.create_memory(session, content="Pays the mortgage monthly")
        await repo.create_memory(session, content="Groceries are bought weekly")
        await session.commit()

    assert await _found("mortgage payments") == ["Pays the mortgage monthly"]
    assert await _found("buying grocery") == ["Groceries are bought weekly"]


async def test_a_query_with_no_matching_terms_finds_nothing() -> None:
    async with SessionFactory() as session:
        await repo.create_memory(session, content="prefers espresso")
        await session.commit()

    assert await _found("tennis") == []
    assert await _found("") == []
    assert await _found("  * : ( ) ") == []


@pytest.mark.parametrize(
    "query",
    [
        '"espresso',
        "espresso NEAR",
        "NEAR(espresso milk, 1)",
        "espresso*",
        "content:espresso",
        "memories_fts:espresso",
        "espresso AND",
        "NOT espresso",
        "^espresso",
        "espresso OR",
    ],
)
async def test_fts5_syntax_in_the_query_neither_raises_nor_changes_it(
    query: str,
) -> None:
    async with SessionFactory() as session:
        await repo.create_memory(session, content="prefers espresso")
        await session.commit()

    assert await _found(query) == ["prefers espresso"]


async def test_more_matching_terms_rank_first() -> None:
    async with SessionFactory() as session:
        one = await repo.create_memory(session, content="rent is due monthly")
        both = await repo.create_memory(session, content="rent is paid by check")
        await repo.create_memory(session, content="salary arrives on Friday")
        await session.commit()
        hits = await repo.search_memories(session, query="check rent", limit=5)

    assert [m.id for m, _ in hits] == [both.id, one.id]
    assert hits[0][1] > hits[1][1]


async def test_equal_scores_break_on_id() -> None:
    async with SessionFactory() as session:
        ids = [
            (await repo.create_memory(session, content="rent is due")).id
            for _ in range(3)
        ]
        await session.commit()
        hits = await repo.search_memories(session, query="rent", limit=5)

    assert [m.id for m, _ in hits] == ids
    assert len({score for _, score in hits}) == 1


async def test_search_limit_and_archived_exclusion() -> None:
    """AC.4 — ``search_memories`` honors ``limit`` and excludes archived rows."""
    async with SessionFactory() as session:
        a = await repo.create_memory(session, content="fact a about taxes")
        await repo.create_memory(session, content="fact b about taxes")
        await session.commit()

        assert len(await repo.search_memories(session, query="taxes", limit=1)) == 1
        assert await repo.search_memories(session, query="taxes", limit=0) == []
        # Nothing is archived yet, so archived=True finds nothing.
        assert (
            await repo.search_memories(session, query="taxes", limit=5, archived=True)
            == []
        )

        assert await repo.archive_memory(session, a.id) is True
        await session.commit()
        # Archiving a missing id is a no-op.
        assert await repo.archive_memory(session, 999999) is False

    assert await _found("taxes") == ["fact b about taxes"]
    assert await _found("taxes", archived=True) == ["fact a about taxes"]


async def test_the_index_follows_updates_and_deletes() -> None:
    """The triggers keep ``memories_fts`` in step on every write path,
    including SQL that bypasses the ORM."""
    async with SessionFactory() as session:
        mem = await repo.create_memory(session, content="likes hiking")
        await session.execute(
            text(
                "INSERT INTO memories (content, archived) VALUES ('raw sql sailing', 0)"
            )
        )
        await session.commit()
        mem_id = mem.id

    assert await _found("sailing") == ["raw sql sailing"]

    async with SessionFactory() as session:
        await session.execute(
            text("UPDATE memories SET content = 'likes cycling' WHERE id = :id"),
            {"id": mem_id},
        )
        await session.commit()
    assert await _found("hiking") == []
    assert await _found("cycling") == ["likes cycling"]

    async with SessionFactory() as session:
        await session.execute(
            text("DELETE FROM memories WHERE id = :id"), {"id": mem_id}
        )
        await session.commit()
        # 'integrity-check' raises if the index and its content table disagree.
        await session.execute(
            text("INSERT INTO memories_fts(memories_fts) VALUES ('integrity-check')")
        )
    assert await _found("cycling") == []


async def test_list_recent_memories() -> None:
    """``list_recent_memories`` returns most-recent first, unarchived by default."""
    async with SessionFactory() as session:
        await repo.create_memory(session, content="older")
        await repo.create_memory(session, content="newer")
        await session.commit()
        recent = await repo.list_recent_memories(session, limit=10)
        assert [m.content for m in recent] == ["newer", "older"]
