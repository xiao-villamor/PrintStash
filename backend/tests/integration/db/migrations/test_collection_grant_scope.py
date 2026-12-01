"""Collection grant migration preserves inheritance without widening access on rollback."""

from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlmodel import Session

from alembic import command
from app.db.models import CollectionRole
from app.modules.identity.rbac import effective_collection_role
from tests.factories import build_collection, build_user, grant_collection_role
from tests.factories.migration_rows import seed_schema_row
from tests.paths import ALEMBIC_DIR, ALEMBIC_INI

PARENT = "43560bddc4ed"
REVISION = "9e25c7ef82c6"


@pytest.fixture
def previous_database(tmp_path: Path):
    url = f"sqlite:///{tmp_path / 'collection-grants.sqlite'}"
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(ALEMBIC_DIR))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, PARENT)
    engine = create_engine(url)
    try:
        yield config, engine
    finally:
        engine.dispose()


class TestCollectionGrantScopeMigration:
    def test_upgrade_preserves_inherited_access(self, previous_database):
        config, engine = previous_database
        with Session(engine) as session:
            target = build_user(session)
            parent = build_collection(session, "Projects")
            child = build_collection(session, "Parts", parent=parent)
            with engine.begin() as connection:
                seed_schema_row(
                    connection,
                    "collection_permissions",
                    user_id=target.id,
                    collection_id=parent.id,
                    role="EDIT",
                    created_at=target.created_at,
                    updated_at=target.created_at,
                )

            command.upgrade(config, REVISION)

            assert (
                effective_collection_role(session, target, child.id)
                == CollectionRole.EDIT
            )

    def test_downgrade_removes_direct_only_grants(self, previous_database):
        config, engine = previous_database
        command.upgrade(config, REVISION)
        with Session(engine) as session:
            target = build_user(session)
            root = build_collection(session, "Projects")
            child = build_collection(session, "Parts", parent=root)
            direct = grant_collection_role(
                session, target, root, CollectionRole.EDIT, include_descendants=False
            )
            recursive = grant_collection_role(session, target, child)
            direct_id, recursive_id = direct.id, recursive.id

        command.downgrade(config, PARENT)

        with engine.connect() as connection:
            assert connection.execute(
                text(
                    "SELECT id FROM collection_permissions WHERE id IN (:direct, :recursive)"
                ),
                {"direct": direct_id, "recursive": recursive_id},
            ).scalars().all() == [recursive_id]

    def test_round_trip_retains_authorization_revision_triggers(
        self, previous_database
    ):
        config, engine = previous_database
        command.upgrade(config, REVISION)
        command.downgrade(config, PARENT)
        command.upgrade(config, REVISION)

        with Session(engine) as session:
            collection = build_collection(session)
            target = build_user(session)
            revision = text(
                "SELECT authorization_revision FROM library_revision WHERE id=1"
            )
            before = session.execute(revision).scalar_one()

            grant_collection_role(session, target, collection)

            assert session.execute(revision).scalar_one() > before
