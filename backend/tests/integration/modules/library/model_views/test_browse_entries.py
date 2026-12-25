"""A Library page costs what it shows, whichever way its rows are reached.

A page used to sort every card the reader could see, so each one cost more as the
library grew. These tests count SQLite instructions, never time: the same page is
read before and after a library nine times larger is added around it.
"""

from datetime import datetime, timedelta
from enum import Enum

import pytest
from sqlalchemy import bindparam, update
from sqlmodel import Session, col, select

from app.db.models import FileType, Model, ModelStar, MultipartModel
from app.modules.library.model_views import browse_entries
from app.modules.library.model_views.browse import collection_preview, page_items
from app.schemas.library_browse import BrowseQuery, LibraryView
from app.schemas.models import ModelSort
from tests._browse_orders import (
    PART_FILTERS,
    PLAIN_FILTERS,
    build_part_choices,
    build_plain_models,
    build_shared_library,
    entry,
    walk,
)
from tests.factories import (
    build_collection,
    build_file,
    build_model,
    build_multipart_model,
    build_user,
    grant_collection_role,
    save,
)
from tests.factories.library_scale import build_library_at_scale
from tests.factories.manufacturing import (
    build_multipart_model_choice,
    build_multipart_part,
)
from tests.fakes.sqlite_work import sqlite_work

LIBRARY = {"collections": 20, "models": 300, "multipart_models": 60}
NINE_TIMES_MORE = {"collections": 180, "models": 2_700, "multipart_models": 540}

FOLDERS_READ = 80 * NINE_TIMES_MORE["collections"]
"""A page may still compare every added folder. Meeting every card costs far more."""


def _spread_dates(session: Session) -> None:
    """Rows built in bulk share one date, which no used library does."""
    for table in (Model, MultipartModel):
        ids = session.scalars(select(col(table.id))).all()
        session.connection().execute(
            update(table.__table__)  # type: ignore[attr-defined]
            .where(col(table.id) == bindparam("item"))
            .values(updated_at=bindparam("moment")),
            [
                {
                    "item": item,
                    "moment": datetime(2024, 1, 1)
                    + timedelta(minutes=item * 7919 % 99_991),
                }
                for item in ids
            ],
        )
    session.commit()


def _grow(session: Session, **size: int) -> None:
    build_library_at_scale(session, **size)
    _spread_dates(session)


class Statistics(Enum):
    """PrintStash never gathers them, but an operator may ANALYZE a vault."""

    NONE = "none"
    FRESH = "fresh"
    STALE = "from-a-smaller-library"


@pytest.fixture(params=list(Statistics), ids=lambda kept: kept.value)
def settle(request, db_session):
    def analyze(statement: str = "ANALYZE") -> None:
        db_session.connection().exec_driver_sql(statement)

    gathered = False

    def run() -> None:
        nonlocal gathered
        if request.param is Statistics.FRESH or (
            request.param is Statistics.STALE and not gathered
        ):
            analyze()
            gathered = True
        db_session.commit()

    yield run
    if gathered:
        analyze("DELETE FROM sqlite_stat1")
        analyze("ANALYZE sqlite_schema")
        db_session.commit()


