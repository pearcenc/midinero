#!/usr/bin/env python3
"""Backend release-cooldown gate (AC.5).

Reads ``backend/uv.lock``, extracts every pinned distribution+version, and
fails (non-zero) if any locked version was released within a configurable
cooldown window (default **7 days**).

This is a *live-network* gate: it queries the package index (default PyPI) for
each version's upload timestamp. Every decision is factored into pure,
injectable functions (``check``, ``parse_allowlist``, ``is_within_window``,
``parse_release_date``) so the date-window math, allowlist parsing, and the
index-client interaction are unit-tested **without** network using a fake
client.

Bypass: a locked ``name==version`` listed in ``backend/.cooldown-allowlist``
(``pkg==version # reason``) is skipped — the documented CVE-patch /
pre-approved fast-track path. See ``docs/supply-chain.md``.

Exit codes: 0 = pass, 1 = cooldown/allowlist violations, 2 = configuration or
lockfile error.
"""

from __future__ import annotations

import argparse
import datetime as dt
import http
import json
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - unreachable on 3.14
    tomllib = None  # type: ignore[assignment]

DEFAULT_WINDOW_DAYS = 7
DEFAULT_LOCKFILE = "uv.lock"
DEFAULT_ALLOWLIST = ".cooldown-allowlist"
DEFAULT_INDEX_BASE = "https://pypi.org/pypi"
DEFAULT_ROOT = Path(__file__).resolve().parents[1] / "backend"
DEFAULT_ATTEMPTS = 3
DEFAULT_BACKOFF_SECONDS = 1.0


class LookupUnavailable(Exception):
    """The index could not be reached for a package, after every retry.

    Distinct from a lookup that *succeeded* and found no such version: this
    one says nothing about the package, only that the network or the index
    was unavailable. Both are fatal -- the gate never passes on an unknown --
    but they are different findings and are reported separately.
    """


def fetch_with_retry(
    fetch: Callable[[], dt.datetime | None],
    attempts: int = DEFAULT_ATTEMPTS,
    backoff: float = DEFAULT_BACKOFF_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> dt.datetime | None:
    """Call *fetch*, retrying ``LookupUnavailable`` with exponential backoff.

    Re-raises the last ``LookupUnavailable`` once *attempts* are exhausted, so
    a persistent outage still fails the gate. ``sleep`` is injected so the
    retry schedule is unit-testable without waiting.
    """
    last: LookupUnavailable | None = None
    for attempt in range(attempts):
        try:
            return fetch()
        except LookupUnavailable as exc:
            last = exc
            if attempt + 1 < attempts:
                sleep(backoff * (2**attempt))
    assert last is not None  # only reachable after a LookupUnavailable
    raise last


def parse_release_date(iso: str) -> dt.datetime:
    """Parse an ISO-8601 upload timestamp into an aware UTC datetime.

    Accepts a trailing ``Z`` (used by PyPI) and treats naive timestamps as UTC.
    """
    normalized = iso.replace("Z", "+00:00")
    value = dt.datetime.fromisoformat(normalized)
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.UTC)
    return value.astimezone(dt.UTC)


def is_within_window(
    release: dt.datetime, now: dt.datetime, window: dt.timedelta
) -> bool:
    """True when *release* is no older than ``window`` before *now*."""
    return release >= now - window


def parse_allowlist(text: str) -> set[tuple[str, str]]:
    """Parse cooldown-allowlist lines ``pkg==version # reason``.

    Blank lines and ``#`` comment lines are ignored; the ``# reason`` suffix is
    stripped. Returns a set of ``(name, version)`` tuples.
    """
    allowed: set[tuple[str, str]] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        spec = line.split("#", 1)[0].strip()
        if not spec or "==" not in spec:
            continue
        name, _, version = spec.partition("==")
        allowed.add((name.strip(), version.strip()))
    return allowed


def extract_packages(lockfile: dict[str, object]) -> list[tuple[str, str]]:
    """Return ``[(name, version), ...]`` for every pinned registry distribution.

    ``uv.lock`` lists one ``package`` entry per distribution. Only packages
    fetched from a package index (``source.registry``) are cooldown-gated; the
    project itself and workspace/editable entries (e.g. ``source.virtual``) are
    not published to the index and are skipped.
    """
    packages: list[tuple[str, str]] = []
    raw = lockfile.get("package")
    if not isinstance(raw, list):
        return packages
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        source = entry.get("source")
        if not isinstance(source, dict) or "registry" not in source:
            continue
        name = entry.get("name")
        version = entry.get("version")
        if isinstance(name, str) and isinstance(version, str):
            packages.append((name, version))
    return packages


class IndexClient(Protocol):
    """Resolves a package version to its release datetime.

    Returns ``None`` when the index answered but knows no such version, and
    raises ``LookupUnavailable`` when the index could not be reached at all.
    """

    def release_date(self, name: str, version: str) -> dt.datetime | None: ...


@dataclass
class CheckResult:
    """The gate's two kinds of failure, kept apart.

    ``violations`` are packages the policy actually rejects. ``lookup_failures``
    are packages the gate could not decide about -- the index said no such
    version, or was unreachable after every retry. Both are fatal, because the
    gate must never pass on an unknown, but conflating them is what makes a
    network blip read as a policy breach.
    """

    violations: list[str] = field(default_factory=list)
    lookup_failures: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        """True when the gate failed for any reason."""
        return bool(self.violations or self.lookup_failures)


