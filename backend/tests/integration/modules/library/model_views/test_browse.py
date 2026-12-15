"""Browse pages are built from one consistent catalog state.

On SQLite a page and a collection preview read inside one WAL snapshot, so a
catalog commit during construction (a library scan commits dozens per second)
cannot mix states and does not reject the read: the response is the state of
the revision it reports. An access change committed during the read still
rejects it, because a snapshot would otherwise publish rows the reader just
lost. Thumbnail arrivals keep their per-read authorization check.

Derived mesh measurements bind only a view filtered by measured extent; any
other card receives its measured extent through the arrival read.
"""

import base64
import hashlib
import hmac
import json

import pytest
from sqlalchemy import event, func, literal, select, text
from sqlmodel import Session, SQLModel, col, create_engine

from app.core.config import settings
from app.core.errors import OperationError
from app.db.content_search import bind_content_search
from app.db.models import (
    CollectionPermission,
    DerivativeKind,
    FileType,
    Model,
    User,
)
from app.db.session import _set_sqlite_pragmas
from app.modules.library.model_views.browse import (
    collection_preview,
    page_items,
    revision,
)
from app.schemas.library_browse import BrowseQuery
from app.schemas.models import ModelBoundingBoxRead, ModelDimensionRange, ModelSort
from tests._browse_orders import build_ordered_library, entry, walk
from tests.factories import (
    build_collection,
    build_derivative,
    build_file,
    build_metadata,
    build_model,
    build_model_cover,
    build_user,
    grant_collection_role,
)
from tests.fakes.sqlite_work import query_plans, sqlite_work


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
        # per page (their derivative rows add one more only when meshes exist). The
        # measured extent is one batch read, never card hydration.
        assert len(statements) == 7
        assert all(
            statement.lstrip().upper().startswith(("SELECT", "WITH"))
            for statement in statements
        )
        assert not any("model_tags" in statement for statement in statements)
        assert sum("metadata" in statement for statement in statements) == 1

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

    def test_projects_only_visible_models_in_requested_order(self, browse_database):
        from app.modules.library.model_views.browse import thumbnail_items

        engine, _, root_model = browse_database
        with Session(engine) as reader:
            folder = build_collection(reader, "Allowed")
            private = build_collection(reader, "Private")
            user = build_user(reader)
            first = build_model(reader, collection=folder)
            second = build_model(reader, collection=folder, thumbnail_path="123.png")
            hidden = build_model(reader, collection=private)
            trashed = build_model(reader, collection=folder, trashed=True)
            grant_collection_role(reader, user, folder)
            requested = [second.id, hidden.id, root_model, first.id, trashed.id]

            result = thumbnail_items(reader, user, [*requested, second.id, 10**9])

        assert [(item.model_id, item.thumbnail_url) for item in result.items] == [
            (second.id, "/api/v1/files/123/thumbnail"),
            (first.id, None),
        ]

    def test_reads_a_cover_chosen_after_the_model_loaded(self, browse_database):
        from app.modules.library.model_views.browse import thumbnail_items

        engine, user_id, model_id = browse_database
        with Session(engine) as reader:
            user = reader.get_one(User, user_id)
            assert reader.get_one(Model, model_id).cover_filename is None
            with Session(engine) as writer:
                cover = build_model_cover(writer, writer.get_one(Model, model_id))
                writer.commit()
                filename = cover.filename

            [item] = thumbnail_items(reader, user, [model_id]).items

        assert item.thumbnail_url == (
            f"/api/v1/models/{model_id}/cover/content?v={filename}&size=thumbnail"
        )
        assert item.previews.cover_image_kind == "photo"

    @pytest.mark.parametrize("superuser", [True, False], ids=["admin", "viewer"])
    # PrintStash never gathers statistics, but an operator may ANALYZE a vault.
    @pytest.mark.parametrize(
        "analyzed", [False, True], ids=["without-statistics", "after-analyze"]
    )
    def test_work_stays_flat_as_the_catalog_grows(
        self, browse_database, superuser, analyzed
    ):
        from app.modules.library.model_views.browse import thumbnail_items

        engine, _, _ = browse_database
        with Session(engine) as reader:
            folder = build_collection(reader, "Allowed")
            user = build_user(reader, superuser=superuser)
            grant_collection_role(reader, user, folder)

            def publish(model: Model) -> None:
                file = build_file(reader, model, file_type=FileType.THREE_MF)
                build_derivative(
                    reader,
                    file,
                    DerivativeKind.METADATA,
                    output_json=json.dumps(
                        {"geometry": "mesh", "source_sha256": file.sha256}
                    ),
                )

            requested = build_model(reader, collection=folder)
            publish(requested)

            def read() -> tuple[int, list[str]]:
                if analyzed:
                    reader.connection().exec_driver_sql("ANALYZE")
                reader.commit()
                with query_plans(reader) as plans, sqlite_work(reader) as work:
                    result = thumbnail_items(reader, user, [requested.id])
                assert [item.model_id for item in result.items] == [requested.id]
                return work.instructions, plans

            small, _ = read()
            for _ in range(400):
                publish(build_model(reader, collection=folder))
            large, plans = read()

        assert not [
            plan
            for plan in plans
            if plan.startswith("SCAN models") or "kind_recipe_state" in plan
        ], plans
        assert large <= max(1000, small * 2)


