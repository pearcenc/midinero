"""Label API — the case-insensitive single-select source (#0304)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

import app.repositories as repo
from app.authz import read_safe
from app.db import get_session
from app.models import Label
from app.schemas import (
    LabelCreate,
    LabelOut,
    LabelSpendingVisibilityRequest,
    LabelUpdate,
    LabelWithUsage,
)

router = APIRouter(prefix="/api/labels", tags=["labels"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _out(label: Label) -> LabelOut:
    return LabelOut(
        id=label.id,
        name=label.name,
        color=label.color,
        spending_visible=label.spending_visible,
    )


@router.get("", response_model=list[LabelWithUsage])
@read_safe
async def list_labels(
    session: SessionDep,
    q: Annotated[str | None, Query()] = None,
) -> list[LabelWithUsage]:
    labels = await repo.list_labels(session, q=q)
    usage = await repo.count_labels_usage(session, [label.id for label in labels])
    return [
        LabelWithUsage(**_out(label).model_dump(), usage=usage.get(label.id, 0))
        for label in labels
    ]


@router.post("", response_model=LabelOut)
async def create_label(
    body: LabelCreate, session: SessionDep, response: Response
) -> LabelOut:
    """Find-or-create a label case-insensitively (``200`` when it already exists)."""
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="label name is required")
    existing = await repo.get_label_named(session, name)
    if existing is not None:
        return _out(existing)
    label = await repo.create_label(session, name, color=body.color)
    await session.commit()
    response.status_code = status.HTTP_201_CREATED
    return _out(label)


@router.put("/spending-visibility", response_model=list[LabelOut])
async def update_spending_visibility(
    body: LabelSpendingVisibilityRequest, session: SessionDep
) -> list[LabelOut]:
    labels = await repo.update_label_spending_visibility(
        session, {item.id: item.spending_visible for item in body.labels}
    )
    if labels is None:
        await session.rollback()
        raise HTTPException(status_code=404, detail="one or more labels not found")
    await session.commit()
    return [_out(label) for label in labels]


@router.patch("/{label_id}", response_model=LabelOut)
async def update_label_color(
    label_id: int, body: LabelUpdate, session: SessionDep
) -> LabelOut:
    label = await repo.get_label(session, label_id)
    if label is None:
        raise HTTPException(status_code=404, detail="label not found")
    label = await repo.update_label_color(session, label, body.color)
    await session.commit()
    return _out(label)


@router.delete("/{label_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_label(label_id: int, session: SessionDep) -> Response:
    label = await repo.get_label(session, label_id)
    if label is None:
        raise HTTPException(status_code=404, detail="label not found")
    usage = await repo.count_label_usage(session, label_id)
    if usage > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"label is used by {usage} entities",
        )
    await repo.delete_label(session, label)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
