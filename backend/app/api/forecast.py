"""Cash Flow Forecast API — one consistent forward projection (feature #0027).

``GET /api/forecast`` reads the active recurring schedule and the bank-account
balances and delegates to :func:`app.forecast_service.build_forecast`, returning
the projected transactions plus a per-account daily balance series. This is the
single source every forward-looking visual (chart #0029, grid #0030) reads
from, so the chart and grid can never disagree on the schedule.
"""

from __future__ import annotations

import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import read_safe
from app.db import get_session
from app.forecast_service import build_forecast
from app.schemas import ForecastResponse

router = APIRouter(prefix="/api/forecast", tags=["forecast"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


@router.get("", response_model=ForecastResponse)
@read_safe
async def get_forecast(
    start: datetime.date,
    end: datetime.date,
    session: SessionDep,
    payoffs_today: bool = False,
) -> ForecastResponse:
    """Project the schedule into ``[start, end]``, starting at today."""
    try:
        return await build_forecast(session, start, end, payoffs_today=payoffs_today)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
