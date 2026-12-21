"""Opt-in SQLite preparation for cases that exercise the same Alembic prefix."""

from collections.abc import Callable
from functools import cache

import pytest

from alembic import command
from app.db.migrate import _alembic_config


@pytest.fixture(scope="module")
def sqlite_at_revision(
    tmp_path_factory: pytest.TempPathFactory,
) -> Callable[[str], str]:
    """Cache only the closed, unseeded database bytes within this module and worker."""

    @cache
    def snapshot(revision: str) -> bytes:
        path = tmp_path_factory.mktemp("prefix") / "vault.sqlite"
        command.upgrade(_alembic_config(f"sqlite:///{path}"), revision)
        return path.read_bytes()

    def copy(revision: str) -> str:
        path = tmp_path_factory.mktemp("migration") / "vault.sqlite"
        path.write_bytes(snapshot(revision))
        return f"sqlite:///{path}"

    return copy
