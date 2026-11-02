from __future__ import annotations

import os

import pytest

from sdb_identity.database import init_database, make_session_factory
from sdb_identity.astroquery_config import (
    VIZIER_SERVER_ENV,
    VIZIER_SERVERS_ENV,
    reset_vizier_mirror_health,
)


@pytest.fixture(autouse=True)
def clean_vizier_mirror_health(monkeypatch):
    # A list set by configuration is process-global; isolate tests which
    # intentionally exercise the original singular environment variable.
    monkeypatch.delenv(VIZIER_SERVER_ENV, raising=False)
    monkeypatch.delenv(VIZIER_SERVERS_ENV, raising=False)
    reset_vizier_mirror_health()
    yield
    reset_vizier_mirror_health()
    os.environ.pop(VIZIER_SERVER_ENV, None)
    os.environ.pop(VIZIER_SERVERS_ENV, None)


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "sdb.sqlite"
    init_database(path)
    return path


@pytest.fixture
def session_factory(db_path):
    return make_session_factory(db_path)

