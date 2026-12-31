"""An import never duplicates or overwrites a Saved View.

Saved Views are matched by name. The person's own view wins over the archive's.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    Collection,
    SavedView,
    User,
)
from app.db.stored_ids import stored_id
from app.modules.ingestion.library_transfer import (
    library_export,
    library_import,
)
from app.modules.ingestion.library_transfer import saved_views as transfer
from app.modules.library import saved_views
from app.schemas.saved_views import (
    SavedViewCreate,
    SavedViewDestination,
    SavedViewFilters,
    SavedViewRead,
    SavedViewUpdate,
)
from tests.factories import build_collection, build_user
from tests.integration.modules.ingestion.library_transfer._archives import (
    seed_library,
)


def _rename(db_session: Session, collection: Collection, path: str) -> None:
    collection.slug = collection.path = path
    db_session.add(collection)
    db_session.commit()


def _exported_view(db_session: Session) -> tuple[User, Collection, list[dict]]:
    """One view of `alfa` in its archive form, no longer stored here."""
    user = build_user(db_session, "exporter", superuser=True)
    collection = build_collection(db_session, "alfa")
    view = saved_views.create(
        db_session,
        stored_id(user),
        SavedViewCreate(
            name="Alfa", filters=SavedViewFilters(collection="alfa", q="mount")
        ),
    )
    rows = transfer.export_saved_views(db_session, user)
    saved_views.delete(db_session, stored_id(user), view.id)
    return user, collection, rows


def _imported_view(db_session: Session, user: User, row: dict) -> SavedViewRead:
    transfer.import_saved_views(db_session, user, [row])
    [view] = saved_views.list_for_user(db_session, stored_id(user))
    return view


class TestImportSavedViews:
    def test_library_import_skips_existing_saved_view_by_name(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path
    ) -> None:
        user, _model, _file_row = seed_library(db_session, tmp_path)
        db_session.add(SavedView(user_id=user.id, name="My View", filters_json="{}"))
        db_session.commit()

        archive_path = library_export.create_archive(db_session, user)
        try:
            library_import.import_archive(db_session, archive_path, user)
            views = db_session.exec(
                select(SavedView).where(
                    SavedView.user_id == user.id, SavedView.name == "My View"
                )
            ).all()
            assert len(views) == 1
        finally:
            archive_path.unlink(missing_ok=True)

    def test_returns_to_the_same_collection_after_its_rename(
        self, db_session: Session
    ) -> None:
        user, collection, [row] = _exported_view(db_session)
        _rename(db_session, collection, "beta")
        build_collection(db_session, "alfa")

        saved = _imported_view(db_session, user, row)

        assert saved.destination is SavedViewDestination.COLLECTION
        assert saved.filters.collection_id == collection.id
        assert saved.filters.collection == "beta"

    @pytest.mark.parametrize(
        "proof",
        [None, {"epoch": "another-library"}, {"created_at": "2001-01-01T00:00:00"}],
        ids=["older-archive", "other-library", "reused-id"],
    )
    def test_asks_again_when_only_the_path_matches(
        self, db_session: Session, proof: dict[str, str] | None
    ) -> None:
        user, _collection, [row] = _exported_view(db_session)
        if proof is None:
            del row["collection_identity"]
        else:
            row["collection_identity"].update(proof)

        saved = _imported_view(db_session, user, row)

        assert saved.destination is SavedViewDestination.UNCONFIRMED
        assert saved.filters.collection == "alfa"
        assert saved.filters.collection_id is None

    def test_ignores_a_local_id_among_the_filters(self, db_session: Session) -> None:
        user, collection, [row] = _exported_view(db_session)
        del row["collection_identity"]
        row["filters"]["collection_id"] = collection.id

        saved = _imported_view(db_session, user, row)

        assert saved.destination is SavedViewDestination.UNCONFIRMED

    def test_does_not_open_a_collection_the_importer_cannot_read(
        self, db_session: Session
    ) -> None:
        _user, _collection, [row] = _exported_view(db_session)

        saved = _imported_view(db_session, build_user(db_session, "outsider"), row)

        assert saved.destination is SavedViewDestination.UNAVAILABLE
        assert saved.filters.collection is None

    def test_choosing_a_collection_settles_an_imported_view(
        self, db_session: Session
    ) -> None:
        user, collection, [row] = _exported_view(db_session)
        del row["collection_identity"]
        saved = _imported_view(db_session, user, row)

        settled = saved_views.update(
            db_session,
            stored_id(user),
            saved.id,
            SavedViewUpdate(
                filters=saved.filters.model_copy(
                    update={"collection_id": collection.id}
                )
            ),
        )

        assert settled.destination is SavedViewDestination.COLLECTION


class TestExportSavedViews:
    def test_carries_no_local_id_among_the_filters(self, db_session: Session) -> None:
        _user, _collection, [row] = _exported_view(db_session)

        assert row["filters"] == {"collection": "alfa", "q": "mount"}

    def test_leaves_out_a_view_whose_collection_is_gone(
        self, db_session: Session
    ) -> None:
        user, collection, _rows = _exported_view(db_session)
        saved_views.create(
            db_session,
            stored_id(user),
            SavedViewCreate(name="Again", filters=SavedViewFilters(collection="alfa")),
        )
        collection.deleted_at = utcnow()
        db_session.add(collection)
        db_session.commit()

        assert transfer.export_saved_views(db_session, user) == []
