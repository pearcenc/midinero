"""Pure payee-consensus derivation for labelling newly imported ledger rows."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from app.matching import payee_similarity

MIN_SIMILAR_ENTRIES = 2
PAYEE_SIMILARITY_THRESHOLD = 0.75
_NUMBER_TOKEN = re.compile(r"\b\d+\b")


@dataclass(frozen=True)
class LabelledPayee:
    """One historical labelled ledger entry used as auto-label evidence."""

    entry_id: int
    payee: str
    label_id: int


def infer_label_id(
    payee: str,
    evidence: list[LabelledPayee],
    *,
    minimum_support: int = MIN_SIMILAR_ENTRIES,
    similarity_threshold: float = PAYEE_SIMILARITY_THRESHOLD,
) -> int | None:
    """Infer the single best-supported classification from historical entries.

    A historical entry counts at most once per label. A top-support tie leaves
    the entry unclassified (#0376). Empty/noise-only payees never infer.
    """
    normalized_payee = _NUMBER_TOKEN.sub(" ", payee).strip()
    if not normalized_payee or not any(char.isalnum() for char in normalized_payee):
        return None

    supporters: Counter[int] = Counter()
    seen: set[tuple[int, int]] = set()
    for fact in evidence:
        pair = (fact.entry_id, fact.label_id)
        if pair in seen:
            continue
        historical_payee = _NUMBER_TOKEN.sub(" ", fact.payee).strip()
        if payee_similarity(normalized_payee, historical_payee) < similarity_threshold:
            continue
        seen.add(pair)
        supporters[fact.label_id] += 1
    ranked = supporters.most_common(2)
    if not ranked or ranked[0][1] < minimum_support:
        return None
    if len(ranked) == 2 and ranked[0][1] == ranked[1][1]:
        return None
    return ranked[0][0]


def payee_key(payee: str) -> str:
    """Normalize a reporting payee by collapsing whitespace and folding case."""
    return " ".join(payee.split()).casefold()
