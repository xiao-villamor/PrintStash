"""Selecting every matching item answers exactly what browsing would list.

A batch action runs on what this read returns, without the person seeing each
card. An item too many edits something they never chose; one too few leaves work
undone in silence. So every view is read both ways and must agree, for an
administrator and for a restricted reader. A continuation follows the rules of
a browse continuation: it survives catalog writes, and an access change or a
ranked search ends it.
"""

import pytest
from sqlalchemy import event, text
from sqlmodel import Session, SQLModel, create_engine

from app.core.errors import OperationError
from app.db.content_search import bind_content_search
from app.db.models import CollectionPermission, User
from app.db.session import _set_sqlite_pragmas
from app.modules.library.model_views import extensions, projections
from app.modules.library.model_views.browse import page_items, selection_items
from app.schemas.library_browse import BrowseQuery, BrowseSelectionQuery
from app.schemas.models import ModelFilters
from tests._browse_selections import (
    READER_VIEWS,
    VIEWS,
    NamedAlike,
    NameSearch,
    browsed,
    build_filtered_library,
    facts_of,
    selected,
)
from tests._statements import StatementLog
from tests.factories import (
    build_collection,
    build_model,
    build_multipart_model,
    build_tag,
    build_user,
    grant_collection_role,
    tag_model,
)


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'selection.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    event.listen(engine, "connect", _set_sqlite_pragmas)
    SQLModel.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture(autouse=True)
def bound_providers(monkeypatch):
    previous = bind_content_search(NameSearch())
    monkeypatch.setattr(extensions, "_annotations", NamedAlike())
    yield
    bind_content_search(previous)


