from __future__ import annotations

import pytest

from sdb_identity.access import UserService


def test_user_service_manages_admin_and_disabled_state(session_factory):
    users = UserService(session_factory)

    created = users.add("alice@example.com")
    assert created.username == "alice@example.com"
    assert created.is_admin is False
    assert created.disabled is False

    users.set_admin("alice@example.com", True)
    users.set_disabled("alice@example.com", True)
    assert users.get("alice@example.com").is_admin is True
    assert users.get("alice@example.com").disabled is True

    users.set_disabled("alice@example.com", False)
    users.set_admin("alice@example.com", False)
    assert users.list()[0].disabled is False
    assert users.list()[0].is_admin is False


def test_user_service_rejects_unknown_and_duplicate_users(session_factory):
    users = UserService(session_factory)
    users.add("alice")

    with pytest.raises(ValueError, match="already exists"):
        users.add("alice")
    with pytest.raises(KeyError, match="user not found"):
        users.set_admin("missing", True)
    with pytest.raises(ValueError, match="username is required"):
        users.add("  ")
