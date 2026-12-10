"""Session-scoped report frames, reviewed again before rendering (#0369)."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app import report_frame, reports
from app import repositories as repo
from app.authz import read_safe
from app.config import settings
from app.db import get_session

router = APIRouter(prefix="/api/chat/sessions", tags=["reports"])


@router.get("/{session_id}/report/revisions/{revision}/frame")
@read_safe
async def get_report_frame(
    session_id: int,
    revision: int,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    channel: Annotated[str, Query(max_length=100, pattern=r"^[A-Za-z0-9_-]*$")] = "",
    mask: bool = False,
) -> HTMLResponse:
    try:
        document = await reports.render_revision(
            session,
            session_id=session_id,
            revision=revision,
            manifest=reports.load_manifest(settings.static_dir),
            channel=channel,
            mask=mask,
            allow_unreviewed=settings.test_mode,
        )
    except reports.ReportNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except reports.ReportFrameInvalid as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    origin = report_frame.app_origin(request.headers, request.url.scheme)
    return HTMLResponse(
        document,
        headers={
            "Content-Security-Policy": report_frame.frame_csp(origin),
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "X-DNS-Prefetch-Control": "off",
        },
    )


class RenderDiagnostic(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: Literal["error", "warn"]
    kind: str = Field(min_length=1, max_length=40)
    message: str = Field(max_length=1000)
    line: int | None = Field(default=None, ge=1)
    column: int | None = Field(default=None, ge=1)


class RenderFeedback(BaseModel):
    model_config = ConfigDict(extra="forbid")
    diagnostics: list[RenderDiagnostic] = Field(default_factory=list, max_length=100)
    navigated: bool = False


@router.post("/{session_id}/report/revisions/{revision}/render")
@read_safe
async def post_render_feedback(
    session_id: int,
    revision: int,
    body: RenderFeedback,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, str]:
    try:
        status = await reports.accept_render(
            session,
            session_id=session_id,
            revision=revision,
            diagnostics=[d.model_dump(exclude_none=True) for d in body.diagnostics],
            navigated=body.navigated,
        )
    except reports.ReportNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"status": status}


class ReportRevisionSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    revision: int
    title: str | None
    render_status: str


class ReportRevisionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    report_id: int
    revision: int
    bytes: int
    title: str | None
    review_findings: list[dict[str, object]]
    render_status: str
    render_diagnostics: list[dict[str, object]] | None
    revisions: list[ReportRevisionSummary] = Field(default_factory=list)


@router.get("/{session_id}/report", response_model=ReportRevisionOut)
@read_safe
async def get_current_report(
    session_id: int, session: Annotated[AsyncSession, Depends(get_session)]
) -> ReportRevisionOut:
    try:
        stored = await reports.get_revision(session, session_id)
    except reports.ReportNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    result = ReportRevisionOut.model_validate(stored)
    result.revisions = [
        ReportRevisionSummary.model_validate(row)
        for row in await repo.list_session_report_revisions(session, session_id)
    ]
    return result


@router.get("/{session_id}/report/revisions/{revision}/source")
@read_safe
async def get_report_source(
    session_id: int,
    revision: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, str | int]:
    try:
        stored = await reports.get_revision(session, session_id, revision)
    except reports.ReportNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"revision": stored.revision, "content": stored.content}


@router.get(
    "/{session_id}/report/revisions/{revision}", response_model=ReportRevisionOut
)
@read_safe
async def get_revision_metadata(
    session_id: int,
    revision: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ReportRevisionOut:
    try:
        stored = await reports.get_revision(session, session_id, revision)
    except reports.ReportNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return ReportRevisionOut.model_validate(stored)
