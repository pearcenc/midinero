"""Requester identity and role resolution (feature #0183, story #0184).

`midinero` still has **no authentication and no user model**. What it now has is
*authorization over proxy-asserted identity*: a reverse proxy in front of the
app may strip any inbound ``X-Tailscale-*`` headers, resolve the caller, and
inject its own. The backend reads two of them:

* ``X-Tailscale-User-LoginName`` — the tailnet login, used **only** to look up a
  role. It is never persisted, never logged, and never returned by the API.
* ``X-Tailscale-User-DisplayName`` — the name shown in the title bar.

Those headers are trustworthy exactly as far as the backend is unreachable
except through that proxy (story #0189). Nothing in this fork deploys one
(#0307) — the perimeter is the loopback bind :mod:`app.bind` enforces — so the
header path is kept, works, and is not a supported deployment.

This module is a **pure derivation**: no I/O, no framework types, no settings
import. :func:`resolve_identity` maps ``(login, display name, config)`` to a
:class:`RequestIdentity`. The request-boundary plumbing lives in
:mod:`app.authz`, and the configuration that feeds it in :mod:`app.config`.

**Anonymous is Admin by default, and that default is configurable.** A request
with no login header — the ordinary ``make dev`` loop, ``pytest``, the browser
e2e suite, and an identity-less proxied request — resolves to ``Anon Admin`` with
full Admin capability. That is an intentional fail-open rule for a single-user
app whose real perimeter is the loopback bind, and it is what an unconfigured
run still gets. A deployment that wants the other direction sets
``MIDINERO_IDENTITY_ANONYMOUS_ROLE=ReadOnly`` (story #0193) and the same request
resolves to ``Anon ReadOnly`` instead. The role is named in the display name so
the mode is never mistaken for an Admin who lost their buttons.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

#: Identity headers injected by a proxy. The names are inherited from ``tsnsrv``
#: (#0307) and are not a claim that Tailscale is involved; anything a caller
#: supplies under them must be stripped by the proxy before it reaches us.
LOGIN_HEADER = "X-Tailscale-User-LoginName"
DISPLAY_NAME_HEADER = "X-Tailscale-User-DisplayName"


class Role(StrEnum):
    """The two roles. There is no third, and none is stored in the database."""

    #: May do everything the app does.
    ADMIN = "Admin"
    #: May inspect and analyze everything, but may not alter financial records
    #: or scheduled bills/deposits. Operational persistence (chat sessions,
    #: messages, tool audits, agent memories, agent settings) stays allowed.
    READ_ONLY = "ReadOnly"


@dataclass(frozen=True)
class RequestIdentity:
    """Who is making this request and what they may do.

    Resolved once per request and discarded: nothing here is written to the
    database, and no table carries a user column.
    """

    #: Name to show in the UI. Never a login when an identity was asserted with
    #: a display name; falls back to the login, then to ``Anon Admin``.
    display_name: str
    role: Role
    #: Whether the proxy asserted an identity at all.
    asserted: bool

    @property
    def can_write(self) -> bool:
        """Whether this requester may perform protected financial writes."""
        return self.role is Role.ADMIN


#: The anonymous role an unconfigured deployment gets. Admin: the fail-open rule
#: local development, ``pytest``, and the e2e suite all run on.
DEFAULT_ANONYMOUS_ROLE = Role.ADMIN


def anonymous_identity(role: Role = DEFAULT_ANONYMOUS_ROLE) -> RequestIdentity:
    """Return the identity of a request that carried no usable login header.

    The role is named in the display name — ``Anon Admin``, ``Anon ReadOnly`` —
    because the anonymous case is the one where a missing button has no login to
    explain it. A viewer who can see *which* anonymous role they got can tell a
    configuration choice from an outage.
    """
    return RequestIdentity(display_name=f"Anon {role.value}", role=role, asserted=False)


#: The anonymous identity of an unconfigured deployment: ``Anon Admin``.
ANONYMOUS_IDENTITY = anonymous_identity()

#: Display name used when no identity was asserted and none is configured.
ANONYMOUS_DISPLAY_NAME = ANONYMOUS_IDENTITY.display_name


class RoleConfigError(ValueError):
    """Raised when the configured role map or default role cannot be parsed."""


def parse_role(value: str) -> Role:
    """Return the :class:`Role` named by ``value``, case- and space-insensitively.

    Accepts ``Admin``/``admin`` and ``ReadOnly``/``read-only``/``read_only``, so
    a hand-edited ``.env`` is not a spelling test.
    """
    normalized = value.strip().casefold().replace("-", "").replace("_", "")
    if normalized == "admin":
        return Role.ADMIN
    if normalized == "readonly":
        return Role.READ_ONLY
    raise RoleConfigError(f"unknown role {value!r} (expected Admin or ReadOnly)")


def normalize_login(login: str) -> str:
    """Return the comparison form of a login: trimmed and case-folded."""
    return login.strip().casefold()


def parse_role_map(raw: str) -> dict[str, Role]:
    """Parse the configured login→role map into a normalized lookup table.

    Two spellings are accepted so the value is comfortable in a ``.env`` file:

    * a JSON object — ``{"someone@example.com": "Admin"}``
    * comma-, semicolon-, or newline-separated pairs —
      ``someone@example.com=Admin, guest@example.com=ReadOnly``

    An empty or whitespace-only value is a valid empty map, meaning every
    identified login gets the configured default role. Keys are normalized with
    :func:`normalize_login`, so lookups are case-insensitive and trimmed. A
    malformed entry raises :class:`RoleConfigError` rather than being skipped —
    a role map that silently loses an entry is a silent grant or a silent lockout.
    """
    text = raw.strip()
    if not text:
        return {}
    pairs: list[tuple[str, str]] = []
    if text.startswith("{"):
        # A value opening with '{' is meant as JSON; if it parses at all it is
        # an object, so there is no non-object case to reject here.
        try:
            decoded: dict[str, object] = json.loads(text)
        except json.JSONDecodeError as exc:
            raise RoleConfigError(f"role map is not valid JSON: {exc}") from exc
        pairs = [(str(key), str(value)) for key, value in decoded.items()]
    else:
        for chunk in text.replace(";", ",").replace("\n", ",").split(","):
            entry = chunk.strip()
            if not entry:
                continue
            login, separator, role_name = entry.partition("=")
            if not separator:
                raise RoleConfigError(f"role map entry {entry!r} is not 'login=Role'")
            pairs.append((login, role_name))
    mapping: dict[str, Role] = {}
    for login, role_name in pairs:
        key = normalize_login(login)
        if not key:
            raise RoleConfigError("role map contains an empty login")
        mapping[key] = parse_role(role_name)
    return mapping


def resolve_identity(
    login: str | None,
    display_name: str | None = None,
    *,
    role_map: Mapping[str, Role],
    default_role: Role,
    anonymous_role: Role = DEFAULT_ANONYMOUS_ROLE,
) -> RequestIdentity:
    """Resolve one request's identity from its headers and the configured map.

    ``login`` is the raw ``X-Tailscale-User-LoginName`` value and ``display_name``
    the raw ``X-Tailscale-User-DisplayName``; either may be ``None`` or blank.

    * No login (missing, empty, or whitespace-only) → ``anonymous_role``, shown
      as ``Anon <role>``, ``asserted=False``. It is :data:`DEFAULT_ANONYMOUS_ROLE`
      (Admin) unless the deployment configures otherwise. The display-name header
      is ignored in that case — an identity-less request has no identity to name.
    * A login present in ``role_map`` (compared case-insensitively, trimmed) →
      that role.
    * A login absent from ``role_map`` → ``default_role``, which is ``ReadOnly``
      in the shipped configuration: a forgotten map entry costs someone their
      write access, never grants it.

    The two configured roles answer different questions and are deliberately
    separate: ``default_role`` is what an *identified* login the map forgot gets,
    and ``anonymous_role`` is what a request with *no identity at all* gets. The
    shipped values fail in opposite directions on purpose — closed for the
    former, open for the latter — because the tailnet, not the header, is the
    perimeter.

    A login without a display name displays as the login itself.
    """
    if login is None or not login.strip():
        return anonymous_identity(anonymous_role)
    trimmed_login = login.strip()
    shown = (display_name or "").strip() or trimmed_login
    role = role_map.get(normalize_login(trimmed_login), default_role)
    return RequestIdentity(display_name=shown, role=role, asserted=True)
