"""An import never duplicates or overwrites a Saved View.

Saved Views are matched by name. The person's own view wins over the archive's.
"""

from __future__ import annotations

from pathlib import Path

from sqlmodel import Session, select

from app.db.models import (
    SavedView,
)
from app.modules.ingestion.library_transfer import (
    library_export,
    library_import,
)
from tests.integration.modules.ingestion.library_transfer._archives import (
    seed_library,
)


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
