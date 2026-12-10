"""Unit + property tests for the identity/role derivation (story #0184).

``app/identity.py`` is a pure derivation and is held at 100% line coverage by
``scripts/run-backend-tests.sh``. Everything here runs without a database, a
framework, or a settings object.
"""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.identity import (
    ANONYMOUS_DISPLAY_NAME,
    ANONYMOUS_IDENTITY,
    DEFAULT_ANONYMOUS_ROLE,
    RequestIdentity,
    Role,
    RoleConfigError,
    anonymous_identity,
    normalize_login,
    parse_role,
    parse_role_map,
    resolve_identity,
)

ADMIN_MAP = {"boss@example.com": Role.ADMIN}


def _resolve(
    login: str | None,
    display_name: str | None = None,
    *,
    role_map: dict[str, Role] | None = None,
    default_role: Role = Role.READ_ONLY,
    anonymous_role: Role = DEFAULT_ANONYMOUS_ROLE,
) -> RequestIdentity:
    return resolve_identity(
        login,
        display_name,
        role_map=ADMIN_MAP if role_map is None else role_map,
        default_role=default_role,
        anonymous_role=anonymous_role,
    )


# --- roles ------------------------------------------------------------------


def test_exactly_two_roles() -> None:
    assert [role.value for role in Role] == ["Admin", "ReadOnly"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Admin", Role.ADMIN),
        ("admin", Role.ADMIN),
        ("  ADMIN  ", Role.ADMIN),
        ("ReadOnly", Role.READ_ONLY),
        ("readonly", Role.READ_ONLY),
        ("read-only", Role.READ_ONLY),
        ("read_only", Role.READ_ONLY),
    ],
)
def test_parse_role_accepts_spelling_variants(text: str, expected: Role) -> None:
    assert parse_role(text) is expected


@pytest.mark.parametrize("text", ["", "owner", "Administrator", "read only"])
def test_parse_role_rejects_anything_else(text: str) -> None:
    with pytest.raises(RoleConfigError):
        parse_role(text)


def test_can_write_is_admin_only() -> None:
    assert RequestIdentity("A", Role.ADMIN, True).can_write is True
    assert RequestIdentity("A", Role.READ_ONLY, True).can_write is False


# --- the configured map -----------------------------------------------------


@pytest.mark.parametrize("raw", ["", "   ", "\n\t "])
def test_empty_map_is_valid(raw: str) -> None:
    assert parse_role_map(raw) == {}


def test_map_accepts_pair_syntax() -> None:
    parsed = parse_role_map(
        " Boss@Example.com = Admin ; guest@example.com=ReadOnly\nmember@example.test=admin"
    )
    assert parsed == {
        "boss@example.com": Role.ADMIN,
        "guest@example.com": Role.READ_ONLY,
        "member@example.test": Role.ADMIN,
    }


def test_map_accepts_json_syntax() -> None:
    parsed = parse_role_map(
        '{"Boss@Example.com": "Admin", "viewer@example.test": "ReadOnly"}'
    )
    assert parsed == {
        "boss@example.com": Role.ADMIN,
        "viewer@example.test": Role.READ_ONLY,
    }


def test_map_skips_empty_entries_between_separators() -> None:
    assert parse_role_map("guest@example.test=Admin,,") == {
        "guest@example.test": Role.ADMIN
    }


@pytest.mark.parametrize(
    "raw",
    [
        "{not json",  # malformed JSON
        '["guest@example.test"]',  # not JSON-shaped, and not a 'login=Role' pair either
        "guest@example.test",  # no '=' separator
        " =Admin",  # empty login
        "guest@example.test=Owner",  # unknown role
    ],
)
def test_map_fails_loudly_rather_than_dropping_entries(raw: str) -> None:
    with pytest.raises(RoleConfigError):
        parse_role_map(raw)


def test_normalize_login_trims_and_casefolds() -> None:
    assert normalize_login("  Boss@Example.COM ") == "boss@example.com"


# --- resolution -------------------------------------------------------------


@pytest.mark.parametrize("login", [None, "", "   ", "\t\n"])
def test_missing_or_blank_login_is_anon_admin_by_default(login: str | None) -> None:
    identity = _resolve(login, "Ignored Name")
    assert identity == ANONYMOUS_IDENTITY
    assert identity.display_name == ANONYMOUS_DISPLAY_NAME == "Anon Admin"
    assert identity.role is Role.ADMIN
    assert identity.asserted is False
    assert identity.can_write is True


