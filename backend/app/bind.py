"""The bind address is a decision, not a default (story #0307).

This fork's perimeter is the **loopback interface**. There is no tailnet in
front of the app any more, so the thing that made an unidentified request safe
to treat as ``Admin`` is now simply that nothing off this host can open a socket
to it. That was true by accident before — every script in the repository already
binds ``127.0.0.1`` — and nothing checked it.

So it is checked here. :func:`check_bind` refuses one combination:

    a bind that is not loopback  +  an unidentified request resolving to Admin

and refuses it at boot, where it is one loud failure, rather than at the first
request from the neighbouring machine, where it is not a failure at all. Two
different statements clear it, and they are not interchangeable:

* ``MIDINERO_IDENTITY_ANONYMOUS_ROLE=ReadOnly`` removes the *capability*, so the
  exposure no longer matters. Nothing has to be trusted for this to hold.
* ``MIDINERO_BIND_BEYOND_LOOPBACK=1`` asserts that something in front of the
  bind is the perimeter — a container port published on ``127.0.0.1``, a reverse
  proxy that asserts identity. That is a fact about a network the app cannot
  see, so it is accepted and then reported loudly at every boot.

This module is a **pure derivation**: no settings import, no I/O, no framework
types. :mod:`app.config` calls it at boot and :mod:`app.serve` binds what it
validated.
"""

from __future__ import annotations

from ipaddress import ip_address

from app.identity import Role

#: Hostnames that resolve to the loopback interface on any ordinary host. A name
#: that is not on this list is not resolved — a DNS answer is not a property of
#: this configuration, and a name that resolves to loopback today can resolve
#: somewhere else tomorrow without the configuration changing.
LOOPBACK_HOSTNAMES = frozenset(
    {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}
)


class UnsafeBindError(ValueError):
    """A non-loopback bind would hand Admin to an unidentified request."""


def is_loopback(host: str) -> bool:
    """Whether ``host`` names the loopback interface and nothing else.

    An empty host, ``0.0.0.0``, ``::`` and ``*`` all mean "every interface" and
    are not loopback. An unrecognized name is treated as not loopback: the
    conservative answer is the one that fails towards a refusal.
    """
    candidate = host.strip().strip("[]").casefold()
    if not candidate:
        return False
    if candidate in LOOPBACK_HOSTNAMES:
        return True
    try:
        return ip_address(candidate).is_loopback
    except ValueError:
        return False


def check_bind(host: str, anonymous_role: Role, *, acknowledged: bool) -> str | None:
    """Validate one bind, returning the warning to log, or ``None``.

    Raises :class:`UnsafeBindError` for the one refused combination. A returned
    string is the acknowledged case: allowed, and reported at every boot.
    """
    if is_loopback(host):
        return None
    if anonymous_role is not Role.ADMIN:
        return None
    if acknowledged:
        return (
            f"Serving on {host}, which is not loopback, while a request with no "
            "identity header resolves to Admin. Allowed because "
            "MIDINERO_BIND_BEYOND_LOOPBACK is set: something in front of this "
            "bind is the perimeter. Nothing here can verify that."
        )
    raise UnsafeBindError(
        f"Refusing to start: MIDINERO_HOST={host!r} is not a loopback address, "
        "and a request carrying no identity header resolves to Admin, so "
        "anything that can reach this port has full write capability. Either "
        "set MIDINERO_IDENTITY_ANONYMOUS_ROLE=ReadOnly, or — if something in "
        "front of this bind really is the perimeter — set "
        "MIDINERO_BIND_BEYOND_LOOPBACK=1 to say so. See docs/architecture.md "
        "§ Single-user, no auth."
    )
