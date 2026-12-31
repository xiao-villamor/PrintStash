"""The grouped view shows a finished item once, and never loses a Model.

A set stands for its Models only where the set itself has a card. Hiding a Model
whose set is in another folder, in Trash, out of reach or left out by a filter
would make a file somebody owns disappear without a trace (#1071).
"""

from datetime import datetime

import pytest

from app.db.models import FileType, ModelStar
from app.modules.library.model_views import browse_entries
from app.modules.library.model_views.browse import page_items
from app.schemas.library_browse import BrowseQuery, LibraryView
from tests._browse_orders import entry, walk
from tests._grouped_library import build_grouped_library, shown_in
from tests.factories import (
    build_collection,
    build_file,
    build_model,
    build_multipart_model,
    build_tag,
    build_user,
    save,
    tag_model,
)
from tests.factories.library_scale import build_library_at_scale
from tests.factories.manufacturing import (
    build_multipart_model_choice,
    build_multipart_part,
    build_multipart_set,
)
from tests.fakes.sqlite_work import sqlite_work

GROUPED = LibraryView.GROUPED
OLD = datetime(2020, 1, 1)


class TestBelongsTo:
    def test_shows_one_card_for_a_set(self, db_session):
        user = build_user(db_session, superuser=True)
        leaves = [build_model(db_session, f"R10_{n}") for n in range(3)]
        caliper = build_model(db_session, "Caliper")
        gauge = build_multipart_set(db_session, "Gauge", *leaves)

        page = page_items(db_session, user, BrowseQuery(view=GROUPED))

        assert sorted(map(entry, page.items)) == [
            ("model", caliper.id),
            ("multipart", gauge.id),
        ]
        assert page.total == 2

    @pytest.mark.parametrize("sorted_matches", [0, 1_000], ids=["met", "collected"])
    def test_pages_past_hidden_models(self, db_session, monkeypatch, sorted_matches):
        monkeypatch.setattr(browse_entries, "SORTED_MATCHES", sorted_matches)
        library = build_grouped_library(db_session)
        tools = library.folders["tools"]
        query = BrowseQuery(view=GROUPED, collection=tools.path)
        whole = page_items(db_session, library.reader, query)

        walked = walk(db_session, library.reader, query.model_copy(update={"limit": 1}))

        assert walked == [entry(item) for item in whole.items]
        assert len(walked) == whole.total == 4

    @pytest.mark.parametrize(
        ("folder", "expected"),
        [
            pytest.param("tools", ["Gauge", "Kit", "caliper", "knob"], id="branch"),
            pytest.param("leaves", ["leaf", "shim"], id="set-is-elsewhere"),
            pytest.param("kits", ["Kit", "knob"], id="set-is-here"),
        ],
    )
    def test_hides_a_model_only_where_its_set_is_shown(
        self, db_session, folder, expected
    ):
        library = build_grouped_library(db_session)

        shown = shown_in(db_session, library.reader, library.folders[folder])

        assert shown == expected

    @pytest.mark.parametrize("where", ["set", "folder"])
    def test_shows_a_model_whose_set_is_in_trash(self, db_session, where):
        user = build_user(db_session, superuser=True)
        folder = build_collection(db_session, "Sets", trashed=where == "folder")
        leaf = build_model(db_session)
        build_multipart_set(
            db_session, "Gauge", leaf, collection=folder, trashed=where == "set"
        )

        page = page_items(db_session, user, BrowseQuery(view=GROUPED))

        assert [entry(item) for item in page.items] == [("model", leaf.id)]

    @pytest.mark.parametrize("narrowed", ["tag", "favorites"])
    def test_shows_a_model_whose_set_a_filter_leaves_out(self, db_session, narrowed):
        user = build_user(db_session, superuser=True)
        leaf = build_model(db_session)
        build_multipart_set(db_session, "Gauge", leaf)
        tag_model(db_session, leaf, build_tag(db_session, "steel"))
        save(db_session, ModelStar(user_id=user.id, model_id=leaf.id))
        filters = {"tag": {"tag": ["steel"]}, "favorites": {"favorites": True}}

        page = page_items(
            db_session, user, BrowseQuery(view=GROUPED, **filters[narrowed])
        )

        assert [entry(item) for item in page.items] == [("model", leaf.id)]
        assert page.total == 1

    def test_shows_the_set_of_a_model_that_matches_a_filter(self, db_session):
        user = build_user(db_session, superuser=True)
        leaf = build_model(db_session)
        build_file(
            db_session,
            leaf,
            file_type=FileType.GCODE,
            metadata={"material_type": "PLA"},
        )
        gauge = build_multipart_set(db_session, "Gauge", leaf)

        page = page_items(
            db_session, user, BrowseQuery(view=GROUPED, material_type=["pla"])
        )

        assert [entry(item) for item in page.items] == [("multipart", gauge.id)]

    def test_shows_a_model_whose_chosen_file_is_in_trash(self, db_session):
        user = build_user(db_session, superuser=True)
        leaf = build_model(db_session)
        discarded = build_file(db_session, leaf, file_type=FileType.STL, trashed=True)
        gauge = build_multipart_model(db_session, "Gauge")
        build_multipart_model_choice(
            db_session,
            build_multipart_part(db_session, gauge),
            leaf,
            source_file_id=discarded.id,
        )

        page = page_items(db_session, user, BrowseQuery(view=GROUPED))

        assert sorted(map(entry, page.items)) == [
            ("model", leaf.id),
            ("multipart", gauge.id),
        ]

    def test_a_search_finds_a_part_beside_its_set(self, db_session):
        user = build_user(db_session, superuser=True)
        leaf = build_model(db_session, "Gauge leaf")
        gauge = build_multipart_set(db_session, "Gauge", leaf)

        page = page_items(db_session, user, BrowseQuery(view=GROUPED, q="gauge"))

        assert sorted(map(entry, page.items)) == [
            ("model", leaf.id),
            ("multipart", gauge.id),
        ]

    def test_reads_only_the_sets_of_the_models_it_meets(
        self, db_session, monkeypatch, no_planner_statistics
    ):
        monkeypatch.setattr(browse_entries, "SORTED_MATCHES", 0)
        user = build_user(db_session, superuser=True)
        build_library_at_scale(db_session, collections=1, models=200)
        query = BrowseQuery(view=GROUPED, limit=5)

        def work() -> int:
            first = page_items(db_session, user, query)
            with sqlite_work(db_session) as counted:
                page_items(
                    db_session,
                    user,
                    query.model_copy(update={"cursor": first.next_cursor}),
                )
            return counted.instructions

        before = work()
        for n in range(20):
            members = [build_model(db_session, updated_at=OLD) for _ in range(5)]
            build_multipart_set(db_session, f"Old {n}", *members, updated_at=OLD)

        assert work() <= before * 1.5
