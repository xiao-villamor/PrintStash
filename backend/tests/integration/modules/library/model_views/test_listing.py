"""Paginating the library and the trash without dropping or repeating a row.

Ties are the normal case here, not the corner: a batch ZIP import stamps every model with
the same `updated_at`, and a bulk trash shares one `deleted_at`. Sorting on that column
alone leaves the database free to order tied rows differently on each query, so page two
can repeat a row page one already showed and skip one it never did. The id tiebreaker is
what makes the order total, and these tests walk every page and check the set.

The cursor carries the sort and the filters it was issued under. Presenting it back with a
different sort would resume from a position that no longer means anything, so it is
rejected rather than honoured.

The test database seeds an `__external__` sentinel model, so assertions target the models
each test creates rather than an absolute row count.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlmodel import Session

import app.modules.library.model_views.listing as models_listing
import app.modules.library.model_views.pagination as models_pagination
import app.modules.library.model_views.trash as models_trash
from app.db.models import (
    CollectionRole,
    FileType,
    Metadata,
    Model,
    ModelStar,
    PrintJobState,
    User,
)
from app.modules.search.retrieval import search
from app.schemas.models import ModelFilters, ModelSort
from tests.factories import (
    build_file,
    build_model,
    build_print_job,
    build_user,
)


@pytest.fixture
def superuser(db_session: Session) -> User:
    user = build_user(db_session, "lister", superuser=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


def _make_models(db_session: Session, *, count: int, ts: datetime) -> list[int]:
    ids: list[int] = []
    for i in range(count):
        m = build_model(
            db_session,
            name=f"Model {i:02d}",
            slug=f"model-{i:02d}",
            hash=f"{i:064d}",
            updated_at=ts,
        )
        ids.append(m.id)
    return ids


def _paginate_ids(fn, page_size: int) -> list[int]:
    seen: list[int] = []
    offset = 0
    while True:
        page = fn(limit=page_size, offset=offset)
        if not page:
            break
        seen.extend(item.id for item in page)
        offset += page_size
    return seen


def _cursor_page_ids(
    db_session: Session,
    superuser: User,
    sort: ModelSort,
    *,
    page_size: int = 1,
) -> tuple[list[int], int]:
    ids: list[int] = []
    cursor: str | None = None
    total = 0
    while True:
        page = models_pagination.page_items(
            db_session,
            superuser,
            filters=ModelFilters(),
            sort=sort,
            cursor=cursor,
            limit=page_size,
        )
        ids.extend(row.id for row in page.items)
        total = page.total
        cursor = page.next_cursor
        if cursor is None:
            return ids, total


class TestListItems:
    def test_pagination_visits_every_model_once_when_timestamps_tie(
        self, db_session: Session, superuser: User
    ) -> None:
        tied = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        created = set(_make_models(db_session, count=25, ts=tied))

        seen = _paginate_ids(
            lambda limit, offset: models_listing.list_items(
                db_session, superuser, limit=limit, offset=offset
            ),
            page_size=10,
        )

        # No row appears twice across page boundaries...
        assert len(seen) == len(set(seen)), "a model was duplicated across pages"
        # ...and every model we created shows up exactly once.
        assert created <= set(seen)
        assert sum(1 for i in seen if i in created) == 25

    def test_ordering_is_deterministic_when_timestamps_tie(
        self, db_session: Session, superuser: User
    ) -> None:
        tied = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        created = set(_make_models(db_session, count=15, ts=tied))

        first = [
            m.id for m in models_listing.list_items(db_session, superuser, limit=100)
        ]
        second = [
            m.id for m in models_listing.list_items(db_session, superuser, limit=100)
        ]
        assert first == second, "ordering must be deterministic across calls"

        # Among the tied-timestamp models, order is strictly id-descending.
        mine = [i for i in first if i in created]
        assert mine == sorted(mine, reverse=True)

    def test_list_items_search_is_case_insensitive(
        self, db_session: Session, superuser: User
    ) -> None:
        m = build_model(
            db_session, name="Articulated Dragon", slug="dragon", hash="d" * 64
        )

        for query in ("dragon", "DRAGON", "Dragon", "drAGon"):
            found = {
                item.id
                for item in models_listing.list_items(db_session, superuser, q=query)
            }
            assert m.id in found, f"case-insensitive search failed for {query!r}"

        # A non-matching query must not return it.
        miss = {
            item.id
            for item in models_listing.list_items(db_session, superuser, q="griffin")
        }
        assert m.id not in miss

    def test_list_items_excludes_external_sentinel(
        self, db_session: Session, superuser: User
    ) -> None:
        """The seeded ``__external__`` sentinel model must never surface in the grid
        (regression: it leaked into the library browse after a container restart)."""
        from app.db.models import SENTINEL_MODEL_HASH

        _make_models(db_session, count=3, ts=datetime(2026, 1, 1, tzinfo=timezone.utc))

        items = models_listing.list_items(db_session, superuser, limit=100)
        assert all(it.slug != "__external__" for it in items)
        # And the sentinel row really does exist in the DB, so this is a filter, not
        # an absence.
        from sqlmodel import select

        assert (
            db_session.exec(
                select(Model).where(Model.hash == SENTINEL_MODEL_HASH)
            ).first()
            is not None
        )

    def test_list_items_includes_daily_workflow_print_outcomes(
        self, db_session: Session, superuser: User
    ) -> None:
        model = build_model(db_session, name="Outcome", slug="outcome", hash="o" * 64)
        artifact = build_file(
            db_session,
            model,
            path="outcome.gcode",
            filename="outcome.gcode",
            file_type=FileType.GCODE,
            size_bytes=10,
            sha256="f" * 64,
        )
        finished = datetime(2026, 2, 1, tzinfo=timezone.utc)
        build_print_job(
            db_session,
            artifact,
            remote_filename="outcome.gcode",
            state=PrintJobState.COMPLETED,
            actual_duration_s=120,
            cost=1.25,
            finished_at=finished,
        )
        build_print_job(
            db_session,
            artifact,
            remote_filename="outcome.gcode",
            state=PrintJobState.FAILED,
            actual_duration_s=60,
            cost=0.25,
            finished_at=finished,
        )

        item = next(
            row
            for row in models_listing.list_items(db_session, superuser, limit=100)
            if row.id == model.id
        )

        assert item.print_summary is not None
        assert item.print_summary.success_rate == 0.5
        assert item.print_summary.average_duration_s == 90
        assert item.print_summary.total_cost == 1.5
        assert item.print_summary.last_printed_at == finished

    @pytest.mark.parametrize("recommended", ["Fino", "Rápido"])
    def test_print_facts_come_from_the_recommended_revision(
        self, db_session: Session, superuser: User, recommended: str
    ) -> None:
        facts = {
            "Fino": (157, 0.12, "PLA"),
            "Rápido": (85, 0.24, "PETG"),
        }
        model = build_model(db_session, "Two speeds")
        for name, (seconds, layer, material) in facts.items():
            build_file(
                db_session,
                model,
                file_type=FileType.GCODE,
                recommended=name == recommended,
                metadata={
                    "estimated_time_s": seconds,
                    "layer_height_mm": layer,
                    "material_type": material,
                },
            )

        [item] = [
            row
            for row in models_listing.list_items(db_session, superuser, limit=100)
            if row.id == model.id
        ]

        assert item.print_summary is not None
        assert (
            item.print_summary.estimated_time_s,
            item.print_summary.layer_height_mm,
            item.print_summary.material_type,
        ) == facts[recommended]

    def test_print_facts_are_never_borrowed_from_another_revision(
        self, db_session: Session, superuser: User
    ) -> None:
        model = build_model(db_session, "Unread recommendation")
        build_file(
            db_session,
            model,
            file_type=FileType.GCODE,
            metadata={"material_type": "PLA"},
        )
        build_file(db_session, model, file_type=FileType.GCODE, recommended=True)

        [item] = [
            row
            for row in models_listing.list_items(db_session, superuser, limit=100)
            if row.id == model.id
        ]

        assert item.print_summary is None

    def test_name_sorted_cursor_pages_cover_every_model_once(
        self, db_session: Session, superuser: User
    ) -> None:
        created: dict[int, str] = {}
        for index, name in enumerate(["Zulu", "alpha", "Echo", "bravo", "Delta"]):
            model = build_model(
                db_session, name=name, slug=f"cursor-{index}", hash=f"c{index:063d}"
            )
            created[model.id] = name

        ids, total = _cursor_page_ids(
            db_session, superuser, ModelSort.NAME_ASC, page_size=2
        )
        names = [created[model_id] for model_id in ids if model_id in created]

        assert names == ["alpha", "bravo", "Delta", "Echo", "Zulu"]
        assert len(ids) == len(set(ids))
        assert total == len(created)

    @pytest.mark.parametrize("sort", [ModelSort.FILAMENT_ASC, ModelSort.DURATION_ASC])
    def test_a_model_whose_metadata_is_not_derived_yet_sorts_as_unknown(
        self, db_session: Session, superuser: User, sort: ModelSort
    ) -> None:
        # Its derivative has not run: it is unknown, not the cheapest or the
        # fastest in the library.
        ids_by_name: dict[str, int] = {}
        for index, (name, derived) in enumerate([("pending", False), ("known", True)]):
            model = build_model(
                db_session,
                name=name,
                slug=f"unknown-{name}",
                hash=f"f{index:063d}",
            )
            artifact = build_file(
                db_session,
                model,
                path=f"{name}.gcode",
                filename=f"{name}.gcode",
                file_type=FileType.GCODE,
                size_bytes=10,
                sha256=f"a{index:063d}",
            )
            if derived:
                db_session.add(
                    Metadata(
                        file_id=artifact.id,
                        estimated_time_s=3600,
                        filament_weight_g=250.0,
                    )
                )
            ids_by_name[name] = model.id
        db_session.commit()

        ids, _ = _cursor_page_ids(db_session, superuser, sort)

        name_by_id = {model_id: name for name, model_id in ids_by_name.items()}
        assert [name_by_id[i] for i in ids if i in name_by_id] == ["known", "pending"]

    def test_cursor_pages_apply_every_metric_sort_globally(
        self, db_session: Session, superuser: User
    ) -> None:
        finished = [
            datetime(2026, 1, 1, tzinfo=timezone.utc),
            datetime(2026, 1, 3, tzinfo=timezone.utc),
        ]
        specs = [
            ("A", 3.0, 100, [(PrintJobState.COMPLETED, 100, 5.0, finished[0])]),
            (
                "B",
                2.0,
                50,
                [
                    (PrintJobState.COMPLETED, 50, 1.0, finished[1]),
                    (PrintJobState.FAILED, 50, 1.0, finished[1]),
                ],
            ),
            ("C", 1.0, 25, []),
        ]
        ids_by_name: dict[str, int] = {}
        for index, (name, filament, estimate, jobs) in enumerate(specs):
            model = build_model(
                db_session,
                name=name,
                slug=f"metric-{name.lower()}",
                hash=f"d{index:063d}",
            )
            artifact = build_file(
                db_session,
                model,
                path=f"{name}.gcode",
                filename=f"{name}.gcode",
                file_type=FileType.GCODE,
                size_bytes=10,
                sha256=f"e{index:063d}",
            )
            db_session.add(
                Metadata(
                    file_id=artifact.id,
                    estimated_time_s=estimate,
                    filament_weight_g=filament,
                )
            )
            for state, duration, cost, finished_at in jobs:
                build_print_job(
                    db_session,
                    artifact,
                    state=state,
                    actual_duration_s=duration,
                    cost=cost,
                    finished_at=finished_at,
                )
            ids_by_name[name] = model.id

        expected = {
            ModelSort.SUCCESS_DESC: ["A", "B", "C"],
            ModelSort.PRINTED_DESC: ["B", "A", "C"],
            ModelSort.DURATION_ASC: ["C", "B", "A"],
            ModelSort.FILAMENT_ASC: ["C", "B", "A"],
            ModelSort.COST_ASC: ["B", "A", "C"],
        }
        name_by_id = {model_id: name for name, model_id in ids_by_name.items()}
        for sort, expected_names in expected.items():
            ids, _ = _cursor_page_ids(db_session, superuser, sort)
            names = [name_by_id[model_id] for model_id in ids if model_id in name_by_id]
            assert names == expected_names, sort

    def test_cursor_page_rejects_sort_mismatch(
        self, db_session: Session, superuser: User
    ) -> None:
        first = models_pagination.page_items(
            db_session,
            superuser,
            filters=ModelFilters(),
            sort=ModelSort.DATE_DESC,
            limit=1,
        )
        if first.next_cursor is None:
            _make_models(
                db_session,
                count=2,
                ts=datetime(2026, 1, 1, tzinfo=timezone.utc),
            )
            first = models_pagination.page_items(
                db_session,
                superuser,
                filters=ModelFilters(),
                sort=ModelSort.DATE_DESC,
                limit=1,
            )
        assert first.next_cursor is not None
        with pytest.raises(ValueError, match="invalid_model_cursor"):
            models_pagination.page_items(
                db_session,
                superuser,
                filters=ModelFilters(),
                sort=ModelSort.NAME_ASC,
                cursor=first.next_cursor,
                limit=1,
            )
        with pytest.raises(ValueError, match="invalid_model_cursor"):
            models_pagination.page_items(
                db_session,
                superuser,
                filters=ModelFilters(q="different filter"),
                sort=ModelSort.DATE_DESC,
                cursor=first.next_cursor,
                limit=1,
            )


class TestListTrashed:
    def test_pages_only_visible_trashed_models(
        self, db_session, make_user, make_collection, grant_role, make_model, make_file
    ):
        reader = make_user()
        shared = make_collection()
        grant_role(reader, shared, CollectionRole.VIEW)
        tied = datetime(2026, 1, 1, tzinfo=timezone.utc)
        older = make_model("Older", collection=shared, trashed=tied)
        newer = make_model("Newer", collection=shared, trashed=tied)
        make_model("Hidden", collection=make_collection("Private"), trashed=tied)
        make_model("Live", collection=shared)
        make_file(newer, size_bytes=11)
        make_file(newer, size_bytes=17)

        pages = [
            models_trash.list_trashed(
                db_session, reader, limit=1, offset=offset, retention_days=30
            )
            for offset in range(3)
        ]

        assert [
            [(row.id, row.file_count, row.size_bytes) for row in page] for page in pages
        ] == [[(newer.id, 2, 28)], [(older.id, 0, 0)], []]

    def test_trashed_pagination_visits_every_model_exactly_once(
        self, db_session: Session, superuser: User
    ) -> None:
        tied = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        created: set[int] = set()
        for i in range(20):
            m = build_model(
                db_session,
                name=f"Trashed {i:02d}",
                slug=f"trashed-{i:02d}",
                hash=f"{i + 1000:064d}",
                deleted_at=tied,
            )
            created.add(m.id)

        seen = _paginate_ids(
            lambda limit, offset: models_trash.list_trashed(
                db_session, superuser, limit=limit, offset=offset, retention_days=30
            ),
            page_size=7,
        )

        assert len(seen) == len(set(seen)), (
            "a trashed model was duplicated across pages"
        )
        assert created <= set(seen)
        assert sum(1 for i in seen if i in created) == 20


class TestOrderedIds:
    def test_search_continues_across_case_folded_name_ties(
        self, db_session, superuser, make_model
    ):
        lower = make_model("Gear")
        higher = make_model("gear")
        make_model("Axle")
        filters = ModelFilters(printed=False)

        first = search(
            db_session,
            superuser,
            "",
            filters=filters,
            sort=ModelSort.NAME_DESC,
            limit=1,
        )
        assert first.next_cursor
        following = search(
            db_session,
            superuser,
            "",
            filters=filters,
            sort=ModelSort.NAME_DESC,
            cursor=first.next_cursor,
            limit=1,
        )

        assert [item.model.id for item in first.items + following.items] == [
            higher.id,
            lower.id,
        ]

    def test_limits_visible_candidates_after_sorting(
        self, db_session, make_user, make_collection, grant_role, make_model
    ):
        reader = make_user()
        shared = make_collection()
        grant_role(reader, shared, CollectionRole.VIEW)
        first = make_model("Alpha", collection=shared)
        second = make_model("Bravo", collection=shared)
        third = make_model("Charlie", collection=shared)
        make_model("Absent", collection=shared)
        hidden = make_model("Aardvark", collection=make_collection("Private"))
        trashed = make_model("Abacus", collection=shared, trashed=True)

        ids = models_pagination.ordered_ids(
            db_session,
            reader,
            ModelFilters(),
            ModelSort.NAME_ASC,
            ids=[
                third.id,
                hidden.id,
                trashed.id,
                second.id,
                first.id,
                first.id,
                trashed.id + 1,
            ],
            limit=2,
        )

        assert ids == [first.id, second.id]

    def test_empty_candidates_exclude_the_whole_library(
        self, db_session, superuser, make_model
    ):
        make_model()

        assert (
            models_pagination.ordered_ids(
                db_session, superuser, ModelFilters(), ModelSort.NAME_ASC, ids=[]
            )
            == []
        )

    def test_accepts_the_candidate_limit(self, db_session, superuser, make_model):
        model = make_model()

        assert models_pagination.ordered_ids(
            db_session,
            superuser,
            ModelFilters(),
            ModelSort.DATE_DESC,
            ids=list(range(model.id, model.id + 2048)),
        ) == [model.id]

    def test_rejects_excess_candidates(self, db_session, superuser):
        with pytest.raises(ValueError, match="model_projection_limit"):
            models_pagination.ordered_ids(
                db_session,
                superuser,
                ModelFilters(),
                ModelSort.DATE_DESC,
                ids=list(range(1, 2050)),
            )


class TestReadItemsByIds:
    def test_projects_only_live_visible_candidates_once(
        self, db_session, make_user, make_collection, grant_role, make_model
    ):
        reader = make_user()
        shared = make_collection()
        grant_role(reader, shared, CollectionRole.VIEW)
        visible = make_model(collection=shared)
        make_model("Unrequested", collection=shared)
        hidden = make_model("Hidden", collection=make_collection("Private"))
        trashed = make_model("Trashed", collection=shared, trashed=True)

        cards = models_listing.read_items_by_ids(
            db_session,
            reader,
            [hidden.id, visible.id, trashed.id, visible.id, trashed.id + 1],
        )

        assert [card.id for card in cards] == [visible.id]

    def test_empty_page_returns_no_cards(self, db_session, superuser, make_model):
        make_model()

        assert models_listing.read_items_by_ids(db_session, superuser, []) == []

    def test_inactive_reader_gets_no_cards(self, db_session, make_user, make_model):
        reader = make_user(superuser=True, active=False)
        model = make_model()

        assert models_listing.read_items_by_ids(db_session, reader, [model.id]) == []

    def test_accepts_the_projection_limit(self, db_session, superuser, make_model):
        model = make_model()

        cards = models_listing.read_items_by_ids(
            db_session, superuser, list(range(model.id, model.id + 2048))
        )

        assert [card.id for card in cards] == [model.id]

    def test_rejects_excess_identities(self, db_session, superuser):
        with pytest.raises(ValueError, match="model_projection_limit"):
            models_listing.read_items_by_ids(
                db_session, superuser, list(range(1, 2050))
            )

    def test_rebinds_favorites_for_the_current_reader(
        self, db_session, make_user, make_model
    ):
        first = make_user(superuser=True)
        second = make_user(superuser=True)
        model = make_model("Shared card")
        db_session.add(ModelStar(user_id=first.id, model_id=model.id))
        db_session.commit()

        assert models_listing.read_items_by_ids(db_session, first, [model.id])[
            0
        ].starred
        assert not models_listing.read_items_by_ids(db_session, second, [model.id])[
            0
        ].starred
        db_session.add(ModelStar(user_id=second.id, model_id=model.id))
        db_session.commit()
        assert models_listing.read_items_by_ids(db_session, second, [model.id])[
            0
        ].starred

    def test_rebinds_artifact_projection_for_each_page(
        self, db_session, make_user, make_model
    ):
        actor = make_user(superuser=True)
        first = make_model("First card")
        second = make_model("Second card")
        first_file = build_file(db_session, first, file_type=FileType.STL)
        db_session.commit()
        page = models_listing.read_items_by_ids(db_session, actor, [first.id])
        assert (page[0].id, page[0].file_count, page[0].mesh_file_id) == (
            first.id,
            1,
            first_file.id,
        )

        second_file = build_file(db_session, second, file_type=FileType.STL)
        db_session.commit()
        page = models_listing.read_items_by_ids(db_session, actor, [second.id])
        assert (page[0].id, page[0].file_count, page[0].mesh_file_id) == (
            second.id,
            1,
            second_file.id,
        )

    def test_carries_card_facts_so_cards_need_no_detail_read(
        self, db_session, make_user, make_model
    ):
        actor = make_user(superuser=True)
        model = make_model("Measured card")
        build_file(
            db_session,
            model,
            file_type=FileType.STL,
            metadata={"bbox_x_mm": 10.0, "bbox_y_mm": 20.0, "bbox_z_mm": 30.0},
        )
        # Newer mesh, not yet measured: the measured one still gives the size.
        build_file(db_session, model, file_type=FileType.STL)
        build_file(db_session, model, file_type=FileType.GCODE)
        db_session.commit()

        [item] = models_listing.read_items_by_ids(db_session, actor, [model.id])

        assert item.bounding_box is not None
        assert (
            item.bounding_box.x_mm,
            item.bounding_box.y_mm,
            item.bounding_box.z_mm,
        ) == (10.0, 20.0, 30.0)
        assert (item.file_count, item.gcode_file_count) == (3, 1)

    def test_leaves_size_unknown_until_a_mesh_is_measured(
        self, db_session, make_user, make_model
    ):
        actor = make_user(superuser=True)
        model = make_model("Unmeasured card")
        build_file(
            db_session, model, file_type=FileType.STL, metadata={"bbox_x_mm": 10.0}
        )
        db_session.commit()

        [item] = models_listing.read_items_by_ids(db_session, actor, [model.id])

        assert item.bounding_box is None
        assert item.gcode_file_count == 0

    @pytest.mark.usefixtures("no_planner_statistics")
    @pytest.mark.parametrize("statistics", ("none", "empty", "small"))
    @pytest.mark.parametrize("unrelated_tags", (False, True))
    def test_bounds_card_work_to_requested_identities(
        self,
        db_session,
        make_user,
        make_model,
        make_tag,
        statistics,
        unrelated_tags,
        monkeypatch,
    ):
        from app.modules.library.model_views import extensions
        from app.modules.similarity import projections as similarity_projections
        from tests.fakes.sqlite_work import sqlite_work

        monkeypatch.setattr(extensions, "_annotations", similarity_projections)
        if statistics == "empty":
            db_session.connection().exec_driver_sql("ANALYZE")
        actor = make_user(superuser=True)
        target = make_model("Requested model", tags=[make_tag("Requested tag")])
        db_session.commit()
        target_id = target.id
        if statistics == "small":
            db_session.connection().exec_driver_sql("ANALYZE")
        db_session.expire_all()
        with sqlite_work(db_session) as small:
            before = models_listing.read_items_by_ids(db_session, actor, [target_id])
        for index in range(1000):
            make_model(
                f"Unrelated model {index}",
                tags=[make_tag(f"Unrelated tag {index}")] if unrelated_tags else [],
            )
        db_session.commit()
        db_session.expire_all()
        statements = []
        connection = db_session.connection().connection.driver_connection
        connection.set_trace_callback(statements.append)
        try:
            with sqlite_work(db_session) as large:
                after = models_listing.read_items_by_ids(db_session, actor, [target_id])
        finally:
            connection.set_trace_callback(None)
        # Explain only after removing the progress handler: diagnostics must
        # never alter the measured instruction count. Catch planner scans even
        # when a SQLite release shortcuts an empty candidate table at runtime.
        model_scans = [
            row[3]
            for statement in statements
            if statement.lstrip().upper().startswith(("SELECT", "WITH"))
            for row in connection.execute("EXPLAIN QUERY PLAN " + statement).fetchall()
            if "scan models" in row[3].lower()
        ]
        assert not model_scans, model_scans
        assert [row.id for row in before] == [row.id for row in after] == [target_id]
        assert before[0].tags == after[0].tags == ["Requested tag"]
        assert large.instructions <= max(1000, small.instructions * 2)


class TestCardTagProjection:
    @pytest.mark.parametrize("read_mode", ("identities", "offset", "cursor"))
    def test_preserves_sorted_tag_labels_on_fresh_session(
        self, db_session, make_user, make_model, make_tag, read_mode
    ):
        actor = make_user(superuser=True)
        tagged = make_model("Tagged card", tags=[make_tag("Zebra"), make_tag("Alpha")])
        empty = make_model("Empty card")
        db_session.commit()
        ids = [tagged.id, empty.id]
        db_session.expire_all()
        if read_mode == "identities":
            rows = models_listing.read_items_by_ids(db_session, actor, ids)
        elif read_mode == "offset":
            rows = models_listing.list_items(db_session, actor, limit=100)
        else:
            rows = models_pagination.page_items(
                db_session,
                actor,
                filters=ModelFilters(),
                sort=ModelSort.NAME_ASC,
                limit=100,
            ).items
        tags_by_id = {row.id: row.tags for row in rows}
        assert tags_by_id[ids[0]] == ["Alpha", "Zebra"]
        assert tags_by_id[ids[1]] == []

    def test_orders_by_success_after_the_verdicts(
        self,
        db_session,
        make_user,
        make_model,
        make_file,
        make_print_job,
        make_print_review,
    ) -> None:
        reader = make_user("reader", superuser=True)
        spoiled, sound = make_model(), make_model()
        make_print_review(
            make_print_job(make_file(spoiled), state=PrintJobState.COMPLETED)
        )
        make_print_job(make_file(sound), state=PrintJobState.COMPLETED)

        rows = models_pagination.page_items(
            db_session,
            reader,
            filters=ModelFilters(),
            sort=ModelSort.SUCCESS_DESC,
            limit=10,
        ).items

        assert [(row.id, row.print_summary.success_rate) for row in rows] == [
            (sound.id, 1.0),
            (spoiled.id, 0.0),
        ]
