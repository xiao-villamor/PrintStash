"""Mixed order, revisions and atomic edit claims hold against real PostgreSQL."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Barrier

import pytest
from sqlalchemy import event, text
from sqlmodel import Session, create_engine

from alembic import command
from app.core.errors import OperationError
from app.db.content_search import bind_content_search
from app.db.migrate import _alembic_config, run_migrations
from app.db.models import CollectionRole, FileType, Model, PrintJobState, User
from app.db.url import normalize_database_url
from app.modules.library import multipart_models
from app.modules.library.edit_preconditions import EditPrecondition, claim
from app.modules.library.model_views import browse_entries, extensions
from app.modules.library.model_views.browse import (
    page_items,
    revision,
    selection_items,
)
from app.modules.library.model_views.card_revisions import card_revisions
from app.schemas.library_browse import BrowseQuery, BrowseSelectionQuery
from app.schemas.models import ModelSort
from app.schemas.multipart_models import MultipartChoiceWrite, MultipartPartWrite
from tests._browse_orders import (
    PART_FILTERS,
    PLAIN_FILTERS,
    build_ordered_library,
    build_part_choices,
    build_plain_models,
    build_shared_library,
    entry,
    walk,
)
from tests._browse_selections import (
    READER_VIEWS,
    VIEWS,
    NamedAlike,
    NameSearch,
    browsed,
    build_filtered_library,
    selected,
)
from tests.containers import fresh_postgres_database
from tests.factories import (
    build_collection,
    build_file,
    build_geometry_fingerprint,
    build_model,
    build_model_cover,
    build_multipart_model,
    build_multipart_part,
    build_print_job,
    build_similarity_candidate,
    build_similarity_observation,
    build_tag,
    build_user,
    grant_collection_role,
    tag_model,
)
from tests.factories.manufacturing import build_multipart_model_choice


@pytest.fixture
def pg_library() -> Iterator:
    url = fresh_postgres_database("library_browse")
    run_migrations(url)
    engine = create_engine(normalize_database_url(url))
    try:
        yield engine
    finally:
        engine.dispose()


class TestLibraryBrowse:
    def test_projects_the_chosen_cover_without_changing_automatic_selection(
        self, pg_library
    ):
        with Session(pg_library) as session:
            user = build_user(session, superuser=True)
            model = build_model(session, "Chosen cover")
            cover = build_model_cover(session, model)
            session.expire_all()

            page = page_items(session, user, BrowseQuery(limit=10))

            assert page.items[0].kind == "model"
            assert (
                page.items[0].model.thumbnail_url
                == f"/api/v1/models/{model.id}/cover/content?v={cover.filename}&size=thumbnail"
            )
            assert session.get(Model, model.id).thumbnail_file_id is None

    def test_excludes_trashed_candidates_before_pagination(self, pg_library):
        with Session(pg_library) as session:
            user = build_user(session, superuser=True)
            discarded = build_collection(session, "Discarded", trashed=True)
            build_model(session, "0 Trashed", trashed=True)
            build_model(session, "0 In discarded folder", collection=discarded)
            build_multipart_model(session, "0 Discarded set", collection=discarded)
            model = build_model(session, "A Live")
            group = build_multipart_model(session, "B Live set")

            first = page_items(session, user, BrowseQuery(sort="name-asc", limit=1))

            assert first.total == 2
            assert len(first.items) == 1
            assert first.items[0].kind == "model"
            assert first.items[0].model.id == model.id
            assert first.next_cursor is not None
            second = page_items(
                session,
                user,
                BrowseQuery(sort="name-asc", limit=1, cursor=first.next_cursor),
            )
            assert second.total == 2
            assert len(second.items) == 1
            assert second.items[0].kind == "multipart"
            assert second.items[0].multipart.id == group.id
            assert second.next_cursor is None

    @pytest.mark.parametrize(
        "sort", ["name-asc", "name-desc"], ids=["ascending", "descending"]
    )
    def test_pages_equal_names_by_kind_then_identity(self, pg_library, sort):
        with Session(pg_library) as session:
            user = build_user(session, superuser=True)
            first = build_model(session, "Same")
            second = build_model(session, "SAME")
            group = build_multipart_model(session, "same")
            expected = [
                ("model", first.id),
                ("model", second.id),
                ("multipart", group.id),
            ]
            actual = []
            cursor = None
            for _ in expected:
                page = page_items(
                    session, user, BrowseQuery(sort=sort, limit=1, cursor=cursor)
                )
                assert len(page.items) == 1
                entry = page.items[0]
                actual.append(
                    (
                        entry.kind,
                        entry.model.id if entry.kind == "model" else entry.multipart.id,
                    )
                )
                cursor = page.next_cursor
            assert actual == expected
            assert cursor is None

    @pytest.mark.parametrize(
        "sort",
        ["success-desc", "printed-desc", "duration-asc", "filament-asc", "cost-asc"],
        ids=["success", "printed", "duration", "filament", "cost"],
    )
    def test_places_missing_metrics_after_measured_models(self, pg_library, sort):
        with Session(pg_library) as session:
            user = build_user(session, superuser=True)
            model = build_model(session, "Measured")
            artifact = build_file(
                session,
                model,
                file_type=FileType.GCODE,
                metadata={"estimated_time_s": 100, "filament_weight_g": 10},
            )
            build_print_job(
                session,
                artifact,
                state=PrintJobState.COMPLETED,
                actual_duration_s=100,
                finished_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                cost=5,
            )
            group = build_multipart_model(session, "No metric")
            first = page_items(session, user, BrowseQuery(sort=sort, limit=1))
            assert first.items[0].kind == "model"
            assert first.items[0].model.id == model.id
            assert first.next_cursor is not None
            second = page_items(
                session, user, BrowseQuery(sort=sort, limit=1, cursor=first.next_cursor)
            )
            assert second.items[0].kind == "multipart"
            assert second.items[0].multipart.id == group.id
            assert second.next_cursor is None

    def test_filters_readable_members_before_pagination(self, pg_library):
        with Session(pg_library) as session:
            admin = build_user(session, superuser=True)
            viewer = build_user(session, superuser=False)
            visible = build_collection(session, "Visible")
            private = build_collection(session, "Private")
            grant_collection_role(session, viewer, visible, CollectionRole.VIEW)
            hidden = build_model(session, "0 Hidden", collection=private)
            permitted = build_model(session, "1 Visible", collection=visible)
            build_file(session, hidden, file_type=FileType.STL)
            build_file(session, permitted, file_type=FileType.STL)
            hidden_match = build_multipart_model(
                session, "0 Hidden member", collection=visible
            )
            valid_match = build_multipart_model(
                session, "2 Visible member", collection=visible
            )
            for group, model in [(hidden_match, hidden), (valid_match, permitted)]:
                multipart_models.replace_parts(
                    session,
                    admin,
                    group,
                    [
                        MultipartPartWrite(
                            name="Body",
                            choices=[MultipartChoiceWrite(model_id=model.id)],
                        )
                    ],
                )
            first = page_items(
                session,
                viewer,
                BrowseQuery(file_type=["stl"], sort="name-asc", limit=1),
            )
            assert first.total == 2
            assert first.items[0].kind == "model"
            assert first.items[0].model.id == permitted.id
            assert first.next_cursor is not None
            second = page_items(
                session,
                viewer,
                BrowseQuery(
                    file_type=["stl"],
                    sort="name-asc",
                    limit=1,
                    cursor=first.next_cursor,
                ),
            )
            assert second.total == 2
            assert second.items[0].kind == "multipart"
            assert second.items[0].multipart.id == valid_match.id
            assert second.next_cursor is None

    @pytest.mark.parametrize(
        ("similar", "expected"),
        [
            (True, ["First twin", "Second twin", "Set of twins"]),
            (False, ["Alone"]),
        ],
        ids=["similar", "distinct"],
    )
    def test_filters_by_an_open_similar_pair(
        self, pg_library, bound_similarity, similar, expected
    ):
        with Session(pg_library) as session:
            user = build_user(session, superuser=True)
            build_model(session, "Alone")
            twins = [
                build_model(session, f"{name} twin") for name in ("First", "Second")
            ]
            prints = [
                build_geometry_fingerprint(
                    session, build_file(session, twin), state="ready"
                )
                for twin in twins
            ]
            candidate = build_similarity_candidate(session, *twins)
            build_similarity_observation(session, candidate, *prints)
            group = build_multipart_model(session, "Set of twins")
            build_multipart_model_choice(
                session, build_multipart_part(session, group), twins[0]
            )

            page = page_items(
                session,
                user,
                BrowseQuery(has_similar_candidates=similar, sort="name-asc", limit=10),
            )

        names = [
            item.model.name if item.kind == "model" else item.multipart.name
            for item in page.items
        ]
        assert names == expected

    @pytest.mark.parametrize(
        "sort, names",
        [
            ("date-asc", ["Old", "Middle", "New"]),
            ("date-desc", ["New", "Middle", "Old"]),
        ],
        ids=["ascending", "descending"],
    )
    def test_pages_mixed_dates_in_global_order(self, pg_library, sort, names):
        with Session(pg_library) as session:
            user = build_user(session, superuser=True)
            build_model(session, "Old", updated_at=datetime(2025, 1, 1))
            build_multipart_model(session, "Middle", updated_at=datetime(2025, 6, 1))
            build_model(session, "New", updated_at=datetime(2026, 1, 1))
            actual = []
            cursor = None
            for _ in names:
                page = page_items(
                    session, user, BrowseQuery(sort=sort, limit=1, cursor=cursor)
                )
                assert len(page.items) == 1
                entry = page.items[0]
                actual.append(
                    entry.model.name if entry.kind == "model" else entry.multipart.name
                )
                cursor = page.next_cursor
            assert actual == names
            assert cursor is None

    def test_preserves_unicode_name_order(self, pg_library):
        with Session(pg_library) as session:
            user = build_user(session, superuser=True)
            build_model(session, "Éclair")
            build_model(session, "éclair")
            build_multipart_model(session, "Zebra")

            page = page_items(session, user, BrowseQuery(sort="name-asc"))

            assert [
                row.model.name if row.kind == "model" else row.multipart.name
                for row in page.items
            ] == ["Zebra", "Éclair", "éclair"]

    @pytest.mark.parametrize("sort", list(ModelSort), ids=lambda sort: sort.value)
    def test_walks_every_order_without_repeats_or_gaps(self, pg_library, sort):
        with Session(pg_library) as session:
            user = build_user(session, superuser=True)
            build_ordered_library(session)
            whole = page_items(session, user, BrowseQuery(sort=sort, limit=100))

            walked = walk(session, user, BrowseQuery(sort=sort, limit=1))

            assert walked == [entry(item) for item in whole.items]
            assert len(walked) == whole.total == 8

    @pytest.mark.parametrize("sorted_matches", [0, 1_000], ids=["met", "collected"])
    @pytest.mark.parametrize("sort", list(ModelSort), ids=lambda sort: sort.value)
    def test_walks_a_granted_folder_without_gaps(
        self, pg_library, monkeypatch, sort, sorted_matches
    ):
        monkeypatch.setattr(browse_entries, "SORTED_MATCHES", sorted_matches)
        with Session(pg_library) as session:
            reader = build_shared_library(session)
            whole = page_items(session, reader, BrowseQuery(sort=sort, limit=100))

            walked = walk(session, reader, BrowseQuery(sort=sort, limit=1))

            assert walked == [entry(item) for item in whole.items]
            assert len(walked) == whole.total == 8

    @pytest.mark.parametrize("sorted_matches", [0, 1_000], ids=["met", "collected"])
    @pytest.mark.parametrize("filters", PLAIN_FILTERS.values(), ids=PLAIN_FILTERS)
    def test_a_filter_keeps_the_newest_first(
        self, pg_library, monkeypatch, filters, sorted_matches
    ):
        monkeypatch.setattr(browse_entries, "SORTED_MATCHES", sorted_matches)
        with Session(pg_library) as session:
            user = build_user(session, superuser=True)
            matching = build_plain_models(session)

            walked = walk(session, user, BrowseQuery(limit=1, **filters))

            assert walked == matching

    @pytest.mark.parametrize("filters", PART_FILTERS.values(), ids=PART_FILTERS)
    def test_a_set_is_shown_for_a_matching_part(self, pg_library, filters):
        with Session(pg_library) as session:
            user = build_user(session, superuser=True)
            shown = build_part_choices(session)

            page = page_items(session, user, BrowseQuery(view="multipart", **filters))

            assert [entry(item) for item in page.items] == [shown]
            assert page.total == 1

    @pytest.mark.parametrize("direct", [True, False], ids=["direct", "subtree"])
    @pytest.mark.parametrize("sort", [ModelSort.DATE_DESC, ModelSort.NAME_ASC])
    @pytest.mark.parametrize("sorted_matches", [0, 1_000], ids=["met", "collected"])
    def test_one_folder_holds_its_live_cards(
        self, pg_library, monkeypatch, direct, sort, sorted_matches
    ):
        monkeypatch.setattr(browse_entries, "SORTED_MATCHES", sorted_matches)
        with Session(pg_library) as session:
            user = build_user(session, superuser=True)
            folder = build_collection(session, "Shared")
            below = build_collection(session, "Below", parent=folder)
            gone = build_collection(session, "Gone", parent=folder, trashed=True)
            held = build_model(session, collection=folder)
            nested = build_model(session, collection=below)
            build_model(session, collection=gone)
            build_multipart_model(session, collection=gone)

            page = page_items(
                session,
                user,
                BrowseQuery(collection="shared", direct=direct, sort=sort),
            )

            shown = [held] if direct else [nested, held]
            assert {entry(item) for item in page.items} == {
                ("model", model.id) for model in shown
            }
            assert page.total == len(shown)

    def test_continues_after_committed_write(self, pg_library):
        with Session(pg_library) as session:
            user = build_user(session, superuser=True)
            shown = build_model(session, "B")
            rest = build_model(session, "C")
            page = page_items(session, user, BrowseQuery(sort="name-asc", limit=1))
            session.execute(
                text("UPDATE models SET name='D' WHERE id=:id"), {"id": shown.id}
            )
            session.commit()

            continued = page_items(
                session,
                user,
                BrowseQuery(sort="name-asc", limit=1, cursor=page.next_cursor),
            )

            assert [entry(item) for item in continued.items] == [("model", rest.id)]
            assert continued.browse_revision != page.browse_revision

    def test_measurements_bind_only_an_extent_filtered_view(self, pg_library):
        from app.modules.library.model_views.browse import revision
        from app.schemas.models import ModelDimensionRange
        from tests.factories import build_metadata

        with Session(pg_library) as session:
            user = build_user(session, superuser=True)
            files = []
            for name in ("First", "Second"):
                file = build_file(
                    session, build_model(session, name), file_type=FileType.STL
                )
                build_metadata(session, file, bbox_x_mm=10, bbox_y_mm=10, bbox_z_mm=10)
                files.append(file.id)
            session.commit()
            filtered = BrowseQuery(limit=1, extent_x=ModelDimensionRange(max_mm=20))
            before = revision(session)
            plain = page_items(session, user, BrowseQuery(limit=1))
            extent = page_items(session, user, filtered)

            session.execute(
                text("UPDATE metadata SET bbox_x_mm=15 WHERE file_id=:id"),
                {"id": files[0]},
            )
            session.commit()

            after = revision(session)
            assert after.browse_revision == before.browse_revision
            assert after.geometry_revision != before.geometry_revision
            page_items(session, user, BrowseQuery(limit=1, cursor=plain.next_cursor))
            continued = page_items(
                session,
                user,
                filtered.model_copy(update={"cursor": extent.next_cursor}),
            )
            assert plain.geometry_revision is None
            assert continued.geometry_revision == after.geometry_revision
            assert extent.geometry_revision == before.geometry_revision
            session.execute(
                text("UPDATE metadata SET material_type='PLA' WHERE file_id=:id"),
                {"id": files[0]},
            )
            session.commit()
            assert revision(session).browse_revision != after.browse_revision

    def test_serves_the_snapshot_a_catalog_commit_races(self, pg_library):
        # A scan commits dozens of times a second. The page reads one
        # repeatable-read snapshot, so a commit during it neither mixes states
        # nor rejects the read: the page is the state of the revision it names.
        from sqlalchemy import event

        with Session(pg_library) as reader:
            user = build_user(reader, superuser=True)
            model = build_model(reader, "Original")
            model_id = model.id
            before = revision(reader).browse_revision
            race = {"committed": False}

            def writer(_conn, _cursor, statement, _parameters, _context, _many):
                if "browse_entries" in statement and not race["committed"]:
                    race["committed"] = True
                    with Session(pg_library) as other:
                        other.execute(
                            text("UPDATE models SET name='During read' WHERE id=:id"),
                            {"id": model_id},
                        )
                        other.commit()

            event.listen(pg_library, "after_cursor_execute", writer)
            try:
                page = page_items(reader, user, BrowseQuery())
            finally:
                event.remove(pg_library, "after_cursor_execute", writer)

        assert race["committed"] is True
        assert [item.model.name for item in page.items] == ["Original"]
        assert page.browse_revision == before

    def test_rejects_access_revoked_during_page_read(self, pg_library):
        from sqlalchemy import event

        from app.db.models import CollectionPermission

        with Session(pg_library) as reader:
            folder = build_collection(reader, "Shared")
            member = build_user(reader)
            build_model(reader, "Shared part", collection=folder)
            grant_collection_role(reader, member, folder)
            race = {"committed": False}

            def writer(_conn, _cursor, statement, _parameters, _context, _many):
                if "browse_entries" in statement and not race["committed"]:
                    race["committed"] = True
                    with Session(pg_library) as other:
                        other.execute(
                            text(
                                f"DELETE FROM {CollectionPermission.__tablename__} "
                                "WHERE user_id=:id"
                            ),
                            {"id": member.id},
                        )
                        other.commit()

            event.listen(pg_library, "after_cursor_execute", writer)
            try:
                with pytest.raises(OperationError, match="browse_refresh_required"):
                    page_items(reader, member, BrowseQuery())
            finally:
                event.remove(pg_library, "after_cursor_execute", writer)
        assert race["committed"] is True

    @pytest.mark.parametrize(
        "kind, entity, factory",
        [
            ("model", "Model", "build_model"),
            ("multipart", "MultipartModel", "build_multipart_model"),
            ("document", "Document", "build_document"),
        ],
        ids=["model", "multipart", "document"],
    )
    def test_permits_only_one_atomic_editor(self, pg_library, kind, entity, factory):
        from app.db import models
        from tests import factories

        entity = getattr(models, entity)
        factory = getattr(factories, factory)
        with Session(pg_library) as session:
            user = build_user(session, superuser=True)
            model = factory(session)
            user_id, model_id = user.id, model.id
            epoch = model.edit_epoch
        start = Barrier(2)

        def editor(name):
            with Session(pg_library) as session:
                user = session.get(User, user_id)
                row = session.get(entity, model_id)
                start.wait(timeout=10)
                try:
                    claim(
                        session,
                        user,
                        row,
                        EditPrecondition(
                            if_match=f'"{kind}-{model_id}-e{epoch}-v1"',
                            contract="conditional-v1",
                        ),
                    )
                    row.name = name
                    session.add(row)
                    session.commit()
                    return "saved"
                except OperationError as exc:
                    session.rollback()
                    return exc.detail

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(editor, "First")
            second = executor.submit(editor, "Second")
            results = [first.result(timeout=20), second.result(timeout=20)]

        assert sorted(results) == ["edit_conflict", "saved"]

    def test_rejects_revoked_actor(self, pg_library):
        with Session(pg_library) as setup:
            user = build_user(setup, superuser=True)
            model = build_model(setup)
            user_id, model_id = user.id, model.id
            epoch = model.edit_epoch
        with Session(pg_library) as session:
            actor = session.get(User, user_id)
            model = session.get(Model, model_id)
            with Session(pg_library) as other:
                revoked = other.get(User, user_id)
                revoked.is_active = False
                other.add(revoked)
                other.commit()

            with pytest.raises(OperationError, match="collection_permission_denied"):
                claim(
                    session,
                    actor,
                    model,
                    EditPrecondition(if_match=f'"model-{model_id}-e{epoch}-v1"'),
                )
            session.rollback()

        with Session(pg_library) as session:
            assert session.get(Model, model_id).edit_version == 1

    def test_upgrades_existing_rows(self, pg_library):
        with Session(pg_library) as session:
            build_user(session, superuser=True)
            model = build_model(session, "Preserved")
            model_id = model.id
        config = _alembic_config(pg_library.url.render_as_string(hide_password=False))
        command.downgrade(config, "8298455ff341")

        command.upgrade(config, "head")

        with Session(pg_library) as session:
            model = session.get(Model, model_id)
            assert model.name == "Preserved"
            assert model.edit_version == 1
            before = session.execute(
                text("SELECT revision FROM library_revision WHERE id=1")
            ).scalar_one()
            session.execute(
                text("UPDATE models SET name='After upgrade' WHERE id=:id"),
                {"id": model_id},
            )
            session.commit()
            assert (
                session.execute(
                    text("SELECT revision FROM library_revision WHERE id=1")
                ).scalar_one()
                > before
            )
            session.refresh(model)
            assert model.edit_version > 1

    def test_creating_a_collection_keeps_access(self, pg_library):
        from app.modules.library.model_views.browse import revision
        from tests.factories import build_collection

        with Session(pg_library) as session:
            root = build_collection(session, "Pg Root")
            before = revision(session)
            build_collection(session, "Pg Child", parent=root)

            assert revision(session).authorization_revision == (
                before.authorization_revision
            )

    def test_disabling_a_user_advances_access(self, pg_library):
        from sqlalchemy import text

        from app.modules.library.model_views.browse import revision

        with Session(pg_library) as session:
            user = build_user(session)
            before = revision(session)
            session.execute(
                text("UPDATE users SET is_active=false WHERE id=:id"), {"id": user.id}
            )
            session.commit()

            assert revision(session).authorization_revision != (
                before.authorization_revision
            )

    def test_detects_authorization_write(self, pg_library):
        from app.modules.library.model_views.browse import revision
        from tests.factories import build_collection, grant_collection_role

        with Session(pg_library) as session:
            folder = build_collection(session, "Inherited Root")
            user = build_user(session)
            before = revision(session)
            grant_collection_role(session, user, folder, CollectionRole.VIEW)

            checked = revision(session)

            assert checked.authorization_revision != before.authorization_revision
            assert checked.browse_revision != before.browse_revision

    def test_keeps_revision_in_writer_transaction(self, pg_library):
        from app.modules.library.model_views.browse import revision

        with Session(pg_library) as session:
            build_user(session, superuser=True)
            model = build_model(session)
            before = revision(session)
            session.execute(
                text("UPDATE models SET name='Rolled back' WHERE id=:id"),
                {"id": model.id},
            )
            session.rollback()

            checked = revision(session)

            assert checked == before


class TestBrowseThumbnails:
    def test_projects_only_visible_models_in_requested_order(self, pg_library):
        from app.modules.library.model_views.browse import revision, thumbnail_items
        from tests.factories import build_collection, grant_collection_role

        with Session(pg_library) as session:
            folder = build_collection(session, "Allowed")
            private = build_collection(session, "Private")
            user = build_user(session)
            first = build_model(session, collection=folder)
            second = build_model(session, collection=folder, thumbnail_path="123.png")
            hidden = build_model(session, collection=private)
            grant_collection_role(session, user, folder, CollectionRole.VIEW)
            result = thumbnail_items(
                session, user, [second.id, hidden.id, first.id, second.id]
            )
            assert [(item.model_id, item.thumbnail_url) for item in result.items] == [
                (second.id, "/api/v1/files/123/thumbnail"),
                (first.id, None),
            ]
            assert (
                result.authorization_revision
                == revision(session).authorization_revision
            )

    def test_projects_each_cover_from_its_own_model(self, pg_library):
        import json

        from app.db.models import DerivativeKind
        from app.modules.library.model_views.browse import thumbnail_items
        from tests.factories import build_derivative

        with Session(pg_library) as session:
            user = build_user(session, superuser=True)
            chosen = build_model(session, "Chosen")
            build_model_cover(session, chosen, filename="it's \u00e9.webp")
            meshless = build_model(session, "Meshless")
            archive = build_file(
                session,
                meshless,
                file_type=FileType.THREE_MF,
                filename="plate.gcode.3mf",
            )
            build_derivative(
                session,
                archive,
                DerivativeKind.METADATA,
                output_json=json.dumps(
                    {
                        "geometry": "gcode_only",
                        "source_sha256": archive.sha256,
                        "archive_images": [
                            {
                                "member": "Metadata/plate_1.png",
                                "plate": 1,
                                "media_type": "image/png",
                            }
                        ],
                    }
                ),
            )
            legacy = build_model(session, "Legacy", thumbnail_path="123.png")

            result = thumbnail_items(session, user, [chosen.id, meshless.id, legacy.id])

            previews = {item.model_id: item.previews for item in result.items}
            assert [
                previews[model.id].cover_image_kind
                for model in (chosen, meshless, legacy)
            ] == [
                "photo",
                None,
                "render",
            ]
            assert [image.plate for image in previews[meshless.id].archive_images] == [
                1
            ]
            assert previews[chosen.id].archive_images == []

    def test_rejects_permission_revocation_during_projection(self, pg_library):
        from sqlalchemy import event

        from app.modules.library.model_views.browse import thumbnail_items
        from tests.factories import build_collection, grant_collection_role

        with Session(pg_library) as reader:
            folder = build_collection(reader, "Allowed")
            user = build_user(reader)
            model = build_model(reader, collection=folder)
            grant_collection_role(reader, user, folder, CollectionRole.VIEW)
            model_id, user_id = model.id, user.id
            race = {"committed": False}

            def revoke(_conn, _cursor, statement, _parameters, _context, _many):
                if "FROM models" in statement and not race["committed"]:
                    race["committed"] = True
                    with Session(pg_library) as writer:
                        writer.execute(
                            text(
                                "DELETE FROM collection_permissions WHERE user_id=:id"
                            ),
                            {"id": user_id},
                        )
                        writer.commit()

            event.listen(reader.connection(), "after_cursor_execute", revoke)
            with pytest.raises(OperationError, match="browse_refresh_required"):
                thumbnail_items(reader, user, [model_id])
            assert race["committed"] is True


class TestBrowseCardRevisions:
    def test_groups_the_outcomes_of_each_shown_revision(self, pg_library):
        with Session(pg_library) as session:
            user = build_user(session, superuser=True)
            first, second = build_model(session), build_model(session)
            shown = build_file(session, first, filename="a.gcode", recommended=True)
            build_file(session, first, filename="b.gcode")
            other = build_file(session, second, filename="c.gcode")
            for state, name in (
                (PrintJobState.COMPLETED, "Workshop"),
                (PrintJobState.COMPLETED, "Workshop"),
                (PrintJobState.FAILED, ""),
            ):
                build_print_job(session, shown, state=state, printer_name=name)

            result = card_revisions(session, user, [second.id, first.id])

            assert [
                (item.model_id, item.file_id, item.revision_number, item.is_recommended)
                for item in result.items
            ] == [(second.id, other.id, 1, False), (first.id, shown.id, 1, True)]
            assert result.items[0].outcomes == []
            assert {
                (row.state, row.printer_name, row.count)
                for row in result.items[1].outcomes or []
            } == {
                (PrintJobState.COMPLETED, "Workshop", 2),
                (PrintJobState.FAILED, "Unknown printer", 1),
            }

    def test_rejects_permission_revocation_during_projection(self, pg_library):
        with Session(pg_library) as reader:
            folder = build_collection(reader, "Allowed")
            user = build_user(reader)
            model = build_model(reader, collection=folder)
            build_file(reader, model, filename="a.gcode")
            grant_collection_role(reader, user, folder, CollectionRole.VIEW)
            model_id, user_id = model.id, user.id
            race = {"committed": False}

            def revoke(_conn, _cursor, statement, _parameters, _context, _many):
                if "row_number()" in statement and not race["committed"]:
                    race["committed"] = True
                    with Session(pg_library) as writer:
                        writer.execute(
                            text(
                                "DELETE FROM collection_permissions WHERE user_id=:id"
                            ),
                            {"id": user_id},
                        )
                        writer.commit()

            event.listen(pg_library, "after_cursor_execute", revoke)
            try:
                with pytest.raises(OperationError, match="browse_refresh_required"):
                    card_revisions(reader, user, [model_id])
            finally:
                event.remove(pg_library, "after_cursor_execute", revoke)
            assert race["committed"] is True


class TestProvenanceSnapshot:
    def test_reads_versioned_source(self, pg_library):
        from app.modules.library.model_views.detail import provenance_detail
        from tests.factories.provenance import build_cover, build_provenance_source

        with Session(pg_library) as session:
            model = build_model(session)
            source = build_provenance_source(session, model)
            cover = build_cover(session, source)
            session.refresh(model)

            result = provenance_detail(session, model.id)

            assert result.edit_version == model.edit_version
            assert [entry.id for entry in result.sources] == [source.id]
            assert result.sources[0].cover is not None
            assert result.sources[0].cover.id == cover.id

    def test_rejects_concurrent_edit_during_composition(self, pg_library):
        from sqlalchemy import event

        from app.modules.library.model_views.detail import provenance_detail
        from tests.factories.provenance import build_provenance_source

        with Session(pg_library) as setup:
            model = build_model(setup)
            build_provenance_source(setup, model)
            model_id = model.id
        changed = False
        with Session(pg_library) as reader:
            connection = reader.connection()

            def write_during_read(_conn, _cursor, statement, _params, _context, _many):
                nonlocal changed
                if not changed and "FROM model_provenance_sources" in statement:
                    changed = True
                    with Session(pg_library) as writer:
                        writer.execute(
                            text(
                                "UPDATE models SET name='Concurrent title' WHERE id=:id"
                            ),
                            {"id": model_id},
                        )
                        writer.commit()

            event.listen(connection, "after_cursor_execute", write_during_read)
            try:
                with pytest.raises(OperationError, match="edit_snapshot_changed"):
                    provenance_detail(reader, model_id)
            finally:
                event.remove(connection, "after_cursor_execute", write_during_read)
            assert changed


class TestPrinterTelemetry:
    """Printer, print-progress and sign-in telemetry leave the browse revision."""

    @staticmethod
    def _browse_revision(session: Session) -> str:
        session.commit()
        return revision(session).browse_revision

    @pytest.fixture
    def job(self, pg_library):
        from tests.factories import build_printer

        with Session(pg_library) as session:
            printer = build_printer(session)
            file = build_file(session, build_model(session), file_type=FileType.GCODE)
            job = build_print_job(session, file, printer=printer)
            return job.id, printer.id

    @pytest.mark.parametrize(
        ("table", "assignment"),
        [
            ("printers", "status='OFFLINE', last_seen_at=now(), last_error='lost'"),
            ("print_jobs", "progress=0.5, external_current_layer=12"),
            ("print_jobs", "filament_used_g=3.1, energy_kwh=0.2, updated_at=now()"),
        ],
        ids=["heartbeat", "progress", "running-material"],
    )
    def test_telemetry_advances_nothing(self, pg_library, job, table, assignment):
        job_id, printer_id = job
        row = printer_id if table == "printers" else job_id
        with Session(pg_library) as session:
            before = self._browse_revision(session)
            session.execute(
                text(f"UPDATE {table} SET {assignment} WHERE id=:id"), {"id": row}
            )

            assert self._browse_revision(session) == before

    def test_a_signin_advances_nothing(self, pg_library):
        with Session(pg_library) as session:
            user = build_user(session)
            before = self._browse_revision(session)
            session.execute(
                text("UPDATE users SET updated_at=now() WHERE id=:id"), {"id": user.id}
            )

            assert self._browse_revision(session) == before

    @pytest.mark.parametrize(
        ("table", "assignment"),
        [
            ("printers", "name='Renamed', last_seen_at=now()"),
            ("print_jobs", "state='COMPLETED', finished_at=now()"),
            ("print_jobs", "deleted_at=now()"),
            # json has no equality operator; the trigger compares its text.
            ("print_jobs", """production_rates='{"machine_hour": 2}'::json"""),
        ],
        ids=["rename-with-heartbeat", "outcome", "trash", "json-rates"],
    )
    def test_a_listed_fact_advances_the_revision(
        self, pg_library, job, table, assignment
    ):
        job_id, printer_id = job
        row = printer_id if table == "printers" else job_id
        with Session(pg_library) as session:
            before = self._browse_revision(session)
            session.execute(
                text(f"UPDATE {table} SET {assignment} WHERE id=:id"), {"id": row}
            )

            assert self._browse_revision(session) != before

    @pytest.mark.parametrize("action", ["insert", "delete"])
    def test_a_job_appearing_or_leaving_advances_the_revision(
        self, pg_library, job, action
    ):
        job_id, _ = job
        with Session(pg_library) as session:
            before = self._browse_revision(session)
            if action == "insert":
                file = build_file(
                    session, build_model(session), file_type=FileType.GCODE
                )
                build_print_job(session, file)
            else:
                session.execute(
                    text("DELETE FROM print_jobs WHERE id=:id"), {"id": job_id}
                )

            assert self._browse_revision(session) != before

    def test_downgrade_restores_the_v1_triggers(self, pg_library, job):
        from app.db import library_browse_v6

        _, printer_id = job
        heartbeat = text("UPDATE printers SET last_seen_at=now() WHERE id=:id")
        with Session(pg_library) as session:
            library_browse_v6.uninstall(session.connection())
            assert not library_browse_v6.installed(session.connection())
            before = self._browse_revision(session)
            session.execute(heartbeat, {"id": printer_id})
            assert self._browse_revision(session) != before

            library_browse_v6.install(session.connection())
            assert library_browse_v6.installed(session.connection())
            before = self._browse_revision(session)
            session.execute(heartbeat, {"id": printer_id})
            assert self._browse_revision(session) == before


class TestLibrarySelection:
    """One database serves every view: provisioning one per view is slow."""

    @pytest.fixture
    def bound_providers(self, monkeypatch):
        previous = bind_content_search(NameSearch())
        monkeypatch.setattr(extensions, "_annotations", NamedAlike())
        yield
        bind_content_search(previous)

    def test_answers_what_every_view_browses(self, pg_library, bound_providers):
        with Session(pg_library) as session:
            library = build_filtered_library(session)
            cases = [
                *((library.administrator, name, view) for name, view in VIEWS.items()),
                *((library.reader, name, view) for name, view in READER_VIEWS.items()),
            ]
            different = []
            for user, name, view in cases:
                listed, total = browsed(session, user, view)
                for limit in (1, 3, 10_000):
                    found, totals = selected(session, user, view, limit=limit)
                    if found != listed or set(totals) != {total}:
                        different.append((user.id, name, limit))

        assert different == []

    def test_requires_a_new_selection_after_an_access_change(self, pg_library):
        query = BrowseSelectionQuery(limit=1)
        with Session(pg_library) as session:
            user = build_user(session, superuser=True)
            build_model(session, "First")
            build_model(session, "Second")
            first = selection_items(session, user, query)
            grant_collection_role(
                session, build_user(session), build_collection(session, "Shared")
            )

            with pytest.raises(OperationError, match="browse_refresh_required"):
                selection_items(
                    session,
                    user,
                    query.model_copy(update={"cursor": first.next_cursor}),
                )

    def test_serves_the_snapshot_a_catalog_commit_races(self, pg_library):
        with Session(pg_library) as setup:
            user_id = build_user(setup, superuser=True).id
            model_id = build_model(setup, "Original").id
            tag_model(setup, setup.get_one(Model, model_id), build_tag(setup, "Kept"))
        with Session(pg_library) as reader:
            user = reader.get(User, user_id)
            race = {"committed": False}

            def writer(_conn, _cursor, statement, _parameters, _context, _many):
                if "selected_entries" in statement and not race["committed"]:
                    race["committed"] = True
                    with Session(pg_library) as other:
                        other.execute(
                            text("DELETE FROM model_tags WHERE model_id=:id"),
                            {"id": model_id},
                        )
                        other.commit()

            event.listen(pg_library, "after_cursor_execute", writer)
            try:
                page = selection_items(reader, user, BrowseSelectionQuery())
            finally:
                event.remove(pg_library, "after_cursor_execute", writer)

        assert race["committed"] is True
        assert [tag.name for tag in page.tags] == ["Kept"]
        assert page.models[0].tag_ids == [page.tags[0].id]
