"""Unit tests for scripts/check_cooldown.py (AC.5) — no live network.

The cooldown gate's decision logic (date-window math, allowlist parsing,
lockfile extraction, and the index-client interaction) is factored into pure
functions exercised here with an injected fake index client and a fixed `now`.
"""

from __future__ import annotations

import datetime as dt

import check_cooldown as cc
import pytest

NOW = dt.datetime(2026, 1, 15, 12, 0, 0, tzinfo=dt.UTC)
WINDOW = dt.timedelta(days=7)

# 6 days ago -> inside the window -> violation.
_OLD = NOW - dt.timedelta(days=30)  # outside window -> OK
_FRESH = NOW - dt.timedelta(days=2)  # inside window -> violation


# ---- parse_release_date -----------------------------------------------------


@pytest.mark.parametrize(
    ("iso", "expected"),
    [
        ("2026-01-10T00:00:00Z", dt.datetime(2026, 1, 10, tzinfo=dt.UTC)),
        # naive input is treated as UTC
        ("2026-01-10T00:00:00", dt.datetime(2026, 1, 10, tzinfo=dt.UTC)),
        # explicit offset is normalised to UTC
        (
            "2026-01-10T05:00:00+05:00",
            dt.datetime(2026, 1, 10, 0, 0, tzinfo=dt.UTC),
        ),
    ],
)
def test_parse_release_date(iso: str, expected: dt.datetime) -> None:
    assert cc.parse_release_date(iso) == expected


# ---- is_within_window -------------------------------------------------------


@pytest.mark.parametrize(
    ("release_days_ago", "expected"),
    [
        (0, True),  # released "now"
        (3, True),  # within the 7-day window
        (6.9, True),  # just inside
        (7, True),  # exactly at the boundary (inclusive)
        (8, False),  # outside
        (30, False),
    ],
)
def test_is_within_window(release_days_ago: float, expected: bool) -> None:
    release = NOW - dt.timedelta(days=release_days_ago)
    assert cc.is_within_window(release, NOW, WINDOW) is expected


# ---- parse_allowlist --------------------------------------------------------


def test_parse_allowlist_handles_comments_and_blanks() -> None:
    text = "# generated allowlist\n\nfoo==1.0.0 # CVE-2026-0001 patch\nbar==2.3.4\n"
    assert cc.parse_allowlist(text) == {("foo", "1.0.0"), ("bar", "2.3.4")}


def test_parse_allowlist_ignores_malformed_lines() -> None:
    text = "not-a-spec\n# just a comment\n\nfoo==1.0.0\n"
    assert cc.parse_allowlist(text) == {("foo", "1.0.0")}


def test_parse_allowlist_empty() -> None:
    assert cc.parse_allowlist("") == set()
    assert cc.parse_allowlist("# only comments\n\n") == set()


# ---- extract_packages -------------------------------------------------------


def _registry(name: str, version: str) -> dict[str, object]:
    return {
        "name": name,
        "version": version,
        "source": {"registry": "https://pypi.org/simple"},
    }


def test_extract_packages_only_registry_distributions() -> None:
    data = {
        "package": [
            _registry("foo", "1.0.0"),
            _registry("bar", "2.0.0"),
            # the project / workspace / editable entries are NOT registry deps:
            {"name": "backend", "version": "0.1.0", "source": {"virtual": "."}},
            {"name": "local", "version": "0.0.0", "source": {"editable": "."}},
            {"name": "no-version", "source": {"registry": "x"}},  # missing ver
        ]
    }
    assert cc.extract_packages(data) == [("foo", "1.0.0"), ("bar", "2.0.0")]


def test_extract_packages_missing_or_empty() -> None:
    assert cc.extract_packages({}) == []
    assert cc.extract_packages({"package": "not-a-list"}) == []


# ---- check (with a fake index client) ---------------------------------------


class FakeClient:
    """Injected index client; maps (name, version) -> release datetime or None.

    A value of ``LookupUnavailable`` (the class, or an instance) is raised
    instead of returned, standing in for an unreachable index.
    """

    def __init__(self, releases: dict[tuple[str, str], object]) -> None:
        self.releases = releases

    def release_date(self, name: str, version: str) -> dt.datetime | None:
        value = self.releases.get((name, version))
        if isinstance(value, cc.LookupUnavailable):
            raise value
        assert value is None or isinstance(value, dt.datetime)
        return value


