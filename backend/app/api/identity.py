"""The one endpoint that tells the frontend who is looking (story #0184).

``GET /api/identity`` returns the display name, the role, and whether an identity
was asserted — nothing else. The tailnet login is used only for the role lookup
in :mod:`app.identity` and never leaves the process; neither do the raw headers
or the configured role map.

Nothing here is persisted. The identity is resolved per request at the boundary
(:mod:`app.authz`), read here, and discarded.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from app.authz import read_safe, request_identity
from app.identity import RequestIdentity
from app.schemas import IdentityOut

router = APIRouter(prefix="/api/identity", tags=["identity"])

IdentityDep = Annotated[RequestIdentity, Depends(request_identity)]


@router.get("", response_model=IdentityOut)
@read_safe
async def get_identity(identity: IdentityDep) -> IdentityOut:
    """Report the resolved identity so the UI can name it and gate its controls."""
    return IdentityOut(
        display_name=identity.display_name,
        role=identity.role.value,
        asserted=identity.asserted,
    )
