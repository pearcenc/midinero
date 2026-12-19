"""Per-launch authentication for the desktop loopback listener (#0389).

The shell's readiness probe sends a fresh challenge instead of the token and
expects an HMAC of it keyed by the token, so a listener that is not this
backend neither receives the token nor can prove readiness (#0442).

Whether the token is required is read from the app-wide settings file on each
request, never from a database, so no file the user opens can turn it off
(#0425).
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app import settings_file

TOKEN_HEADER = b"x-midinero-desktop-token"
CHALLENGE_HEADER = b"x-midinero-desktop-challenge"
READY_CONTEXT = b"midinero-desktop-ready:"
_CHALLENGE = re.compile(rb"[0-9a-f]{64}")


def readiness_proof(token: bytes, challenge: bytes) -> str:
    """The answer only a backend holding *token* can give to *challenge*."""
    return hmac.new(token, READY_CONTEXT + challenge, hashlib.sha256).hexdigest()


class DesktopAuthMiddleware:
    """Gate the entire desktop HTTP surface, including static files and health."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.token = os.environ.get("MIDINERO_DESKTOP_TOKEN", "").encode("ascii")
        self.desktop = os.environ.get("MIDINERO_DESKTOP") == "1"
        if self.desktop and len(self.token) < 64:
            raise RuntimeError("Desktop launch requires a per-launch access token")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            challenge = self._challenge(scope)
            if challenge is not None:
                await JSONResponse(
                    {"proof": readiness_proof(self.token, challenge)},
                    headers={"Cache-Control": "no-store"},
                )(scope, receive, send)
                return
            supplied = [value for key, value in scope["headers"] if key == TOKEN_HEADER]
            desktop_client = (
                self.desktop
                and len(supplied) == 1
                and secrets.compare_digest(supplied[0], self.token)
            )
            state = scope.setdefault("state", {})
            state["desktop_client"] = desktop_client
            state["desktop_without_token"] = self.desktop and not desktop_client
            if (
                self.desktop
                and settings_file.values()["desktop_token_required"]
                and not desktop_client
            ):
                await JSONResponse(
                    {"detail": "Desktop access token required"},
                    status_code=403,
                    headers={"Cache-Control": "no-store"},
                )(scope, receive, send)
                return
        await self.app(scope, receive, send)

    def _challenge(self, scope: Scope) -> bytes | None:
        """The readiness challenge on a desktop ``GET /health``, if well formed."""
        if not self.desktop or scope["method"] != "GET" or scope["path"] != "/health":
            return None
        supplied: list[bytes] = [
            value for key, value in scope["headers"] if key == CHALLENGE_HEADER
        ]
        if len(supplied) != 1 or not _CHALLENGE.fullmatch(supplied[0]):
            return None
        return supplied[0]