def _measure(session: Session, model_id: int, extent: float) -> int:
    file = build_file(session, session.get_one(Model, model_id), file_type=FileType.STL)
    build_metadata(session, file, bbox_x_mm=extent, bbox_y_mm=extent, bbox_z_mm=extent)
    session.commit()
    return int(file.id)


def _remeasure(engine, file_id: int, extent: float) -> None:
    with Session(engine) as other:
        other.execute(
            text("UPDATE metadata SET bbox_x_mm=:extent WHERE file_id=:id"),
            {"id": file_id, "extent": extent},
        )
        other.commit()


class TestDerivedMeasurements:
    def test_continues_an_unfiltered_page_across_a_measurement(self, browse_database):
        engine, user_id, model_id = browse_database
        with Session(engine) as reader:
            second = build_model(reader, "Second").id
            file_id = _measure(reader, model_id, 10)
            _measure(reader, second, 10)
            user = reader.get_one(User, user_id)
            first = page_items(reader, user, BrowseQuery(limit=1))
            assert first.geometry_revision is None

            _remeasure(engine, file_id, 50)
            rest = page_items(
                reader, user, BrowseQuery(limit=1, cursor=first.next_cursor)
            )

        assert rest.browse_revision == first.browse_revision
        assert len(first.items) + len(rest.items) == 2

    def test_continues_an_extent_filtered_page_after_a_measurement(
        self, browse_database
    ):
        engine, user_id, model_id = browse_database
        query = BrowseQuery(limit=1, extent_x=ModelDimensionRange(max_mm=20))
        with Session(engine) as reader:
            second = build_model(reader, "Second").id
            files = {model_id: _measure(reader, model_id, 10)}
            files[second] = _measure(reader, second, 10)
            user = reader.get_one(User, user_id)
            first = page_items(reader, user, query)
            assert first.geometry_revision == revision(reader).geometry_revision
            [(_, shown)] = [entry(item) for item in first.items]

            _remeasure(engine, files[shown], 50)
            rest = page_items(
                reader, user, query.model_copy(update={"cursor": first.next_cursor})
            )

        # The page reports the measurement so the probe refreshes the view;
        # the continuation itself still reads after the last card shown.
        assert rest.geometry_revision != first.geometry_revision
        assert [entry(item) for item in rest.items] == [
            ("model", ({model_id, second} - {shown}).pop())
        ]

    def test_arrival_read_carries_a_measured_extent(self, browse_database):
        from app.modules.library.model_views.browse import thumbnail_items

        engine, user_id, model_id = browse_database
        with Session(engine) as reader:
            unmeasured = build_model(reader, "Unmeasured").id
            _measure(reader, model_id, 12.5)
            user = reader.get_one(User, user_id)

            arrivals = thumbnail_items(reader, user, [model_id, unmeasured])

        extents = {item.model_id: item.bounding_box for item in arrivals.items}
        assert extents == {
            model_id: ModelBoundingBoxRead(x_mm=12.5, y_mm=12.5, z_mm=12.5),
            unmeasured: None,
        }


class _NameSearch:
    """Ranks a model by whether its name contains the query."""

    def model_matches(self, session, query, allowed_model_ids):
        return (
            select(
                col(Model.id).label("model_id"),
                literal(1.0).label("score"),
            )
            .where(
                col(Model.id).in_(allowed_model_ids),
                func.lower(col(Model.name)).contains(query.lower()),
            )
            .subquery()
        )


@pytest.fixture
def name_search():
    previous = bind_content_search(_NameSearch())
    yield
    bind_content_search(previous)


def _sign(payload: bytes) -> str:
    data = base64.urlsafe_b64encode(payload).decode().rstrip("=")
    signature = hmac.new(
        settings.jwt_secret.encode(), data.encode(), hashlib.sha256
    ).hexdigest()
    return f"{data}.{signature}"


def _rename(engine, model_id: int, name: str) -> None:
    with Session(engine) as other:
        other.execute(
            text("UPDATE models SET name=:name WHERE id=:id"),
            {"id": model_id, "name": name},
        )
        other.commit()


