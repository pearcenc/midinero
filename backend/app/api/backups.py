"""What the SPA may know about automatic backups (#0457).

``GET /api/backups`` says whether this run can take automatic backups and names
the open database's newest one. It never reveals or accepts a folder: where a
backup is written is the shell's ``MIDINERO_BACKUP_DIR`` and nothing else.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter

from app import backup
from app.authz import read_safe
from app.schemas import BackupsOut

router = APIRouter(prefix="/api/backups", tags=["backups"])


@router.get("", response_model=BackupsOut)
@read_safe
async def get_backups() -> BackupsOut:
    """Whether automatic backups are available, and the newest one's name."""
    latest = await asyncio.to_thread(backup.latest_automatic)
    return BackupsOut(available=backup.backup_root() is not None, latest=latest)
