"""Pure import-matching derivation for proposed occurrence links (Phase 5).

For every imported bank ledger entry, the matcher proposes the single scheduled
occurrence it is most likely reconciling to. This pure derivation uses sign and
account gates, followed by amount eligibility and scoring.

* **sign** — an entry's sign fixes the expected series kind: negative only
  matches a ``bill`` series, positive only a ``deposit`` series (a deposit can
  never reconcile to a bill and vice-versa).
* **account** — an entry can only match an occurrence on the *same* account
  (candidate sets are already account-scoped by the service; the pure filter
  makes that invariant explicit and testable on its own).
* **amount** — the entry amount must be within tolerance of the scheduled amount
  to account for changes such as utility bills varying from month to month.
* **payee** — normalized token comparison tolerates punctuation, case, and
  differences between bank descriptions and manually entered names.
* **date** — entries nearer the due date score higher. Date and amount carry
  equal weight, so an exact match on both can outweigh weak payee similarity.

``match`` returns every eligible candidate ranked best-first plus the single
``best`` candidate, which is ``None`` when nothing clears the confident
threshold — so a row with no confident proposal shows the manual-match
affordance (Phase 6) instead of a wrong guess.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

# Amounts must be within the relative or absolute tolerance of the schedule.
AMOUNT_TOLERANCE = Decimal("0.50")
AMOUNT_ABS_CAP = Decimal("25.00")

# Amount and date carry equal weight. Payee similarity helps rank close matches.
PAYEE_WEIGHT = 0.20
AMOUNT_WEIGHT = 0.40
DATE_WEIGHT = 0.40

# The top candidate must clear this score before the app proposes a match.
CONFIDENT_THRESHOLD = 0.55

# Date closeness decays linearly from full score at DATE_FULL_SCORE_DAYS of
# difference to zero at DATE_ZERO_SCORE_DAYS.
DATE_FULL_SCORE_DAYS = 0
DATE_ZERO_SCORE_DAYS = 60

# Payee similarity blends Dice token-set overlap (weight 0.7) with an
# order-preserving longest-common-subsequence ratio (weight 0.3).
PAYEE_SET_WEIGHT = 0.7
PAYEE_SEQ_WEIGHT = 0.3

_TOKEN_SPLIT = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class MatchEntry:
    """A ledger entry to match; its sign fixes the expected series kind."""

    account_id: int
    payee: str
    amount: Decimal  # signed (bill negative, deposit positive)
    entry_date: date


@dataclass(frozen=True)
class MatchCandidate:
    """One scheduled occurrence eligible to reconcile a ledger entry."""

    occurrence_id: int
    account_id: int
    kind: str  # "bill" | "deposit"
    payee: str
    scheduled_amount: Decimal  # positive magnitude
    due_date: date


@dataclass(frozen=True)
class ScoredMatch:
    """A candidate scored for one entry, played best-first."""

    candidate: MatchCandidate
    score: float
    payee_score: float
    amount_score: float
    date_score: float


@dataclass(frozen=True)
class ManualCandidate:
    """An unreconciled manual ledger entry, as a candidate for an imported item.

    ``amount`` is the **signed** ledger amount. ``match_manual`` maps it to the
    occurrence-candidate shape (positive magnitude, ``kind`` from sign) and
    reuses the exact Phase-5 gates and confidence bar, so an import proposes to
    reconcile the one manual entry the bank row is the record of (issue #0035).
    """

    entry_id: int
    account_id: int
    payee: str
    amount: Decimal
    entry_date: date


def _tokens(name: str) -> list[str]:
    """Lowercase, strip punctuation, drop a leading "the", split into tokens."""
    lowered = name.lower()
    normalized = _TOKEN_SPLIT.sub(" ", lowered).strip()
    tokens = normalized.split() if normalized else []
    if tokens and tokens[0] == "the":
        tokens = tokens[1:]
    return tokens


def _lcs(a: list[str], b: list[str]) -> int:
    """Longest common subsequence length between two token lists."""
    m, n = len(a), len(b)
    table: list[list[int]] = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            if a[i - 1] == b[j - 1]:
                table[i][j] = table[i - 1][j - 1] + 1
            else:
                table[i][j] = max(table[i - 1][j], table[i][j - 1])
    return table[m][n]


def payee_similarity(name_a: str, name_b: str) -> float:
    """0..1 similarity between two payee names, case/punctuation/"the"-tolerant.

    Blends Dice token-set overlap (forgiving of word order and extra words,
    which handles drifted MS-Money payees) with an LCS ratio (which rewards the
    same words in the same order). An empty-vs-empty pair is a perfect match;
    a pair where one side has no tokens at all scores 0.
    """
    a = _tokens(name_a)
    b = _tokens(name_b)
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    common = len(set(a).intersection(b))
    dice = (2.0 * common) / (len(a) + len(b))
    seq = _lcs(a, b) / max(len(a), len(b))
    return PAYEE_SET_WEIGHT * dice + PAYEE_SEQ_WEIGHT * seq


def amount_eligible(scheduled: Decimal, actual: Decimal) -> bool:
    """Whether an absolute actual amount falls within tolerance of scheduled."""
    if scheduled <= 0 or actual < 0:
        return False
    difference = abs(scheduled - actual)
    return difference <= AMOUNT_ABS_CAP or (
        difference <= AMOUNT_TOLERANCE * max(scheduled, actual)
    )


def amount_score(scheduled: Decimal, actual: Decimal) -> float:
    """0..1 closeness of an actual to its scheduled (0 when outside tolerance)."""
    if not amount_eligible(scheduled, actual):
        return 0.0
    return float(min(scheduled, actual) / max(scheduled, actual))


def date_score(entry_date: date, due_date: date) -> float:
    """0..1 closeness of an entry date to an occurrence's due date (linear).

    Full score at zero days' difference (``DATE_FULL_SCORE_DAYS``), decaying to
    zero at ``DATE_ZERO_SCORE_DAYS``; anything beyond that is a floor of 0.
    """
    span = DATE_ZERO_SCORE_DAYS - DATE_FULL_SCORE_DAYS
    delta = abs((entry_date - due_date).days)
    return max(0.0, min(1.0, 1.0 - delta / span))


def _expected_kind(amount: Decimal) -> str:
    """A signed amount's expected series kind (bill consumes, deposit adds)."""
    return "deposit" if amount > 0 else "bill"


def match(
    entry: MatchEntry,
    candidates: list[MatchCandidate],
    asof: date,
) -> tuple[list[ScoredMatch], ScoredMatch | None]:
    """Score candidates against one entry, returning ranked + confident best.

    Candidates are filtered by account, sign, and amount (the required gates),
    then ranked by the weighted payee/amount/date score. The returned ``best``
    is the top candidate when it clears ``CONFIDENT_THRESHOLD``, else ``None``.

    ``asof`` is the evaluation date; date closeness itself is entry-vs-due, and
    ``asof`` is kept on the signature for callers that evaluate a snapshot of
    the present (reserved for future rescheduling context).
    """
    kind = _expected_kind(entry.amount)
    actual = abs(entry.amount)
    scored: list[ScoredMatch] = []
    for candidate in candidates:
        if candidate.account_id != entry.account_id:
            continue
        if candidate.kind != kind:
            continue
        if not amount_eligible(candidate.scheduled_amount, actual):
            continue
        payee = payee_similarity(entry.payee, candidate.payee)
        amount = amount_score(candidate.scheduled_amount, actual)
        date = date_score(entry.entry_date, candidate.due_date)
        total = PAYEE_WEIGHT * payee + AMOUNT_WEIGHT * amount + DATE_WEIGHT * date
        scored.append(ScoredMatch(candidate, total, payee, amount, date))
    scored.sort(key=lambda m: m.score, reverse=True)
    best: ScoredMatch | None = (
        scored[0] if scored and scored[0].score >= CONFIDENT_THRESHOLD else None
    )
    return scored, best


def match_manual(
    entry: MatchEntry,
    candidates: list[ManualCandidate],
    asof: date,
) -> tuple[list[ScoredMatch], ScoredMatch | None]:
    """Score an imported entry against a list of unreconciled manual entries.

    Maps each :class:`ManualCandidate` to the occurrence-candidate shape (giving
    it ``occurrence_id == candidate.entry_id``) and delegates to :func:`match`,
    so the same sign / account / amount gates, payee/amount/date scoring, and
    ``CONFIDENT_THRESHOLD`` decide the single confident best manual entry — or
    ``None`` when nothing clears the bar (issue #0035).
    """
    mapped = [
        MatchCandidate(
            occurrence_id=c.entry_id,
            account_id=c.account_id,
            kind="deposit" if c.amount > 0 else "bill",
            payee=c.payee,
            scheduled_amount=abs(c.amount),
            due_date=c.entry_date,
        )
        for c in candidates
    ]
    return match(entry, mapped, asof)


# Which proposal path an entry's link takes (issue #0041).
Winner = Literal["bill", "manual"]

# On equal scores the occurrence path wins, as it did per entry (#0041).
_PATH_RANK: dict[Winner, int] = {"bill": 0, "manual": 1}


@dataclass(frozen=True)
class Assignment:
    """The one link an entry is proposed: which path, and the scored target."""

    winner: Winner
    match: ScoredMatch


@dataclass(frozen=True)
class Assignments:
    """What :func:`assign` decided for a set of entries."""

    links: dict[int, Assignment]
    # (entry id, occurrence id) pairs an entry wanted more than what it got,
    # taken by a higher-scoring entry.
    lost: frozenset[tuple[int, int]]


def assign(
    entries: Sequence[tuple[int, MatchEntry]],
    bills: list[MatchCandidate],
    manuals: list[ManualCandidate],
    asof: date,
    rejected: frozenset[tuple[int, int]] = frozenset(),
) -> Assignments:
    """Give each entry at most one target, and each target to at most one entry.

    Every confident (entry, occurrence) and (entry, manual entry) pair is ranked
    by score and taken greedily, so the highest-scoring entry gets a contested
    target whatever order the entries arrive in, and a losing entry falls back
    to its next-best confident target (#0440). An exact manual still outranks an
    in-tolerance bill (#0041). Ties go to the bill path, then the lower entry
    id. ``rejected`` holds (entry id, occurrence id) pairs never to propose.
    """
    pairs: list[tuple[int, int, Winner, ScoredMatch]] = []
    for entry_id, entry in entries:
        for scored in match(entry, bills, asof)[0]:
            if (entry_id, scored.candidate.occurrence_id) not in rejected:
                pairs.append((entry_id, len(pairs), "bill", scored))
        for scored in match_manual(entry, manuals, asof)[0]:
            pairs.append((entry_id, len(pairs), "manual", scored))
    pairs.sort(key=lambda p: (-p[3].score, _PATH_RANK[p[2]], p[0], p[1]))
    links: dict[int, Assignment] = {}
    lost: set[tuple[int, int]] = set()
    taken: set[tuple[Winner, int]] = set()
    for entry_id, _order, winner, scored in pairs:
        if scored.score < CONFIDENT_THRESHOLD:
            break
        if entry_id in links:
            continue
        target = (winner, scored.candidate.occurrence_id)
        if target in taken:
            if winner == "bill":
                lost.add((entry_id, scored.candidate.occurrence_id))
            continue
        links[entry_id] = Assignment(winner, scored)
        taken.add(target)
    return Assignments(links, frozenset(lost))
