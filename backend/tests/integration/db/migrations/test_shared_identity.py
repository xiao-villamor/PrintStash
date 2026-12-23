"""Adding ephemeral authentication state preserves the installed accounts."""

import pytest
from sqlmodel import Session, create_engine

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.models import User
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories.identity import build_user


class TestSharedIdentity:
    @pytest.mark.parametrize(
        "backend", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)]
    )
    def test_preserves_existing_account(self, tmp_path, backend):
        url = (
            fresh_postgres_database("auth_upgrade")
            if backend == "postgresql"
            else f"sqlite:///{tmp_path / 'old.db'}"
        )
        config = _alembic_config(url)
        if backend == "postgresql":
            run_migrations(url)
            command.downgrade(config, "d894076ee590")
        else:
            command.upgrade(config, "d894076ee590")
        engine = create_engine(normalize_database_url(url))
        try:
            with Session(engine) as session:
                user_id = build_user(session, "existing", auth_version=7).id
            command.upgrade(config, "cc29cf6481bd")
            with Session(engine) as session:
                user = session.get(User, user_id)
                assert user is not None
                assert (user.username, user.auth_version) == ("existing", 7)
        finally:
            engine.dispose()