class TestKeysetContinuation:
    """A continuation reads the rows after the last card shown.

    It stays valid while the catalog changes (a scan commits continuously), so
    a client can keep scrolling; only an access change or a corpus-relative
    order (search relevance) needs the list reloaded.
    """

    @pytest.mark.parametrize("sort", list(ModelSort), ids=lambda sort: sort.value)
    @pytest.mark.parametrize("limit", [1, 2])
    def test_walks_every_order_without_repeats_or_gaps(
        self, browse_database, sort, limit
    ):
        engine, user_id, _ = browse_database
        with Session(engine) as reader:
            build_ordered_library(reader)
            user = reader.get_one(User, user_id)
            whole = page_items(reader, user, BrowseQuery(sort=sort, limit=100))

            walked = walk(reader, user, BrowseQuery(sort=sort, limit=limit))

        assert walked == [entry(item) for item in whole.items]
        assert len(walked) == whole.total == 9

    def test_continues_across_catalog_writes_without_repeating_shown_rows(
        self, browse_database
    ):
        engine, user_id, original = browse_database
        query = BrowseQuery(sort=ModelSort.NAME_ASC, limit=2)
        with Session(engine) as reader:
            ids = {name: build_model(reader, name).id for name in ("B", "C", "D")}
            user = reader.get_one(User, user_id)
            first = page_items(reader, user, query)
            assert [item.model.name for item in first.items] == ["B", "C"]

            # Arrivals above the position wait for the next refresh; arrivals
            # after it and renames past it appear as the list is scrolled.
            with Session(engine) as scanner:
                build_model(scanner, "A")
                build_model(scanner, "Ca")
            _rename(engine, ids["B"], "Zed")
            rest = walk(
                reader, user, query.model_copy(update={"cursor": first.next_cursor})
            )

            assert revision(reader).browse_revision != first.browse_revision
            names = {
                row.id: row.name
                for row in reader.execute(text("SELECT id, name FROM models"))
            }
        assert [names[model_id] for _, model_id in rest] == [
            "Ca",
            "D",
            "Original",
            "Zed",
        ]
        assert ("model", ids["C"]) not in rest
        assert ("model", original) in rest

    def test_requires_refresh_after_an_access_change(self, browse_database):
        engine, user_id, _ = browse_database
        with Session(engine) as reader:
            build_model(reader, "Second")
            user = reader.get_one(User, user_id)
            first = page_items(reader, user, BrowseQuery(limit=1))
            with Session(engine) as admin:
                grant_collection_role(
                    admin, build_user(admin), build_collection(admin, "Shared")
                )

            with pytest.raises(OperationError, match="browse_refresh_required"):
                page_items(reader, user, BrowseQuery(limit=1, cursor=first.next_cursor))

    def test_requires_refresh_for_a_ranked_search_after_a_catalog_write(
        self, browse_database, name_search
    ):
        engine, user_id, original = browse_database
        ranked = BrowseQuery(q="bracket", sort=ModelSort.RELEVANCE, limit=1)
        named = ranked.model_copy(update={"sort": ModelSort.NAME_ASC})
        with Session(engine) as reader:
            build_model(reader, "Bracket left")
            build_model(reader, "Bracket right")
            user = reader.get_one(User, user_id)
            relevance = page_items(reader, user, ranked)
            by_name = page_items(reader, user, named)
            assert relevance.next_cursor is not None

            # Rank is relative to the whole corpus, so any catalog write can
            # reorder the rows already shown.
            _rename(engine, original, "Changed")

            with pytest.raises(OperationError, match="browse_refresh_required"):
                page_items(
                    reader,
                    user,
                    ranked.model_copy(update={"cursor": relevance.next_cursor}),
                )
            rest = page_items(
                reader, user, named.model_copy(update={"cursor": by_name.next_cursor})
            )
        assert [item.model.name for item in rest.items] == ["Bracket right"]

    def test_requires_refresh_for_an_offset_cursor_from_an_earlier_release(
        self, browse_database
    ):
        engine, user_id, _ = browse_database
        legacy = _sign(b'{"version":1,"key":"k","offset":40,"total":90}')
        with Session(engine) as reader:
            user = reader.get_one(User, user_id)
            with pytest.raises(OperationError, match="browse_refresh_required"):
                page_items(reader, user, BrowseQuery(limit=1, cursor=legacy))

    @pytest.mark.parametrize(
        "token",
        [
            pytest.param(b'{"version":1,"key":"k"}', id="unsigned-legacy"),
            pytest.param(None, id="foreign-signature"),
        ],
    )
    def test_rejects_a_cursor_this_server_did_not_sign(self, browse_database, token):
        engine, user_id, _ = browse_database
        with Session(engine) as reader:
            build_model(reader, "Second")
            user = reader.get_one(User, user_id)
            issued = page_items(reader, user, BrowseQuery(limit=1)).next_cursor
            assert issued is not None
            data, _signature = issued.split(".")
            forged = (
                f"{data}.{'0' * 64}"
                if token is None
                else base64.urlsafe_b64encode(token).decode().rstrip("=") + ".x"
            )
            with pytest.raises(OperationError, match="browse_cursor_invalid"):
                page_items(reader, user, BrowseQuery(limit=1, cursor=forged))
