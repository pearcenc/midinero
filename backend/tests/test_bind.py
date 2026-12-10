"""The bind-address decision (story #0307).

The app's perimeter is the loopback interface, and before this story nothing
checked it: every script happened to bind ``127.0.0.1``, so a single
``--host 0.0.0.0`` typed for convenience would have handed full Admin capability
to the local network silently. These tests pin the refusal, the two different
ways out of it, and the deliberate conservatism about names.
"""

from __future__ import annotations

import pytest

from app.bind import UnsafeBindError, check_bind, is_loopback
from app.config import Settings
from app.identity import Role


@pytest.mark.parametrize(
    "host",
    ["127.0.0.1", "127.1.2.3", "::1", "[::1]", "localhost", "LocalHost", " ::1 "],
)
def test_loopback_spellings(host: str) -> None:
    assert is_loopback(host) is True


@pytest.mark.parametrize(
    "host",
    ["0.0.0.0", "::", "", "   ", "*", "192.168.1.10", "midinero.example", "[::]"],
)
def test_everything_else_is_not_loopback(host: str) -> None:
    """Including a hostname that might resolve to loopback today.

    A DNS answer is not a property of this configuration; treating an
    unrecognized name as exposed fails towards the refusal.
    """
    assert is_loopback(host) is False


def test_a_loopback_bind_needs_no_acknowledgement() -> None:
    assert check_bind("127.0.0.1", Role.ADMIN, acknowledged=False) is None


def test_a_read_only_anonymous_role_removes_the_exposure() -> None:
    """The capability is gone, so nothing has to be trusted about the network."""
    assert check_bind("0.0.0.0", Role.READ_ONLY, acknowledged=False) is None


def test_an_unacknowledged_public_bind_with_anonymous_admin_is_refused() -> None:
    with pytest.raises(UnsafeBindError) as excinfo:
        check_bind("0.0.0.0", Role.ADMIN, acknowledged=False)
    message = str(excinfo.value)
    # The refusal has to name both ways out, or it is a wall rather than a gate.
    assert "MIDINERO_IDENTITY_ANONYMOUS_ROLE=ReadOnly" in message
    assert "MIDINERO_BIND_BEYOND_LOOPBACK=1" in message


def test_an_acknowledged_public_bind_is_allowed_and_reported() -> None:
    warning = check_bind("0.0.0.0", Role.ADMIN, acknowledged=True)
    assert warning is not None
    assert "0.0.0.0" in warning
    assert "Nothing here can verify that." in warning


# ---- the same three answers, through Settings -------------------------------


def test_the_default_bind_is_loopback() -> None:
    settings = Settings(_env_file=None)
    assert settings.host == "127.0.0.1"
    assert settings.port == 8000
    assert settings.bind_beyond_loopback is False
    assert settings.bind_warning is None


def test_settings_refuse_to_build_on_the_unsafe_combination() -> None:
    """Boot-time, not request-time: one loud failure instead of none at all."""
    with pytest.raises(ValueError, match="not a loopback address"):
        Settings(_env_file=None, host="0.0.0.0")


def test_settings_carry_the_warning_for_an_acknowledged_bind() -> None:
    settings = Settings(_env_file=None, host="0.0.0.0", bind_beyond_loopback=True)
    assert settings.bind_warning is not None
