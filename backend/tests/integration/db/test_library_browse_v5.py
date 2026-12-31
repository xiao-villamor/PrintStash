"""Derived mesh measurements advance the geometry revision, not the catalog's.

Measuring a large library writes a bounding box, volume and triangle count for
every mesh, for hours. Each write moved the catalog revision, so every open view
re-read its pages and no continuation lived long enough to scroll. Only a view
filtered by measured extent depends on those columns.
"""

import pytest
from sqlalchemy import text
from sqlmodel import Session

from app.db import library_browse_v5
from app.db.models import FileType
from app.modules.library.model_views.browse import revision
from app.schemas.library_browse import BrowseRevisionRead
from tests.factories import library


def _authority(session: Session) -> BrowseRevisionRead:
    session.commit()
    return revision(session)


@pytest.fixture
def measured(db_session: Session) -> int:
    model = library.build_model(db_session)
    file = library.build_file(db_session, model, file_type=FileType.STL)
    library.build_metadata(db_session, file)
    db_session.commit()
    return int(file.id)


class TestMeasurements:
    @pytest.mark.parametrize(
        "assignment",
        [
            "bbox_x_mm=10, bbox_y_mm=20, bbox_z_mm=30",
            "triangle_count=1200",
            "volume_state='measured', volume_mm3=100, "
            "volume_method='mesh_surface_integral', volume_not_calculated_cause=NULL",
        ],
        ids=["extent", "triangles", "volume"],
    )
    def test_a_measurement_advances_only_the_geometry_revision(
        self, db_session: Session, measured: int, assignment: str
    ) -> None:
        before = _authority(db_session)

        db_session.execute(
            text(f"UPDATE metadata SET {assignment} WHERE file_id=:id"),
            {"id": measured},
        )

        after = _authority(db_session)
        assert after.browse_revision == before.browse_revision
        assert after.authorization_revision == before.authorization_revision
        assert after.geometry_revision != before.geometry_revision

    def test_rewriting_the_same_measurement_advances_nothing(
        self, db_session: Session, measured: int
    ) -> None:
        db_session.execute(
            text("UPDATE metadata SET bbox_x_mm=10 WHERE file_id=:id"),
            {"id": measured},
        )
        before = _authority(db_session)

        db_session.execute(
            text("UPDATE metadata SET bbox_x_mm=10 WHERE file_id=:id"),
            {"id": measured},
        )

        assert _authority(db_session) == before


class TestListingChanges:
    @pytest.mark.parametrize(
        "assignment",
        [
            "material_type='PETG'",
            "estimated_time_s=3600",
            "slicer_name='OrcaSlicer'",
        ],
        ids=["material", "duration", "slicer"],
    )
    def test_a_sliced_fact_advances_only_the_catalog_revision(
        self, db_session: Session, measured: int, assignment: str
    ) -> None:
        before = _authority(db_session)

        db_session.execute(
            text(f"UPDATE metadata SET {assignment} WHERE file_id=:id"),
            {"id": measured},
        )

        after = _authority(db_session)
        assert after.browse_revision != before.browse_revision
        assert after.geometry_revision == before.geometry_revision

    def test_an_edit_beside_a_measurement_advances_both(
        self, db_session: Session, measured: int
    ) -> None:
        before = _authority(db_session)

        db_session.execute(
            text(
                "UPDATE metadata SET bbox_x_mm=5, material_type='PLA' WHERE file_id=:id"
            ),
            {"id": measured},
        )

        after = _authority(db_session)
        assert after.browse_revision != before.browse_revision
        assert after.geometry_revision != before.geometry_revision

    @pytest.mark.parametrize("action", ["insert", "delete"])
    def test_a_metadata_row_appearing_or_leaving_advances_the_catalog_revision(
        self, db_session: Session, action: str
    ) -> None:
        file = library.build_file(
            db_session, library.build_model(db_session), file_type=FileType.STL
        )
        if action == "delete":
            library.build_metadata(db_session, file)
        before = _authority(db_session)

        if action == "insert":
            library.build_metadata(db_session, file)
        else:
            db_session.execute(
                text("DELETE FROM metadata WHERE file_id=:id"), {"id": file.id}
            )

        assert _authority(db_session).browse_revision != before.browse_revision


class TestDowngrade:
    def test_uninstalling_restores_v1_then_reinstalling_replaces_it(
        self, db_session: Session, measured: int
    ) -> None:
        try:
            library_browse_v5.uninstall(db_session.connection())
            assert not library_browse_v5.installed(db_session.connection())
            before = _authority(db_session)
            db_session.execute(
                text("UPDATE metadata SET bbox_x_mm=7 WHERE file_id=:id"),
                {"id": measured},
            )
            assert _authority(db_session).browse_revision != before.browse_revision

            library_browse_v5.install(db_session.connection())
            assert library_browse_v5.installed(db_session.connection())
            before = _authority(db_session)
            db_session.execute(
                text("UPDATE metadata SET bbox_x_mm=8 WHERE file_id=:id"),
                {"id": measured},
            )
            assert _authority(db_session).browse_revision == before.browse_revision
        finally:
            # DDL is not rolled back; the shared database must end on v5.
            library_browse_v5.install(db_session.connection())
            db_session.commit()

    def test_the_revision_row_recovers_when_cleared(
        self, db_session: Session, measured: int
    ) -> None:
        db_session.execute(text("DELETE FROM library_revision"))

        db_session.execute(
            text("UPDATE metadata SET bbox_x_mm=9 WHERE file_id=:id"), {"id": measured}
        )

        assert _authority(db_session).geometry_revision.endswith(":1")
