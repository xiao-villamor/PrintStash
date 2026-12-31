"""The rules `saved_views` enforces that the router cannot show.

Ownership scoping lives here, in every query, and the router only ever sees its result:
`get_for_user`, `update` and `delete` all answer "not yours" the same way as "does not
exist", which is what lets the API return 404 without leaking that a view belongs to
someone else. The unique constraint is per user, and a violated one has to leave the
session usable — the service rolls back and raises `SavedViewConflict` rather than
letting an `IntegrityError` poison the request's transaction.
"""

from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.db.models import SavedView
from app.db.stored_ids import stored_id
from app.modules.library import saved_views
from app.schemas.saved_views import SavedViewCreate, SavedViewFilters, SavedViewUpdate
from tests.factories import build_user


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
