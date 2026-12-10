"""Unit tests for the pure agentic-memory helpers (``app/memory``).

``app/memory`` is a pure module (no DB/IO) shared by the safety gate and the
``remember``/``search_memories`` tools, so it is tested to 100% line coverage
per ``docs/testing.md``.
"""

from __future__ import annotations

import pytest

from app import memory
from app.memory import (
    MEMORY_SEARCH_FOOTER,
    MEMORY_SEARCH_HEADER,
    MEMORY_SEARCH_MAX_TOP_K,
    build_memory_search_context,
    clamp_top_k,
    explicitly_requested_memory,
    is_transient_memory,
    memory_match_expression,
    validate_memory,
    validate_memory_content,
    validate_memory_importance,
    validate_memory_kind,
)
from app.models import MEMORY_MAX_LENGTH


def test_transient_memory_detection_and_explicit_override() -> None:
    assert is_transient_memory("Still need clarification about grocery stores")
    assert is_transient_memory("Candidate transactions pending approval")
    assert not is_transient_memory("The user prefers dedicated grocery stores")
    assert not is_transient_memory(None)
    assert explicitly_requested_memory("Please remember that preference")
    assert not explicitly_requested_memory("Use that preference for this task")
    assert not explicitly_requested_memory(None)


# ---- content -----------------------------------------------------------------


def test_content_valid_returns_none() -> None:
    assert validate_memory_content("save more") is None
    assert validate_memory_content("  spaced  ") is None


def test_content_non_string_returns_error() -> None:
    assert validate_memory_content(None) is not None
    assert validate_memory_content(7) is not None


def test_content_empty_or_blank_returns_error() -> None:
    assert validate_memory_content("") is not None
    assert validate_memory_content("   ") is not None


def test_content_over_length_returns_error() -> None:
    error = validate_memory_content("x" * (MEMORY_MAX_LENGTH + 1))
    assert error is not None
    # Exact bound passes (strip() could shorten; use no surrounding space).
    assert validate_memory_content("x" * MEMORY_MAX_LENGTH) is None


# ---- kind --------------------------------------------------------------------


def test_kind_valid_returns_none() -> None:
    for kind in ("fact", "preference", "goal"):
        assert validate_memory_kind(kind) is None


def test_kind_invalid_returns_error() -> None:
    assert validate_memory_kind("secret") is not None
    assert validate_memory_kind(7) is not None
    assert validate_memory_kind("") is not None


# ---- importance --------------------------------------------------------------


def test_importance_valid_returns_none() -> None:
    assert validate_memory_importance(0) is None
    assert validate_memory_importance(5) is None
    assert validate_memory_importance(3) is None


def test_importance_out_of_range_returns_error() -> None:
    assert validate_memory_importance(-1) is not None
    assert validate_memory_importance(6) is not None


def test_importance_non_int_or_bool_returns_error() -> None:
    assert validate_memory_importance(True) is not None
    assert validate_memory_importance("3") is not None
    assert validate_memory_importance(None) is not None


# ---- combined ----------------------------------------------------------------


def test_validate_memory_valid_returns_none() -> None:
    assert validate_memory("keep", "fact", 0) is None


def test_validate_memory_returns_first_error() -> None:
    # Content error first; even with a bad kind/importance it reports content.
    assert validate_memory("", "secret", 99) == validate_memory_content("")


def test_validate_memory_reports_kind_when_content_ok() -> None:
    assert validate_memory("ok", "secret", 99) == validate_memory_kind("secret")


def test_validate_memory_reports_importance_last() -> None:
    assert validate_memory("ok", "fact", 99) == validate_memory_importance(99)


# ---- top_k bound -------------------------------------------------------------


def test_clamp_top_k_defaults_for_non_int() -> None:
    assert clamp_top_k(None) == 5
    assert clamp_top_k("10") == 5
    assert clamp_top_k(True) == 5


def test_clamp_top_k_in_range_unchanged() -> None:
    assert clamp_top_k(3) == 3
    assert clamp_top_k(5) == 5


def test_clamp_top_k_upper_bound() -> None:
    assert clamp_top_k(MEMORY_SEARCH_MAX_TOP_K + 50) == MEMORY_SEARCH_MAX_TOP_K
    assert clamp_top_k(100) == MEMORY_SEARCH_MAX_TOP_K


def test_clamp_top_k_lower_bound() -> None:
    assert clamp_top_k(0) == 1
    assert clamp_top_k(-3) == 1


def test_clamp_top_k_custom_default() -> None:
    assert clamp_top_k(None, default=2) == 2


# ---- framing -----------------------------------------------------------------


def test_build_context_empty_returns_empty() -> None:
    assert build_memory_search_context([]) == ""


def test_build_context_formats_hits() -> None:
    ctx = build_memory_search_context(
        [
            ("first memory", "fact", 0, 0.90123),
            ("goal memory", "goal", 4, 0.8),
        ]
    )
    lines = ctx.splitlines()
    assert lines[0] == MEMORY_SEARCH_HEADER
    assert lines[-1] == MEMORY_SEARCH_FOOTER
    # Defaults (fact, importance 0) render no extra label.
    assert "1. first memory (relevance 0.901)" in lines[1]
    assert "goal" in lines[2]
    assert "importance 4" in lines[2]
    assert "goal memory (relevance 0.800)" in lines[2]


# ---- the FTS5 match expression (story #0327) --------------------------------


def test_each_term_is_quoted_and_any_may_match() -> None:
    assert memory_match_expression("Coffee shop") == '"coffee" OR "shop"'


def test_repeated_terms_are_sent_once() -> None:
    assert memory_match_expression("rent RENT rent") == '"rent"'


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ('"unbalanced', '"unbalanced"'),
        ("a NEAR b", '"a" OR "near" OR "b"'),
        ("NEAR(a b, 2)", '"near" OR "a" OR "b" OR "2"'),
        ("pay* -rent", '"pay" OR "rent"'),
        ("content:salary", '"content" OR "salary"'),
        ("x AND NOT y", '"x" OR "and" OR "not" OR "y"'),
        ("^start +plus", '"start" OR "plus"'),
        ("snake_case", '"snake" OR "case"'),
    ],
)
def test_fts5_syntax_in_the_query_is_only_text(query: str, expected: str) -> None:
    assert memory_match_expression(query) == expected


def test_non_ascii_words_are_terms() -> None:
    assert memory_match_expression("café niño") == '"café" OR "niño"'


@pytest.mark.parametrize("query", ["", "   ", '"" * : ( ) - ^', "___"])
def test_a_query_with_no_terms_has_no_expression(query: str) -> None:
    assert memory_match_expression(query) is None


def test_the_number_of_terms_is_bounded() -> None:
    query = " ".join(f"w{i}" for i in range(memory.MEMORY_SEARCH_MAX_TERMS + 5))
    expression = memory_match_expression(query)
    assert expression is not None
    assert expression.count(" OR ") == memory.MEMORY_SEARCH_MAX_TERMS - 1
