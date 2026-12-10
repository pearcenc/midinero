"""Payee API — the case-insensitive autocomplete source."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

import app.repositories as repo
import app.services as services
from app.authz import read_safe
from app.db import get_session
from app.schemas import PayeeCreate, PayeeOut

router = APIRouter(prefix="/api/payees", tags=["payees"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


@router.get("", response_model=list[PayeeOut])
@read_safe
async def list_payees(
    session: SessionDep,
    q: Annotated[str | None, Query()] = None,
) -> list[PayeeOut]:
    payees = await repo.list_payees(session, q=q)
    return [PayeeOut(id=p.id, name=p.name) for p in payees]


@router.post("", response_model=PayeeOut)
async def create_payee(
    body: PayeeCreate, session: SessionDep, response: Response
) -> PayeeOut:
    """Find-or-create a payee case-insensitively.

    Returns the existing payee with ``200`` when the name already exists, or
    creates it and returns ``201`` — so a client can send a free-text payee and
    always end up with a stable id.
    """
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="payee name is required")
    existing = await repo.get_payee_named(session, name)
    if existing is not None:
        return PayeeOut(id=existing.id, name=existing.name)
    payee = await services.ensure_payee(session, name)
    await session.commit()
    response.status_code = status.HTTP_201_CREATED
    return PayeeOut(id=payee.id, name=payee.name)
