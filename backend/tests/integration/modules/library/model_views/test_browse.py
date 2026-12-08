"""Browse pages are built from one consistent catalog state.

On SQLite a page and a collection preview read inside one WAL snapshot, so a
catalog commit during construction (a library scan commits dozens per second)
cannot mix states and does not reject the read: the response is the state of
the revision it reports. An access change committed during the read still
rejects it, because a snapshot would otherwise publish rows the reader just
lost. Thumbnail arrivals keep their per-read authorization check.
"""

import pytest
from sqlalchemy import event, text
from sqlmodel import Session, SQLModel, create_engine

from app.core.errors import OperationError
from app.db.models import CollectionPermission, User
from app.db.session import _set_sqlite_pragmas
from app.modules.library.model_views.browse import (
    collection_preview,
    page_items,
    revision,
)
from app.schemas.library_browse import BrowseQuery
from tests.factories import (
    build_collection,
    build_model,
    build_user,
    grant_collection_role,
)


@pytest.fixture
def browse_database(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'browse.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    event.listen(engine, "connect", _set_sqlite_pragmas)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        user = build_user(session, superuser=True)
        model = build_model(session, "Original")
        yield engine, user.id, model.id
    engine.dispose()


def _commit_once_during_projection(engine, statement, parameters):
    """A writer on another connection commits while the page is being built."""
    race = {"committed": False}

    def writer(_conn, _cursor, sql, _parameters, _context, _many):
        if "browse_entries" in sql and not race["committed"]:
            race["committed"] = True
            with Session(engine) as other:
                other.execute(text(statement), parameters)
                other.commit()

    return race, writer


class TestBrowseSnapshots:
    def test_page_serves_the_snapshot_a_catalog_commit_races(self, browse_database):
        engine, user_id, model_id = browse_database
        race, writer = _commit_once_during_projection(
            engine,
            "UPDATE models SET name='During read' WHERE id=:id",
            {"id": model_id},
        )
        with Session(engine) as reader:
            user = reader.get(User, user_id)
            before = revision(reader).browse_revision
            event.listen(reader.connection(), "after_cursor_execute", writer)

            page = page_items(reader, user, BrowseQuery())

        assert race["committed"] is True
        assert [item.model.name for item in page.items] == ["Original"]
        assert page.browse_revision == before

    def test_preview_serves_the_snapshot_a_catalog_commit_races(self, browse_database):
        engine, user_id, _ = browse_database
        with Session(engine) as setup:
            folder = build_collection(setup, "Parts")
            model_id = build_model(setup, "Bracket", collection=folder).id
        race, writer = _commit_once_during_projection(
            engine,
            "UPDATE models SET name='During read' WHERE id=:id",
            {"id": model_id},
        )
        with Session(engine) as reader:
            user = reader.get(User, user_id)
            event.listen(reader.connection(), "after_cursor_execute", writer)

            preview = collection_preview(reader, user, "parts")

        assert race["committed"] is True
        assert [item.id for item in preview.items] == [model_id]

    @pytest.mark.parametrize("surface", ["page", "preview"], ids=["page", "preview"])
    def test_rejects_access_revoked_during_read(self, browse_database, surface):
        engine, _, _ = browse_database
        with Session(engine) as setup:
            folder = build_collection(setup, "Shared")
            member = build_user(setup)
            build_model(setup, "Shared part", collection=folder)
            grant_collection_role(setup, member, folder)
            member_id = member.id
        race, writer = _commit_once_during_projection(
            engine,
            f"DELETE FROM {CollectionPermission.__tablename__} WHERE user_id=:id",
            {"id": member_id},
        )
        with Session(engine) as reader:
            member = reader.get(User, member_id)
            event.listen(reader.connection(), "after_cursor_execute", writer)

            with pytest.raises(OperationError, match="browse_refresh_required"):
                if surface == "page":
                    page_items(reader, member, BrowseQuery())
                else:
                    collection_preview(reader, member, "shared")

        assert race["committed"] is True

    @pytest.mark.parametrize("surface", ["page", "preview"], ids=["page", "preview"])
    def test_releases_the_read_snapshot(self, browse_database, surface):
        engine, user_id, _ = browse_database
        with Session(engine) as reader:
            user = reader.get(User, user_id)
            if surface == "page":
                page_items(reader, user, BrowseQuery())
            else:
                collection_preview(reader, user, "parts")

            driver = reader.connection().connection.driver_connection
            assert driver.in_transaction is False

    @pytest.mark.parametrize("surface", ["page", "preview"], ids=["page", "preview"])
    def test_rejects_actor_disabled_after_authentication(
        self, browse_database, surface
    ):
        engine, user_id, _ = browse_database
        with Session(engine) as reader:
            user = reader.get(User, user_id)
            with Session(engine) as writer:
                writer.execute(
                    text("UPDATE users SET is_active=0 WHERE id=:id"), {"id": user_id}
                )
                writer.commit()

            with pytest.raises(OperationError, match="collection_permission_denied"):
                if surface == "page":
                    page_items(reader, user, BrowseQuery())
                else:
                    collection_preview(reader, user, "parts")


class TestThumbnailItems:
    @pytest.mark.parametrize("count", [1, 24])
    def test_uses_constant_projection_queries(self, browse_database, count):
        from app.modules.library.model_views.browse import thumbnail_items

        engine, user_id, first_id = browse_database
        with Session(engine) as reader:
            ids = [first_id] + [build_model(reader).id for _ in range(count - 1)]
            user = reader.get(User, user_id)
            statements = []

            def record(_conn, _cursor, statement, _parameters, _context, _many):
                statements.append(statement)

            event.listen(reader.connection(), "after_cursor_execute", record)
            result = thumbnail_items(reader, user, ids)
        assert len(result.items) == count
        # The source gallery adds one batch read; the selected mesh Artifact read is fixed
        # per page (their derivative rows add one more only when meshes exist).
        assert len(statements) == 6
        assert all(
            statement.lstrip().upper().startswith(("SELECT", "WITH"))
            for statement in statements
        )
        assert not any(
            "model_tags" in statement or "metadata" in statement
            for statement in statements
        )

    def test_rejects_permission_race(self, browse_database):
        from app.modules.library.model_views.browse import thumbnail_items

        engine, user_id, model_id = browse_database
        race = {"committed": False}

        def committed_writer(_conn, _cursor, statement, _parameters, _context, _many):
            if "FROM models" in statement and not race["committed"]:
                race["committed"] = True
                with Session(engine) as writer:
                    writer.execute(
                        text("UPDATE users SET is_superuser=0 WHERE id=:id"),
                        {"id": user_id},
                    )
                    writer.commit()

        with Session(engine) as reader:
            user = reader.get(User, user_id)
            event.listen(reader.connection(), "after_cursor_execute", committed_writer)
            with pytest.raises(OperationError, match="browse_refresh_required"):
                thumbnail_items(reader, user, [model_id])
        assert race["committed"] is True

    @pytest.mark.parametrize(
        "statement",
        [
            "UPDATE users SET is_active=0 WHERE id=:id",
            "UPDATE users SET auth_version=auth_version+1 WHERE id=:id",
            "DELETE FROM users WHERE id=:id",
        ],
    )
    def test_rejects_actor_revoked_after_authentication(
        self, browse_database, statement
    ):
        from app.modules.library.model_views.browse import thumbnail_items

        engine, user_id, model_id = browse_database
        with Session(engine) as reader:
            user = reader.get(User, user_id)
            with Session(engine) as writer:
                writer.execute(text(statement), {"id": user_id})
                writer.commit()
            with pytest.raises(OperationError, match="collection_permission_denied"):
                thumbnail_items(reader, user, [model_id])