def test_check_within_window_violates() -> None:
    client = FakeClient({("foo", "1.0.0"): _FRESH})
    result = cc.check([("foo", "1.0.0")], client, set(), NOW, WINDOW)
    assert len(result.violations) == 1
    assert "foo==1.0.0" in result.violations[0]
    assert result.lookup_failures == []
    assert result


def test_check_old_release_passes() -> None:
    client = FakeClient({("foo", "1.0.0"): _OLD})
    result = cc.check([("foo", "1.0.0")], client, set(), NOW, WINDOW)
    assert result.violations == []
    assert result.lookup_failures == []
    assert not result


def test_check_allowlist_bypasses_fresh_release() -> None:
    allowlist = {("foo", "1.0.0")}
    client = FakeClient({("foo", "1.0.0"): _FRESH})  # would violate
    assert not cc.check([("foo", "1.0.0")], client, allowlist, NOW, WINDOW)


def test_check_allowlist_only_bypasses_exact_version() -> None:
    # A fresh version that is *not* allowlisted still violates.
    allowlist = {("foo", "9.9.9")}
    client = FakeClient({("foo", "1.0.0"): _FRESH})
    result = cc.check([("foo", "1.0.0")], client, allowlist, NOW, WINDOW)
    assert len(result.violations) == 1


def test_check_absent_version_is_a_lookup_failure_not_a_violation() -> None:
    # The index answered and knows no such version. Fatal, but not a breach.
    client = FakeClient({("foo", "1.0.0"): None})
    result = cc.check([("foo", "1.0.0")], client, set(), NOW, WINDOW)
    assert result.violations == []
    assert len(result.lookup_failures) == 1
    assert "no such version" in result.lookup_failures[0]
    assert result  # still fails the gate


def test_check_unreachable_index_is_a_lookup_failure_not_a_violation() -> None:
    # The #0225 case: a transient blip must never read as a policy breach.
    client = FakeClient({("foo", "1.0.0"): cc.LookupUnavailable("index unreachable")})
    result = cc.check([("foo", "1.0.0")], client, set(), NOW, WINDOW)
    assert result.violations == []
    assert len(result.lookup_failures) == 1
    assert "index unreachable" in result.lookup_failures[0]
    assert result


def test_check_mixed_releases_separates_the_two_failure_kinds() -> None:
    client = FakeClient(
        {
            ("a", "1.0.0"): _FRESH,
            ("b", "2.0.0"): _OLD,
            ("c", "3.0.0"): None,
            ("d", "4.0.0"): cc.LookupUnavailable("boom"),
        }
    )
    result = cc.check(
        [("a", "1.0.0"), ("b", "2.0.0"), ("c", "3.0.0"), ("d", "4.0.0")],
        client,
        set(),
        NOW,
        WINDOW,
    )
    assert {v.split("==")[0] for v in result.violations} == {"a"}
    assert {f.split("==")[0] for f in result.lookup_failures} == {"c", "d"}


# ---- retry (no network, injected sleep) -------------------------------------


def test_fetch_with_retry_returns_after_a_transient_failure() -> None:
    calls: list[int] = []
    slept: list[float] = []

    def fetch() -> dt.datetime | None:
        calls.append(1)
        if len(calls) < 3:
            raise cc.LookupUnavailable("transient")
        return _OLD

    assert (
        cc.fetch_with_retry(fetch, attempts=3, backoff=1.0, sleep=slept.append) == _OLD
    )
    assert len(calls) == 3
    assert slept == [1.0, 2.0]  # exponential backoff between the tries


def test_fetch_with_retry_reraises_once_attempts_are_exhausted() -> None:
    def fetch() -> dt.datetime | None:
        raise cc.LookupUnavailable("still down")

    with pytest.raises(cc.LookupUnavailable, match="still down"):
        cc.fetch_with_retry(fetch, attempts=2, backoff=0.0, sleep=lambda _: None)


def test_fetch_with_retry_does_not_sleep_when_the_first_try_works() -> None:
    slept: list[float] = []
    assert cc.fetch_with_retry(lambda: _OLD, sleep=slept.append) == _OLD
    assert slept == []


def test_fetch_with_retry_passes_through_a_genuine_absence() -> None:
    # None is an answer, not a failure: it must not be retried.
    calls: list[int] = []

    def fetch() -> dt.datetime | None:
        calls.append(1)
        return None

    assert cc.fetch_with_retry(fetch, sleep=lambda _: None) is None
    assert len(calls) == 1
