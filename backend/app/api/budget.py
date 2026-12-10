"""Read-only Budget API backed by the shared derivation (#0366)."""

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import read_safe
from app.budget_service import build_budget
from app.db import get_session
from app.schemas import BudgetResponse

router = APIRouter(prefix="/api/budget", tags=["budget"])


@router.get("", response_model=BudgetResponse)
@read_safe
async def get_budget(
    session: Annotated[AsyncSession, Depends(get_session)],
    start: date | None = None,
    end: date | None = None,
    label: int | Literal["unlabelled"] | None = None,
) -> BudgetResponse:
    try:
        return await build_budget(session, start, end, label=label)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