def check(
    packages: Iterable[tuple[str, str]],
    client: IndexClient,
    allowlist: set[tuple[str, str]],
    now: dt.datetime,
    window: dt.timedelta,
) -> CheckResult:
    """Classify every locked package into pass, violation, or lookup failure.

    A package violates the policy when it is not allowlisted and was released
    within *window* of *now*. A package whose release date cannot be resolved
    -- ``None`` from the client, or ``LookupUnavailable`` after its retries --
    is a lookup failure: still fatal, never a silent pass, but reported apart
    from a genuine breach.
    """
    result = CheckResult()
    for name, version in packages:
        if (name, version) in allowlist:
            continue
        try:
            release = client.release_date(name, version)
        except LookupUnavailable as exc:
            result.lookup_failures.append(f"{name}=={version}: {exc}")
            continue
        if release is None:
            result.lookup_failures.append(
                f"{name}=={version}: index reports no such version"
            )
            continue
        if is_within_window(release, now, window):
            result.violations.append(
                f"{name}=={version}: released {release.isoformat()} "
                f"(within {window.days}-day cooldown window)"
            )
    return result


class _PyPiClient:
    """Index client for the PyPI JSON API."""

    def __init__(
        self,
        base: str = DEFAULT_INDEX_BASE,
        attempts: int = DEFAULT_ATTEMPTS,
        backoff: float = DEFAULT_BACKOFF_SECONDS,
    ) -> None:
        self.base = base
        self.attempts = attempts
        self.backoff = backoff

    def release_date(self, name: str, version: str) -> dt.datetime | None:
        """Return the release datetime, retrying a transient index failure.

        ``None`` means the index answered and has no such version (a 404, or a
        version carrying no upload timestamps). ``LookupUnavailable`` means the
        index could not be reached -- a timeout, a reset, a 5xx, or rate
        limiting from the ~65 sequential requests one run makes. Only the
        second is retried; both are fatal at the call site, but ``check``
        reports them separately.
        """
        return fetch_with_retry(
            lambda: self._fetch_once(name, version),
            attempts=self.attempts,
            backoff=self.backoff,
        )

    def _fetch_once(self, name: str, version: str) -> dt.datetime | None:
        url = f"{self.base}/{name}/{version}/json"
        try:
            with urllib.request.urlopen(url, timeout=15) as resp:
                data = json.load(resp)
        except urllib.error.HTTPError as exc:
            if exc.code == http.HTTPStatus.NOT_FOUND:
                return None
            raise LookupUnavailable(f"index returned HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise LookupUnavailable(f"index unreachable: {exc.reason}") from exc
        except (ValueError, TimeoutError) as exc:
            raise LookupUnavailable(f"index response unusable: {exc}") from exc
        upload_times: list[str] = []
        for url_entry in data.get("urls") or []:
            upload_time = url_entry.get("upload_time")
            if upload_time:
                upload_times.append(upload_time)
        if not upload_times:
            return None
        return parse_release_date(upload_times[0])


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Fail if any backend/uv.lock package was released within the "
            "cooldown window (unless allowlisted)."
        )
    )
    parser.add_argument(
        "--window-days",
        type=int,
        default=DEFAULT_WINDOW_DAYS,
        help=f"cooldown window in days (default {DEFAULT_WINDOW_DAYS})",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=DEFAULT_ROOT,
        help="backend directory containing uv.lock and the allowlist",
    )
    parser.add_argument(
        "--index",
        default=DEFAULT_INDEX_BASE,
        help="package index base URL (default PyPI JSON API)",
    )
    parser.add_argument(
        "--attempts",
        type=int,
        default=DEFAULT_ATTEMPTS,
        help=(
            "tries per package before an unreachable index is fatal "
            f"(default {DEFAULT_ATTEMPTS})"
        ),
    )
    args = parser.parse_args(argv)

    if tomllib is None:  # pragma: no cover
        print("error: tomllib unavailable", file=sys.stderr)
        return 2

    lockfile = args.root / DEFAULT_LOCKFILE
    if not lockfile.exists():
        print(f"error: {lockfile} not found", file=sys.stderr)
        return 2

    try:
        with open(lockfile, "rb") as fh:
            data = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:  # type: ignore[attr-defined]
        print(f"error: could not parse {lockfile}: {exc}", file=sys.stderr)
        return 2

    packages = extract_packages(data)

    allow_path = args.root / DEFAULT_ALLOWLIST
    allow_text = allow_path.read_text() if allow_path.exists() else ""
    allowlist = parse_allowlist(allow_text)

    window = dt.timedelta(days=args.window_days)
    now = dt.datetime.now(dt.UTC)
    client: IndexClient = _PyPiClient(base=args.index, attempts=args.attempts)
    result = check(packages, client, allowlist, now, window)

    for violation in result.violations:
        print(f"cooldown violation: {violation}", file=sys.stderr)
    for failure in result.lookup_failures:
        print(f"cooldown lookup failed: {failure}", file=sys.stderr)
    if result:
        if result.violations:
            print(
                f"cooldown FAILED: {len(result.violations)} package(s) violate "
                f"the {window.days}-day window (allowlist: {len(allowlist)})",
                file=sys.stderr,
            )
        if result.lookup_failures:
            print(
                f"cooldown INCONCLUSIVE: {len(result.lookup_failures)} "
                f"package(s) could not be resolved after {args.attempts} "
                "attempt(s). This is not a policy breach -- the index was "
                "unreachable or has no such version.",
                file=sys.stderr,
            )
        return 1

    print(
        f"cooldown OK: {len(packages)} package(s) checked, {len(allowlist)} allowlisted"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