@pytest.mark.parametrize("login", [None, "", "   ", "\t\n"])
def test_a_configured_anonymous_role_applies_to_the_same_requests(
    login: str | None,
) -> None:
    """The fail-open default is a default, not a rule (#0193)."""
    identity = _resolve(login, "Ignored Name", anonymous_role=Role.READ_ONLY)
    assert identity.role is Role.READ_ONLY
    assert identity.can_write is False
    assert identity.asserted is False


def test_the_anonymous_display_name_names_the_role_it_resolved_to() -> None:
    """A missing button has no login to explain it, so the name carries it."""
    assert anonymous_identity(Role.ADMIN).display_name == "Anon Admin"
    assert anonymous_identity(Role.READ_ONLY).display_name == "Anon ReadOnly"
    assert anonymous_identity().role is DEFAULT_ANONYMOUS_ROLE


@pytest.mark.parametrize("anonymous_role", list(Role))
def test_the_anonymous_role_never_touches_an_identified_login(
    anonymous_role: Role,
) -> None:
    """The two settings answer different questions and do not cross."""
    mapped = _resolve("boss@example.com", "The Boss", anonymous_role=anonymous_role)
    assert mapped == RequestIdentity("The Boss", Role.ADMIN, True)
    unmapped = _resolve("guest@example.com", "Guest", anonymous_role=anonymous_role)
    assert unmapped == RequestIdentity("Guest", Role.READ_ONLY, True)


def test_mapped_login_gets_its_configured_role() -> None:
    identity = _resolve("boss@example.com", "The Boss")
    assert identity == RequestIdentity("The Boss", Role.ADMIN, True)


def test_unmapped_login_gets_the_default_role() -> None:
    assert _resolve("guest@example.com", "Guest").role is Role.READ_ONLY


def test_unmapped_login_honours_a_configured_admin_default() -> None:
    identity = _resolve("guest@example.com", "Guest", default_role=Role.ADMIN)
    assert identity.role is Role.ADMIN


def test_empty_map_leaves_every_identified_login_on_the_default() -> None:
    assert _resolve("boss@example.com", role_map={}).role is Role.READ_ONLY


@pytest.mark.parametrize(
    "login", ["BOSS@EXAMPLE.COM", "  boss@example.com  ", "Boss@Example.Com"]
)
def test_login_matching_is_case_insensitive_and_trimmed(login: str) -> None:
    assert _resolve(login, "The Boss").role is Role.ADMIN


def test_display_name_falls_back_to_the_trimmed_login() -> None:
    assert _resolve("  guest@example.com  ", None).display_name == "guest@example.com"
    assert _resolve("guest@example.com", "   ").display_name == "guest@example.com"


def test_login_is_never_exposed_when_a_display_name_exists() -> None:
    assert _resolve("guest@example.com", "  Guest Person ").display_name == (
        "Guest Person"
    )


# --- properties -------------------------------------------------------------

# A login alphabet that round-trips through upper()/casefold(). Unicode oddities
# such as the dotless 'ı' do not, and are not tailnet logins.
_LOGINS = st.text(
    alphabet=st.characters(
        min_codepoint=33, max_codepoint=126, blacklist_characters="=,;"
    ),
    min_size=1,
    max_size=40,
)


@given(login=_LOGINS, display=st.text(max_size=40))
def test_property_asserted_identity_is_never_anonymous(
    login: str, display: str
) -> None:
    """Any non-blank login yields an asserted identity with a non-empty name."""
    identity = _resolve(login, display)
    assert identity.asserted is True
    assert identity.display_name.strip() != ""


@given(login=_LOGINS)
def test_property_unmapped_logins_cannot_write_under_the_shipped_default(
    login: str,
) -> None:
    """A forgotten map entry costs write access; it never grants it."""
    identity = resolve_identity(login, None, role_map={}, default_role=Role.READ_ONLY)
    assert identity.can_write is False


@given(login=_LOGINS)
def test_property_case_and_whitespace_do_not_change_the_resolved_role(
    login: str,
) -> None:
    role_map = {normalize_login(login): Role.ADMIN}
    spellings = (login, f"  {login}  ", login.upper(), login.lower())
    roles = {
        resolve_identity(
            spelling, None, role_map=role_map, default_role=Role.READ_ONLY
        ).role
        for spelling in spellings
    }
    assert roles == {Role.ADMIN}
