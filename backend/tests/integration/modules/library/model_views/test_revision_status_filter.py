"""A revision status selects visible cards through their active Design Version.

A rare status used to probe Files for every Model. Count SQLite instructions
as unrelated Models accumulate around a fixed page.
"""

import pytest

from app.db.models import FileRevisionStatus, FileType
from app.modules.library.model_views import browse, browse_entries
from app.modules.library.model_views.browse import page_items, selection_items
from app.modules.library.model_views.facets import facets
from app.schemas.library_browse import BrowseQuery, BrowseSelectionQuery, LibraryView
from app.schemas.models import ModelFilters
from tests._browse_orders import entry
from tests.factories import build_design_version
from tests.factories.library_scale import build_library_at_scale
from tests.factories.manufacturing import build_multipart_model_choice
from tests.fakes.sqlite_work import sqlite_work


class TestRevisionStatusFilter:
    @pytest.mark.parametrize(
        "file_types", [[], [FileType.STL]], ids=["status", "with-type"]
    )
    @pytest.mark.parametrize("admin", [False, True])
    def test_revision_status_matches_visible_active_revisions(
        self,
        db_session,
        make_user,
        make_collection,
        grant_role,
        make_model,
        make_file,
        make_multipart_model,
        make_multipart_part,
        file_types,
        admin,
    ):
        reader = make_user(superuser=admin)
        shared = make_collection("Shared")
        grant_role(reader, shared)
        failed = FileRevisionStatus.FAILED

        def with_mesh(folder):
            model = make_model(collection=folder)
            make_file(model, file_type=FileType.STL)
            return model

        shown = with_mesh(shared)
        make_file(shown, status=failed)
        make_file(shown, status=failed)
        group = make_multipart_model(collection=shared)
        build_multipart_model_choice(db_session, make_multipart_part(group), shown)
        inactive = with_mesh(shared)
        other = build_design_version(db_session, inactive)
        make_file(inactive, design_version=other, status=failed)
        make_file(with_mesh(shared), status=failed, trashed=True)
        private = with_mesh(make_collection("Private"))
        make_file(private, status=failed)
        query = BrowseQuery(file_type=file_types, revision_status=[failed])

        page = page_items(db_session, reader, query)

        expected = [("model", shown.id), ("multipart", group.id)]
        if admin:
            expected.append(("model", private.id))
        assert page.total == len(expected)
        assert sorted(map(entry, page.items)) == sorted(expected)

    @pytest.mark.parametrize("statistics", ["none", "fresh", "stale"])
    def test_sparse_revision_status_skips_unrelated_models(
        self,
        db_session,
        no_planner_statistics,
        make_user,
        make_model,
        make_file,
        statistics,
    ):
        user = make_user(superuser=True)
        shown = make_model()
        make_file(shown, status=FileRevisionStatus.FAILED)
        query = BrowseQuery(revision_status=[FileRevisionStatus.FAILED])
        build_library_at_scale(db_session, collections=1, models=300)

        def work(*, analyze: bool) -> int:
            if analyze:
                db_session.connection().exec_driver_sql("ANALYZE")
                db_session.commit()
            with sqlite_work(db_session) as counted:
                page = page_items(db_session, user, query)
            assert [entry(item) for item in page.items] == [("model", shown.id)]
            return counted.instructions

        small = work(analyze=statistics != "none")
        build_library_at_scale(db_session, collections=1, models=2_700)

        assert work(analyze=statistics == "fresh") <= small * 2

    def test_common_status_continuation_reads_only_the_page(
        self,
        monkeypatch,
        db_session,
        make_user,
        make_model,
        make_file,
        make_multipart_model,
        make_multipart_part,
    ):
        monkeypatch.setattr(browse_entries, "SORTED_MATCHES", 10)
        user = make_user(superuser=True)
        status = FileRevisionStatus.KNOWN_GOOD
        query = BrowseQuery(revision_status=[status], limit=5)

        member = make_model()
        make_file(member, status=status)
        group = make_multipart_model()
        build_multipart_model_choice(db_session, make_multipart_part(group), member)

        def work(count: int) -> int:
            for _ in range(count):
                make_file(make_model(), status=status)
            db_session.commit()
            entries = browse._entries(db_session, user, query)
            total = entries.total(db_session)
            first = entries.rows(db_session, after=None, limit=5, total=total)
            after = browse_entries.Position.of(first[-1])
            with sqlite_work(db_session) as counted:
                page = entries.rows(db_session, after=after, limit=5, total=total)
            assert len(page) == 5
            assert {row.id for row in first}.isdisjoint(row.id for row in page)
            return counted.instructions

        small = work(30)
        assert work(270) <= small * 2

    @pytest.mark.parametrize("selection", [False, True], ids=["date", "identity"])
    def test_multipart_continuation_skips_unrelated_revisions(
        self,
        db_session,
        make_user,
        make_model,
        make_file,
        make_multipart_model,
        make_multipart_part,
        selection,
    ):
        user = make_user(superuser=True)
        status = FileRevisionStatus.KNOWN_GOOD
        groups = []
        for _ in range(2):
            model = make_model()
            make_file(model, status=status)
            group = make_multipart_model()
            build_multipart_model_choice(db_session, make_multipart_part(group), model)
            groups.append(group.id)

        def read(cursor: str | None):
            if selection:
                selected = selection_items(
                    db_session,
                    user,
                    BrowseSelectionQuery(
                        view=LibraryView.MULTIPART,
                        revision_status=[status],
                        limit=1,
                        cursor=cursor,
                    ),
                )
                assert not selected.models
                return [item.id for item in selected.multipart], selected.next_cursor
            page = page_items(
                db_session,
                user,
                BrowseQuery(
                    view=LibraryView.MULTIPART,
                    revision_status=[status],
                    limit=1,
                    cursor=cursor,
                ),
            )
            assert page.total == 2
            return [entry(item)[1] for item in page.items], page.next_cursor

        def work(count: int) -> int:
            for _ in range(count):
                make_file(make_model(), status=status)
            db_session.commit()
            first, cursor = read(None)
            assert cursor
            with sqlite_work(db_session, exact=True) as counted:
                second, end = read(cursor)
            assert end is None
            assert first + second == (groups if selection else groups[::-1])
            return counted.instructions

        small = work(20)
        assert work(180) <= max(500, small * 2)

    def test_restricted_reader_skips_private_revision_matches(
        self, db_session, make_user, make_collection, grant_role, make_model, make_file
    ):
        reader = make_user()
        shared = make_collection("Shared")
        private = make_collection("Private")
        grant_role(reader, shared)
        status = FileRevisionStatus.FAILED
        query = BrowseQuery(revision_status=[status], limit=1)
        visible = [make_model(collection=shared) for _ in range(2)]
        for model in visible:
            make_file(model, status=status)

        def work(count: int) -> tuple[int, int]:
            for _ in range(count):
                make_file(make_model(collection=private), status=status)
            db_session.commit()
            with sqlite_work(db_session) as initial:
                first = page_items(db_session, reader, query)
            assert first.next_cursor
            with sqlite_work(db_session) as continuation:
                second = page_items(
                    db_session,
                    reader,
                    query.model_copy(update={"cursor": first.next_cursor}),
                )
            assert first.total == second.total == 2
            assert second.next_cursor is None
            assert sorted(map(entry, first.items + second.items)) == [
                ("model", model.id) for model in visible
            ]
            return initial.instructions, continuation.instructions

        first, next_page = work(20)
        large_first, large_next = work(180)
        assert large_first <= first * 2
        assert large_next <= next_page * 2

    def test_status_pages_skip_archived_revisions(
        self, db_session, no_planner_statistics, make_user, make_model, make_file
    ):
        user = make_user(superuser=True)
        status = FileRevisionStatus.FAILED
        query = BrowseQuery(revision_status=[status], limit=1)
        models = [make_model() for _ in range(2)]
        for model in models:
            make_file(model, status=status)
        archived = build_design_version(db_session, models[0], archived=True)

        def work(count: int) -> tuple[int, int]:
            for _ in range(count):
                make_file(models[0], design_version=archived, status=status)
            db_session.commit()
            with sqlite_work(db_session) as initial:
                entries = browse._entries(db_session, user, query)
                total = entries.total(db_session)
                first = entries.rows(db_session, after=None, limit=1, total=total)
            assert total == 2
            after = browse_entries.Position.of(first[0])
            with sqlite_work(db_session) as continuation:
                entries = browse._entries(db_session, user, query)
                second = entries.rows(db_session, after=after, limit=1, total=total)
            assert sorted(row.id for row in first + second) == [m.id for m in models]
            return initial.instructions, continuation.instructions

        first, next_page = work(62)
        large_first, large_next = work(558)
        assert large_first <= first * 2
        assert large_next <= next_page * 2

    def test_rare_status_counts_sets_by_folder_in_the_mixed_view(
        self, db_session, no_planner_statistics, make_user, make_model, make_file
    ):
        user = make_user(superuser=True)
        status = FileRevisionStatus.FAILED
        make_file(make_model(), status=status)
        build_library_at_scale(
            db_session, collections=1, models=0, multipart_models=3000
        )

        def work(view: LibraryView, expected: int) -> int:
            query = BrowseQuery(view=view, revision_status=[status])
            entries = browse._entries(db_session, user, query)
            with sqlite_work(db_session) as counted:
                assert entries.total(db_session) == expected
            return counted.instructions

        sets = work(LibraryView.MULTIPART, 0)
        assert work(LibraryView.ALL, 1) <= sets * 1.1

    @pytest.mark.parametrize("matches", [1, 2])
    def test_multiple_statuses_skip_trashed_files_with_stale_statistics(
        self,
        db_session,
        no_planner_statistics,
        make_user,
        make_model,
        make_file,
        matches,
    ):
        user = make_user(superuser=True)
        model = make_model()
        failed = FileRevisionStatus.FAILED
        needs_test = FileRevisionStatus.NEEDS_TEST
        query = BrowseQuery(revision_status=[failed, needs_test])
        for status in (failed, needs_test)[:matches]:
            make_file(model, status=status)
        make_file(model, status=FileRevisionStatus.ARCHIVED, trashed=True)
        build_library_at_scale(db_session, collections=1, models=300)
        db_session.connection().exec_driver_sql("ANALYZE")
        db_session.commit()

        def work(count: int) -> int:
            for _ in range(count):
                make_file(model, status=FileRevisionStatus.ARCHIVED, trashed=True)
            db_session.commit()
            with sqlite_work(db_session) as counted:
                entries = browse._entries(db_session, user, query)
                total = entries.total(db_session)
                rows = entries.rows(db_session, after=None, limit=1, total=total)
            assert total == 1
            assert [row.id for row in rows] == [model.id]
            return counted.instructions

        small = work(20)
        assert work(180) <= max(500, small * 2)