class TestPageWork:
    @pytest.mark.parametrize(
        "view",
        [
            pytest.param({"sort": ModelSort.DATE_DESC}, id="newest"),
            pytest.param({"sort": ModelSort.DATE_ASC}, id="oldest"),
            pytest.param({"view": LibraryView.MULTIPART}, id="sets"),
        ],
    )
    def test_a_continuation_stays_flat_as_the_library_grows(
        self, db_session, monkeypatch, settle, view
    ):
        monkeypatch.setattr(browse_entries, "SORTED_MATCHES", 100)
        user = build_user(db_session, superuser=True)
        _grow(db_session, **LIBRARY)

        def work() -> int:
            settle()
            query = BrowseQuery(limit=10, **view)
            first = page_items(db_session, user, query)
            with sqlite_work(db_session) as counted:
                page = page_items(
                    db_session,
                    user,
                    query.model_copy(update={"cursor": first.next_cursor}),
                )
            assert len(page.items) == 10
            return counted.instructions

        small = work()
        _grow(db_session, **NINE_TIMES_MORE)

        assert work() <= small * 2 + FOLDERS_READ

    @pytest.mark.parametrize("filters", PLAIN_FILTERS.values(), ids=PLAIN_FILTERS)
    def test_a_filtered_page_stays_flat_as_the_library_grows(
        self, db_session, monkeypatch, settle, filters
    ):
        monkeypatch.setattr(browse_entries, "SORTED_MATCHES", 10)
        user = build_user(db_session, superuser=True)
        for _ in range(30):
            build_file(db_session, build_model(db_session), file_type=FileType.STL)
        query = BrowseQuery(limit=5, sort=ModelSort.DATE_ASC, **filters)

        def work() -> int:
            settle()
            first = page_items(db_session, user, query)
            with sqlite_work(db_session) as counted:
                page_items(
                    db_session,
                    user,
                    query.model_copy(update={"cursor": first.next_cursor}),
                )
            return counted.instructions

        small = work()
        build_library_at_scale(db_session, collections=1, models=2_700)

        assert work() <= small * 2 + FOLDERS_READ

    @pytest.mark.parametrize("superuser", [True, False], ids=["admin", "viewer"])
    @pytest.mark.parametrize("direct", [True, False], ids=["direct", "subtree"])
    def test_one_folder_stays_flat_as_the_library_grows(
        self, db_session, settle, superuser, direct
    ):
        folder = build_collection(db_session, "Shared")
        user = build_user(db_session, superuser=superuser)
        grant_collection_role(db_session, user, folder)
        shown = [
            ("model", build_model(db_session, collection=folder).id) for _ in range(4)
        ]
        shown.append(
            ("multipart", build_multipart_model(db_session, collection=folder).id)
        )
        _grow(db_session, **LIBRARY)
        query = BrowseQuery(limit=10, collection="shared", direct=direct)

        def work() -> int:
            settle()
            with sqlite_work(db_session) as counted:
                page = page_items(db_session, user, query)
            assert sorted(map(entry, page.items)) == sorted(shown)
            return counted.instructions

        small = work()
        _grow(db_session, **NINE_TIMES_MORE)

        assert work() <= small * 2 + FOLDERS_READ

    def test_favorites_are_read_from_the_stars(self, db_session, settle):
        user = build_user(db_session, superuser=True)
        shown = build_model(db_session)
        save(db_session, ModelStar(user_id=user.id, model_id=shown.id))
        _grow(db_session, **LIBRARY)
        query = BrowseQuery(limit=10, favorites=True)

        def work() -> int:
            settle()
            with sqlite_work(db_session) as counted:
                page = page_items(db_session, user, query)
            assert [entry(item) for item in page.items] == [("model", shown.id)]
            return counted.instructions

        small = work()
        build_library_at_scale(db_session, collections=1, models=2_700)

        assert work() <= small * 2

    def test_a_reader_of_one_folder_never_walks_the_library(self, db_session, settle):
        folder = build_collection(db_session, "Shared")
        user = build_user(db_session)
        grant_collection_role(db_session, user, folder)
        shown = build_model(db_session, collection=folder)
        _grow(db_session, **LIBRARY)

        def work() -> int:
            settle()
            with sqlite_work(db_session) as counted:
                page = page_items(db_session, user, BrowseQuery(limit=10))
            assert [entry(item) for item in page.items] == [("model", shown.id)]
            return counted.instructions

        small = work()
        _grow(db_session, **NINE_TIMES_MORE)

        assert work() <= small * 2 + FOLDERS_READ

    def test_a_folder_preview_stays_flat_as_the_library_grows(self, db_session, settle):
        folder = build_collection(db_session, "Shared")
        user = build_user(db_session)
        grant_collection_role(db_session, user, folder)
        shown = build_model(db_session, collection=folder)
        _grow(db_session, **LIBRARY)

        def work() -> int:
            settle()
            with sqlite_work(db_session) as counted:
                preview = collection_preview(db_session, user, "shared")
            assert [item.id for item in preview.items] == [shown.id]
            return counted.instructions

        small = work()
        _grow(db_session, **NINE_TIMES_MORE)

        assert work() <= small * 2 + FOLDERS_READ

    def test_the_parts_of_a_shown_set_are_read_from_the_set(self, db_session, settle):
        user = build_user(db_session, superuser=True)
        shown = build_multipart_model(db_session, "Shown")
        part = build_multipart_part(db_session, shown)
        member = build_model(db_session, "Member", thumbnail_path="7.png")
        build_multipart_model_choice(db_session, part, member)
        query = BrowseQuery(view=LibraryView.MULTIPART)

        def work() -> int:
            settle()
            with sqlite_work(db_session) as counted:
                [item] = page_items(db_session, user, query).items
            assert item.multipart.member_model_ids == [member.id]
            return counted.instructions

        small = work()
        build_library_at_scale(db_session, collections=200, models=3_000)

        assert work() <= small * 2 + FOLDERS_READ


