"""Reviewed report persistence; callers own the transaction (#0369)."""

import asyncio
import json
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app import report_frame, report_protocol, report_review
from app import repositories as repo
from app.models import ChatReportRevision

MAX_REVISIONS = 50


class ReportConflict(ValueError):
    """The expected revision or active session/turn ownership no longer matches."""


class ReportRefused(ValueError):
    """A report failed the pure document review."""

    def __init__(self, findings: list[report_review.Finding]) -> None:
        super().__init__("Report failed safety review")
        self.findings = findings


async def save_revision(
    session: AsyncSession,
    *,
    session_id: int,
    expected_revision: int,
    content: str,
    manifest: report_review.Manifest,
    title: str | None = None,
    turn_id: int | None = None,
    mcp: bool = False,
) -> ChatReportRevision:
    """Review before writing, then atomically replace the expected revision."""
    if expected_revision < 0:
        raise ValueError("expected_revision must be nonnegative")
    if title is not None and len(title) > 200:
        raise ValueError("report title exceeds 200 characters")
    findings = report_review.review(content, manifest)
    if report_review.blocked(findings):
        raise ReportRefused(findings)
    stored = await repo.append_report_revision(
        session,
        session_id=session_id,
        expected_revision=expected_revision,
        content=content,
        title=title,
        findings=[finding.as_dict() for finding in findings],
        turn_id=turn_id,
        keep=MAX_REVISIONS,
        mcp=mcp,
    )
    if stored is None:
        raise ReportConflict("Report revision or session ownership changed")
    return stored


def load_manifest(static_dir: str) -> report_review.Manifest:
    """Load only the selected build's allowlist; a missing manifest allows no files."""
    path = (
        Path(static_dir) / "report-runtime/manifest.json"
        if static_dir
        else Path(__file__).resolve().parents[2]
        / "frontend/src/report-runtime/manifest.json"
    )
    try:
        return report_review.Manifest.from_json(json.loads(path.read_text()))
    except OSError, ValueError:
        return report_review.Manifest()


# Test-mode requests can exercise the browser boundary independently of review.
_UNREVIEWED: set[tuple[int, int]] = set()


def mark_unreviewed(session_id: int, revision: int) -> None:
    _UNREVIEWED.add((session_id, revision))


def is_unreviewed(session_id: int, revision: int) -> bool:
    return (session_id, revision) in _UNREVIEWED


def clear_unreviewed() -> None:
    _UNREVIEWED.clear()


class ReportNotFound(ValueError):
    """No revision exists within the active owning session."""


class ReportFrameInvalid(ValueError):
    """A stored test document has no explicit head for runtime injection."""


async def render_revision(
    session: AsyncSession,
    *,
    session_id: int,
    revision: int,
    manifest: report_review.Manifest,
    channel: str,
    mask: bool,
    allow_unreviewed: bool,
) -> str:
    """Re-review the stored revision before constructing its isolated document."""
    stored = await repo.get_session_report_revision(session, session_id, revision)
    if stored is None:
        raise ReportNotFound("Report revision not found")
    findings = report_review.review(stored.content, manifest)
    bypass = allow_unreviewed and is_unreviewed(session_id, revision)
    if report_review.blocked(findings) and not bypass:
        return (
            "<!doctype html><html><head><title>Report blocked</title></head><body>"
            "<p>This revision fails the current safety review.</p></body></html>"
        )
    framed = report_frame.frame_document(stored.content, channel=channel, mask=mask)
    if framed is None:
        raise ReportFrameInvalid("Report has no explicit head")
    return framed


async def current_revision(
    session: AsyncSession, session_id: int, *, mcp: bool = False
) -> ChatReportRevision | None:
    report = await repo.get_session_report(session, session_id, mcp=mcp)
    if report is None:
        return None
    return await repo.get_session_report_revision(
        session, session_id, report.current_revision, mcp=mcp
    )


class RenderBroker:
    """Revision-scoped waiters; observations remain durable in SQLite."""

    def __init__(self) -> None:
        self._waiters: dict[tuple[int, int], list[asyncio.Future[None]]] = {}

    def expect(self, session_id: int, revision: int) -> asyncio.Future[None]:
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._waiters.setdefault((session_id, revision), []).append(future)
        return future

    def resolve(self, session_id: int, revision: int) -> None:
        for future in self._waiters.pop((session_id, revision), []):
            if not future.done():
                future.set_result(None)

    async def wait(
        self,
        session_id: int,
        revision: int,
        future: asyncio.Future[None],
        timeout: float,
    ) -> None:
        try:
            await asyncio.wait_for(asyncio.shield(future), timeout)
        except TimeoutError:
            pass
        finally:
            self.discard(session_id, revision, future)

    def discard(
        self, session_id: int, revision: int, future: asyncio.Future[None]
    ) -> None:
        futures = self._waiters.get((session_id, revision), [])
        if future in futures:
            futures.remove(future)
        if not futures:
            self._waiters.pop((session_id, revision), None)
        future.cancel()


render_broker = RenderBroker()


async def accept_render(
    session: AsyncSession,
    *,
    session_id: int,
    revision: int,
    diagnostics: list[dict[str, object]],
    navigated: bool,
) -> str:
    status = report_protocol.render_status(diagnostics, navigated=navigated)
    if not await repo.record_report_render(
        session,
        session_id=session_id,
        revision=revision,
        status=status,
        diagnostics=diagnostics,
    ):
        raise ReportNotFound("Report revision not found")
    await session.commit()
    render_broker.resolve(session_id, revision)
    return status


async def get_revision(
    session: AsyncSession, session_id: int, revision: int | None = None
) -> ChatReportRevision:
    stored = (
        await current_revision(session, session_id)
        if revision is None
        else await repo.get_session_report_revision(session, session_id, revision)
    )
    if stored is None:
        raise ReportNotFound("Report revision not found")
    return stored