class TestUnmarkedRevisions:
    @pytest.fixture
    def library(self, make_user, make_model, make_file):
        """One Model per state a revision can have, beside one with only a mesh."""

        def revision(name, status):
            model = make_model(name)
            make_file(model, file_type=FileType.STL)
            make_file(model, file_type=FileType.GCODE, status=status)
            return model

        mesh = make_model("Mesh only")
        make_file(mesh, file_type=FileType.STL)
        trashed = make_model("Trashed revision")
        make_file(trashed, file_type=FileType.GCODE, status=None, trashed=True)
        return (
            make_user(superuser=True),
            revision("Unmarked", None),
            revision("Needs test", FileRevisionStatus.NEEDS_TEST),
        )

    @pytest.mark.parametrize(
        ("wanted", "names"),
        [
            (["unmarked"], {"Unmarked"}),
            (["needs_test"], {"Needs test"}),
            (["unmarked", "needs_test"], {"Unmarked", "Needs test"}),
        ],
        ids=["unmarked", "needs-test", "both"],
    )
    def test_keeps_unmarked_apart_from_needs_test(
        self, db_session, library, wanted, names
    ):
        query = BrowseQuery.model_validate({"revision_status": wanted})

        page = page_items(db_session, library[0], query)

        assert {item.model.name for item in page.items} == names

    def test_counts_only_revisions(self, db_session, library):
        counted = facets(db_session, library[0], ModelFilters())

        assert {item.value: item.count for item in counted.revision_status} == {
            "unmarked": 1,
            "needs_test": 1,
        }