class TestReadingOrder:
    """Few matches are collected and sorted, many are met in date order."""

    @pytest.fixture(params=[0, 1_000], ids=["met-in-order", "collected"])
    def reading(self, request, monkeypatch):
        monkeypatch.setattr(browse_entries, "SORTED_MATCHES", request.param)

    @pytest.mark.parametrize("sort", list(ModelSort), ids=lambda sort: sort.value)
    @pytest.mark.parametrize("limit", [1, 2, 9])
    def test_walks_a_granted_folder_without_gaps(
        self, db_session, reading, sort, limit
    ):
        reader = build_shared_library(db_session)
        whole = page_items(db_session, reader, BrowseQuery(sort=sort, limit=100))

        walked = walk(db_session, reader, BrowseQuery(sort=sort, limit=limit))

        assert walked == [entry(item) for item in whole.items]
        assert len(walked) == whole.total == 8

    @pytest.mark.parametrize("filters", PLAIN_FILTERS.values(), ids=PLAIN_FILTERS)
    def test_a_filter_keeps_the_newest_first(self, db_session, reading, filters):
        user = build_user(db_session, superuser=True)
        matching = build_plain_models(db_session)

        walked = walk(db_session, user, BrowseQuery(limit=1, **filters))

        assert walked == matching

    @pytest.mark.parametrize("filters", PART_FILTERS.values(), ids=PART_FILTERS)
    def test_a_set_is_shown_for_a_matching_part(self, db_session, reading, filters):
        user = build_user(db_session, superuser=True)
        shown = build_part_choices(db_session)

        page = page_items(
            db_session, user, BrowseQuery(view=LibraryView.MULTIPART, **filters)
        )

        assert [entry(item) for item in page.items] == [shown]
        assert page.total == 1

    @pytest.mark.parametrize("superuser", [True, False], ids=["admin", "viewer"])
    @pytest.mark.parametrize("sort", [ModelSort.DATE_DESC, ModelSort.NAME_ASC])
    def test_leaves_out_cards_in_a_trashed_folder(
        self, db_session, reading, superuser, sort
    ):
        folder = build_collection(db_session, "Shared")
        discarded = build_collection(
            db_session, "Discarded", parent=folder, trashed=True
        )
        user = build_user(db_session, superuser=superuser)
        grant_collection_role(db_session, user, folder)
        shown = build_model(db_session, collection=folder)
        build_model(db_session, collection=discarded)
        build_multipart_model(db_session, collection=discarded)

        page = page_items(db_session, user, BrowseQuery(sort=sort))

        assert [entry(item) for item in page.items] == [("model", shown.id)]
        assert page.total == 1

    def test_an_equal_date_continues_in_the_next_kind(self, db_session, reading):
        moment = datetime(2025, 1, 1, 12, 0, 0, 1)
        user = build_user(db_session, superuser=True)
        group = build_multipart_model(db_session, updated_at=moment)
        models = [build_model(db_session, updated_at=moment) for _ in range(2)]

        walked = walk(db_session, user, BrowseQuery(limit=1))

        assert walked == [
            *(("model", model.id) for model in models),
            ("multipart", group.id),
        ]
