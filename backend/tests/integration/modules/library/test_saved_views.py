"""The rules `saved_views` enforces that the router cannot show.

Ownership scoping lives here, in every query, and the router only ever sees its result:
`get_for_user`, `update` and `delete` all answer "not yours" the same way as "does not
exist", which is what lets the API return 404 without leaking that a view belongs to
someone else. The unique constraint is per user, and a violated one has to leave the
session usable — the service rolls back and raises `SavedViewConflict` rather than
letting an `IntegrityError` poison the request's transaction.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.core.errors import OperationError
from app.core.time import utcnow
from app.db.models import Collection, SavedView
from app.db.stored_ids import stored_id
from app.modules.library import saved_views, taxonomy
from app.schemas.saved_views import (
    SavedViewCreate,
    SavedViewDestination,
    SavedViewFilters,
    SavedViewUpdate,
)
from tests.factories import build_collection, build_user, grant_collection_role
from tests.factories._support import save


def _payload(name: str, **filters: object) -> SavedViewCreate:
    return SavedViewCreate(
        name=name,
        filters=SavedViewFilters(**filters) if filters else SavedViewFilters(),
    )


class TestListForUser:
    def test_orders_views_by_name(self, db_session: Session) -> None:
        user = build_user(db_session, "sorter")
        for name in ("Zebra", "Apple", "Mango"):
            saved_views.create(db_session, user.id, _payload(name))

        listed = saved_views.list_for_user(db_session, user.id)

        assert [view.name for view in listed] == ["Apple", "Mango", "Zebra"]

    def test_hides_retired_group_filters_without_deleting_the_saved_row(
        self, db_session: Session
    ) -> None:
        user = build_user(db_session, "legacy-view-owner")
        ordinary = saved_views.create(db_session, user.id, _payload("Ordinary"))
        retired = SavedView(
            user_id=user.id,
            name="Old grouping",
            filters_json='{"family_id": 42, "tag": ["brackets"]}',
        )
        db_session.add(retired)
        db_session.commit()
        db_session.refresh(retired)

        assert [view.id for view in saved_views.list_for_user(db_session, user.id)] == [
            ordinary.id
        ]
        assert saved_views.get_for_user(db_session, user.id, retired.id) is None
        assert db_session.get(SavedView, retired.id) is not None


class TestGetForUser:
    def test_returns_none_for_another_users_view(self, db_session: Session) -> None:
        owner = build_user(db_session, "get-owner")
        other = build_user(db_session, "get-other")
        view = saved_views.create(db_session, owner.id, _payload("Private"))

        assert saved_views.get_for_user(db_session, other.id, view.id) is None


class TestCreate:
    def test_rejects_an_unknown_owner_without_a_name_conflict(
        self, db_session: Session
    ) -> None:
        with pytest.raises(IntegrityError):
            saved_views.create(db_session, -1, _payload("Available"))

        assert db_session.exec(select(SavedView)).all() == []

    def test_trims_surrounding_whitespace_from_the_name(
        self, db_session: Session
    ) -> None:
        user = build_user(db_session, "trimmer")

        view = saved_views.create(db_session, user.id, _payload("  Favorites  "))

        assert view.name == "Favorites"

    def test_reports_a_duplicate_even_if_the_winner_disappears(
        self, db_session: Session, monkeypatch
    ) -> None:
        owner = stored_id(build_user(db_session, "race"))
        original = saved_views.create(db_session, owner, _payload("Taken"))
        rollback = db_session.rollback

        def remove_winner():
            rollback()
            assert saved_views.delete(db_session, owner, original.id)

        with monkeypatch.context() as patch:
            patch.setattr(db_session, "rollback", remove_winner)
            with pytest.raises(saved_views.SavedViewConflict):
                saved_views.create(db_session, owner, _payload("Taken"))
        assert saved_views.list_for_user(db_session, owner) == []

    def test_raises_conflict_on_a_duplicate_name(self, db_session: Session) -> None:
        user = build_user(db_session, "conflicter")
        saved_views.create(db_session, user.id, _payload("Favorites"))

        with pytest.raises(saved_views.SavedViewConflict):
            saved_views.create(db_session, user.id, _payload("Favorites"))

        rows = db_session.exec(
            select(SavedView).where(SavedView.user_id == user.id)
        ).all()
        assert len(rows) == 1

    def test_leaves_the_session_usable_after_a_conflict(
        self, db_session: Session
    ) -> None:
        user = build_user(db_session, "recoverer")
        saved_views.create(db_session, user.id, _payload("Favorites"))
        with pytest.raises(saved_views.SavedViewConflict):
            saved_views.create(db_session, user.id, _payload("Favorites"))

        recovered = saved_views.create(db_session, user.id, _payload("Something else"))

        assert recovered.id, "the rollback left the session able to commit again"


class TestUpdate:
    def test_trims_a_renamed_name(self, db_session: Session) -> None:
        user = build_user(db_session, "rename-trimmer")
        view = saved_views.create(db_session, user.id, _payload("Before"))

        updated = saved_views.update(
            db_session, user.id, view.id, SavedViewUpdate(name="  Renamed ")
        )

        assert updated is not None
        assert updated.name == "Renamed"


class TestDelete:
    def test_reports_whether_a_delete_removed_anything(
        self, db_session: Session
    ) -> None:
        user = build_user(db_session, "reporter")
        view = saved_views.create(db_session, user.id, _payload("Temporary"))

        assert saved_views.delete(db_session, user.id, view.id) is True
        assert saved_views.delete(db_session, user.id, view.id) is False


class TestSearchHistoryView:
    def test_roundtrips_normalized_history_with_sort(self, db_session, make_user):
        from datetime import datetime, timezone

        from app.schemas.models import ModelSort

        user = make_user()
        filters = SavedViewFilters(
            q="bracket",
            printed_after=datetime(2026, 8, 1, tzinfo=timezone.utc),
            printed_before=datetime(2026, 9, 1, tzinfo=timezone.utc),
            print_duration_max_s=10800,
            print_outcome=["completed"],
            sort=ModelSort.PRINTED_DESC,
        )
        created = saved_views.create(
            db_session, user.id, SavedViewCreate(name="Recent prints", filters=filters)
        )
        loaded = saved_views.get_for_user(db_session, user.id, created.id)
        assert loaded.filters == filters
        row = db_session.get(SavedView, created.id)
        assert (
            "residual_query" not in row.filters_json
            and "ranking" not in row.filters_json
        )


class TestLibraryView:
    @pytest.mark.parametrize(
        "view",
        ["all", "grouped", "multipart"],
        ids=["everything", "grouped", "multipart-sets"],
    )
    def test_roundtrips_library_view(self, db_session, make_user, view):
        user = make_user()
        payload = SavedViewCreate(
            name="Mode", filters={"library_view": view, "sort": "name-asc"}
        )

        saved = saved_views.create(db_session, user.id, payload)

        assert saved.filters.library_view.value == view
        assert (
            saved_views.get_for_user(
                db_session, user.id, saved.id
            ).filters.library_view.value
            == view
        )

    @pytest.mark.parametrize(
        "legacy",
        [{}, {"library_view": "organized"}, {"library_view": "components"}],
        ids=["absent", "organized", "parts-only"],
    )
    def test_normalizes_legacy_stored_mode(self, db_session, make_user, legacy):
        import json

        user = make_user()
        saved = saved_views.create(db_session, user.id, _payload("Legacy", q="bracket"))
        row = db_session.get(SavedView, saved.id)
        filters = {"q": "bracket", "sort": "name-asc", **legacy}
        row.filters_json = json.dumps(filters)
        db_session.add(row)
        db_session.commit()

        loaded = saved_views.get_for_user(db_session, user.id, saved.id)

        assert loaded.filters.library_view.value == "all"
        assert loaded.filters.q == "bracket"
        assert loaded.filters.sort.value == "name-asc"

    def test_rejects_new_retired_mode(self):
        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="library_view"):
            SavedViewCreate(name="Invalid", filters={"library_view": "organized"})


def _legacy_view(db_session: Session, user_id: int, **filters: object) -> SavedView:
    """A row as releases before collection identities wrote it."""
    return save(
        db_session,
        SavedView(user_id=user_id, name="Legacy", filters_json=json.dumps(filters)),
    )


def _rename(db_session: Session, collection: Collection, path: str) -> None:
    collection.name = collection.slug = collection.path = path
    save(db_session, collection)


class TestCollectionIdentity:
    def test_follows_a_renamed_collection_past_one_that_took_its_name(
        self, db_session: Session
    ) -> None:
        user = build_user(db_session, "renamed-owner", superuser=True)
        original = build_collection(db_session, "alfa")
        view = saved_views.create(
            db_session, user.id, _payload("Alfa", collection="alfa")
        )
        _rename(db_session, original, "beta")
        build_collection(db_session, "alfa")

        loaded = saved_views.get_for_user(db_session, user.id, view.id)

        assert loaded.destination is SavedViewDestination.COLLECTION
        assert loaded.filters.collection_id == original.id
        assert loaded.filters.collection == "beta"

    def test_prefers_the_identity_over_a_stale_path(self, db_session: Session) -> None:
        user = build_user(db_session, "stale-path-owner", superuser=True)
        original = build_collection(db_session, "beta")
        build_collection(db_session, "alfa")

        view = saved_views.create(
            db_session,
            user.id,
            _payload("Alfa", collection="alfa", collection_id=original.id),
        )

        assert view.filters.collection == "beta"

    def test_asks_when_a_legacy_path_was_taken_after_the_view(
        self, db_session: Session
    ) -> None:
        user = build_user(db_session, "legacy-taken", superuser=True)
        row = _legacy_view(db_session, user.id, collection="alfa")
        build_collection(
            db_session, "alfa", created_at=row.created_at + timedelta(days=1)
        )

        loaded = saved_views.get_for_user(db_session, user.id, row.id)

        assert loaded.destination is SavedViewDestination.UNCONFIRMED
        assert loaded.filters.collection_id is None

    def test_asks_when_a_legacy_path_was_renamed_into_place(
        self, db_session: Session
    ) -> None:
        user = build_user(db_session, "legacy-renamed", superuser=True)
        other = build_collection(db_session, "gamma")
        row = _legacy_view(db_session, user.id, collection="alfa")
        _rename(db_session, other, "alfa")

        loaded = saved_views.get_for_user(db_session, user.id, row.id)

        assert loaded.destination is SavedViewDestination.UNCONFIRMED

    def test_asks_when_renaming_a_parent_gave_the_legacy_path_to_another(
        self, db_session: Session
    ) -> None:
        user = build_user(db_session, "legacy-parent", superuser=True)
        tools = build_collection(db_session, "herramientas")
        build_collection(db_session, "caja", parent=tools)
        others = build_collection(db_session, "otras")
        impostor = build_collection(db_session, "caja", parent=others)
        row = _legacy_view(db_session, user.id, collection="herramientas/caja")
        taxonomy.move_collection(db_session, tools, parent=None, name="viejas")
        taxonomy.move_collection(db_session, others, parent=None, name="herramientas")
        db_session.commit()
        assert impostor.path == "herramientas/caja"

        loaded = saved_views.get_for_user(db_session, user.id, row.id)

        assert loaded.destination is SavedViewDestination.UNCONFIRMED
        assert loaded.filters.collection_id is None

    def test_asks_about_a_legacy_path_even_when_nothing_was_edited(
        self, db_session: Session
    ) -> None:
        user = build_user(db_session, "legacy-kept", superuser=True)
        build_collection(db_session, "alfa")
        row = _legacy_view(db_session, user.id, collection="alfa")

        loaded = saved_views.get_for_user(db_session, user.id, row.id)

        assert loaded.destination is SavedViewDestination.UNCONFIRMED
        assert loaded.filters.collection == "alfa"

    def test_editing_an_unsettled_view_does_not_settle_its_path(
        self, db_session: Session
    ) -> None:
        user = build_user(db_session, "legacy-edited", superuser=True)
        build_collection(db_session, "alfa")
        row = _legacy_view(db_session, user.id, collection="alfa")

        edited = saved_views.update(
            db_session,
            user.id,
            row.id,
            SavedViewUpdate(filters=SavedViewFilters(collection="alfa", q="mount")),
        )

        assert edited.destination is SavedViewDestination.UNCONFIRMED
        assert edited.filters.q == "mount"

    def test_choosing_a_collection_settles_a_legacy_view(
        self, db_session: Session
    ) -> None:
        user = build_user(db_session, "legacy-chosen", superuser=True)
        collection = build_collection(db_session, "alfa")
        row = _legacy_view(db_session, user.id, collection="alfa", q="mount")
        chosen = SavedViewFilters(
            collection="alfa", collection_id=collection.id, q="mount"
        )
        saved_views.update(db_session, user.id, row.id, SavedViewUpdate(filters=chosen))
        _rename(db_session, collection, "beta")

        loaded = saved_views.get_for_user(db_session, user.id, row.id)

        assert loaded.destination is SavedViewDestination.COLLECTION
        assert loaded.filters.collection == "beta"

    @pytest.mark.parametrize("reason", ["trashed", "private"])
    def test_names_nothing_about_an_unreadable_collection(
        self, db_session: Session, reason: str
    ) -> None:
        user = build_user(db_session, "reader")
        collection = build_collection(db_session, "alfa")
        grant = grant_collection_role(db_session, collection, user)
        view = saved_views.create(
            db_session, user.id, _payload("Alfa", collection="alfa")
        )
        if reason == "trashed":
            collection.deleted_at = utcnow()
            save(db_session, collection)
        else:
            _rename(db_session, collection, "secret")
            db_session.delete(grant)
            db_session.commit()

        loaded = saved_views.get_for_user(db_session, user.id, view.id)

        assert loaded.destination is SavedViewDestination.UNAVAILABLE
        assert loaded.filters.collection is None
        assert loaded.filters.collection_id is None

    def test_does_not_tell_a_private_legacy_path_from_an_absent_one(
        self, db_session: Session
    ) -> None:
        user = build_user(db_session, "prober")
        build_collection(db_session, "secret")
        private = _legacy_view(db_session, user.id, collection="secret")
        private.name = "Private"
        save(db_session, private)
        absent = _legacy_view(db_session, user.id, collection="absent")

        answers = [
            saved_views.get_for_user(db_session, user.id, row.id)
            for row in (private, absent)
        ]

        assert [answer.destination for answer in answers] == [
            SavedViewDestination.UNCONFIRMED
        ] * 2

    def test_reads_a_view_without_a_collection_as_the_whole_library(
        self, db_session: Session
    ) -> None:
        user = build_user(db_session, "whole-library")

        view = saved_views.create(db_session, user.id, _payload("All", q="mount"))

        assert view.destination is SavedViewDestination.LIBRARY

    def test_refuses_to_point_a_view_at_an_unreadable_collection(
        self, db_session: Session
    ) -> None:
        user = build_user(db_session, "outsider")
        secret = build_collection(db_session, "secret")

        with pytest.raises(OperationError, match="collection_not_found"):
            saved_views.create(
                db_session, user.id, _payload("Secret", collection_id=secret.id)
            )

        assert saved_views.list_for_user(db_session, user.id) == []


class TestDocumentsView:
    def test_roundtrips_the_section_with_its_scope(self, db_session: Session) -> None:
        user = build_user(db_session, "documents-owner", superuser=True)
        collection = build_collection(db_session, "guides")

        created = saved_views.create(
            db_session,
            user.id,
            _payload(
                "Guides",
                section="documents",
                scope="all",
                collection="guides",
                q="ajuste",
            ),
        )
        loaded = saved_views.get_for_user(db_session, user.id, created.id)

        assert loaded.filters.section.value == "documents"
        assert loaded.filters.scope.value == "all"
        assert loaded.filters.q == "ajuste"
        assert loaded.filters.collection_id == collection.id