class TestSelectedView:
    def test_covers_every_filter(self):
        assert {field for view in VIEWS.values() for field in view} == {
            *ModelFilters.model_fields,
            "auto_scope",
            "sort",
            "view",
        }

    @pytest.mark.parametrize("view", VIEWS.values(), ids=VIEWS)
    def test_answers_what_an_administrator_browses(self, engine, view):
        with Session(engine) as session:
            library = build_filtered_library(session)
            everything, _ = browsed(session, library.administrator, {})
            listed, total = browsed(session, library.administrator, view)

            found, totals = selected(session, library.administrator, view, limit=3)

        assert 0 < len(listed) < len(everything), "the view does not narrow anything"
        assert found == listed
        assert set(totals) == {total} == {len(found)}

    @pytest.mark.parametrize("limit", [1, 2, 4, 5, 10_000])
    def test_answers_the_same_items_at_every_page_size(self, engine, limit):
        with Session(engine) as session:
            library = build_filtered_library(session)
            listed, _ = browsed(session, library.administrator, {})

            found, totals = selected(session, library.administrator, {}, limit=limit)

        assert found == listed
        assert len(totals) == -(-len(listed) // limit)

    @pytest.mark.parametrize("view", READER_VIEWS.values(), ids=READER_VIEWS)
    def test_answers_what_a_restricted_reader_browses(self, engine, view):
        with Session(engine) as session:
            library = build_filtered_library(session)
            listed, total = browsed(session, library.reader, view)

            found, totals = selected(session, library.reader, view, limit=3)

        assert found == listed
        assert set(totals) == {total}
        assert not found.keys() & library.hidden

    def test_names_no_label_a_restricted_reader_cannot_see(self, engine):
        with Session(engine) as session:
            library = build_filtered_library(session)

            page = selection_items(session, library.reader, BrowseSelectionQuery())

        assert sorted(collection.path for collection in page.collections) == [
            "parts",
            "parts/small",
            "shelf/low",
        ]
        assert sorted(tag.name for tag in page.tags) == ["Spare", "Steel"]

    def test_denies_printer_filters_to_a_reader(self, engine):
        with Session(engine) as session:
            library = build_filtered_library(session)

            with pytest.raises(OperationError, match="admin_required"):
                selection_items(
                    session,
                    library.reader,
                    BrowseSelectionQuery(printer_presence="any"),
                )

    def test_answers_an_empty_view_without_a_continuation(self, engine):
        with Session(engine) as session:
            user = build_user(session, superuser=True)

            page = selection_items(session, user, BrowseSelectionQuery())

        assert (page.models, page.multipart, page.total) == ([], [], 0)
        assert page.next_cursor is None


class TestSelectionCost:
    @pytest.mark.parametrize("superuser", [True, False], ids=["admin", "reader"])
    def test_reads_a_whole_library_in_as_many_statements_as_one_item(
        self, engine, superuser
    ):
        with Session(engine) as session:
            user = build_user(session, superuser=superuser)
            folder = build_collection(session, "Parts")
            grant_collection_role(session, user, folder)

            def add(count: int) -> None:
                for index in range(count):
                    model = build_model(session, collection=folder)
                    tag_model(session, model, build_tag(session, f"Tag {model.id}"))
                    if index % 3 == 0:
                        build_multipart_model(session, collection=folder)

            def read() -> tuple[int, int]:
                session.commit()
                with StatementLog().recording() as log:
                    facts, pages = selected(session, user, {}, limit=10_000)
                assert len(pages) == 1
                return len(facts), log.count

            add(1)
            one = read()
            add(240)
            many = read()

        assert one[0] == 2
        assert many[0] == 322
        assert many[1] == one[1] <= 14

    def test_looks_tag_names_up_in_bounded_statements(self, engine, monkeypatch):
        monkeypatch.setattr(projections, "_TAG_LOOKUP", 2)
        with Session(engine) as session:
            user = build_user(session, superuser=True)
            model = build_model(session)
            for index in range(5):
                tag_model(session, model, build_tag(session, f"Tag {index}"))

            page = selection_items(session, user, BrowseSelectionQuery())
            listed, _ = browsed(session, user, {})

        assert len(page.tags) == 5
        assert facts_of(page) == listed


def _commit_once_during_read(engine, statement, parameters):
    """A writer on another connection commits while the page is being built."""
    race = {"committed": False}

    def writer(_conn, _cursor, sql, _parameters, _context, _many):
        if "selected_entries" in sql and not race["committed"]:
            race["committed"] = True
            with Session(engine) as other:
                other.execute(text(statement), parameters)
                other.commit()

    return race, writer


class TestLibraryChangesDuringSelection:
    def test_page_serves_the_snapshot_a_catalog_commit_races(self, engine):
        with Session(engine) as session:
            user_id = build_user(session, superuser=True).id
            model = build_model(session, "Original", edit_version=3)
            tag_model(session, model, build_tag(session, "Kept"))
            model_id = model.id
        race, writer = _commit_once_during_read(
            engine, "DELETE FROM model_tags WHERE model_id=:id", {"id": model_id}
        )
        with Session(engine) as session:
            user = session.get_one(User, user_id)
            event.listen(session.connection(), "after_cursor_execute", writer)

            page = selection_items(session, user, BrowseSelectionQuery())

        assert race["committed"] is True
        assert [tag.name for tag in page.tags] == ["Kept"]
        assert page.models[0].tag_ids == [page.tags[0].id]

    def test_rejects_access_revoked_during_the_read(self, engine):
        with Session(engine) as session:
            member = build_user(session)
            folder = build_collection(session, "Shared")
            build_model(session, collection=folder)
            grant_collection_role(session, member, folder)
            member_id = member.id
        race, writer = _commit_once_during_read(
            engine,
            f"DELETE FROM {CollectionPermission.__tablename__} WHERE user_id=:id",
            {"id": member_id},
        )
        with Session(engine) as session:
            member = session.get_one(User, member_id)
            event.listen(session.connection(), "after_cursor_execute", writer)

            with pytest.raises(OperationError, match="browse_refresh_required"):
                selection_items(session, member, BrowseSelectionQuery())

        assert race["committed"] is True

    def test_releases_the_read_snapshot(self, engine):
        with Session(engine) as session:
            user = build_user(session, superuser=True)
            session.commit()

            selection_items(session, user, BrowseSelectionQuery())

            driver = session.connection().connection.driver_connection
            assert driver.in_transaction is False

    def test_continues_across_catalog_writes(self, engine):
        query = BrowseSelectionQuery(limit=2)
        with Session(engine) as session:
            user = build_user(session, superuser=True)
            ids = [build_model(session, name).id for name in "ABC"]
            first = selection_items(session, user, query)
            with Session(engine) as scanner:
                scanner.execute(
                    text("UPDATE models SET name='Renamed' WHERE id=:id"),
                    {"id": ids[0]},
                )
                scanner.commit()
                added = build_model(scanner, "Added").id

            rest = selection_items(
                session, user, query.model_copy(update={"cursor": first.next_cursor})
            )

        assert [model.id for model in first.models] == ids[:2]
        assert [model.id for model in rest.models] == [ids[2], added]
        assert rest.next_cursor is None

    def test_requires_a_new_selection_after_an_access_change(self, engine):
        query = BrowseSelectionQuery(limit=1)
        with Session(engine) as session:
            user = build_user(session, superuser=True)
            build_model(session)
            build_model(session)
            first = selection_items(session, user, query)
            with Session(engine) as admin:
                grant_collection_role(
                    admin, build_user(admin), build_collection(admin, "Shared")
                )

            with pytest.raises(OperationError, match="browse_refresh_required"):
                selection_items(
                    session,
                    user,
                    query.model_copy(update={"cursor": first.next_cursor}),
                )

    def test_requires_a_new_ranked_selection_after_a_catalog_write(self, engine):
        ranked = BrowseSelectionQuery(q="bracket", sort="relevance", limit=1)
        with Session(engine) as session:
            user = build_user(session, superuser=True)
            build_model(session, "Bracket left")
            build_model(session, "Bracket right")
            first = selection_items(session, user, ranked)
            with Session(engine) as scanner:
                build_model(scanner, "Unrelated")

            with pytest.raises(OperationError, match="browse_refresh_required"):
                selection_items(
                    session,
                    user,
                    ranked.model_copy(update={"cursor": first.next_cursor}),
                )


class TestSelectionCursor:
    def test_does_not_continue_a_card_page(self, engine):
        with Session(engine) as session:
            user = build_user(session, superuser=True)
            build_model(session)
            build_model(session)
            cards = page_items(session, user, BrowseQuery(limit=1)).next_cursor
            selection = selection_items(
                session, user, BrowseSelectionQuery(limit=1)
            ).next_cursor
            assert cards is not None
            assert selection is not None

            with pytest.raises(OperationError, match="browse_cursor_invalid"):
                selection_items(
                    session, user, BrowseSelectionQuery(limit=1, cursor=cards)
                )
            with pytest.raises(OperationError, match="browse_cursor_invalid"):
                page_items(session, user, BrowseQuery(limit=1, cursor=selection))

    def test_does_not_continue_for_another_caller(self, engine):
        with Session(engine) as session:
            user = build_user(session, superuser=True)
            other = build_user(session, superuser=True)
            build_model(session)
            build_model(session)
            first = selection_items(session, user, BrowseSelectionQuery(limit=1))

            with pytest.raises(OperationError, match="browse_cursor_invalid"):
                selection_items(
                    session,
                    other,
                    BrowseSelectionQuery(limit=1, cursor=first.next_cursor),
                )
