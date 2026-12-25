"""Model cards can show a newer mesh than the one providing their dimensions.

A partial measurement must never mix axes across revisions or borrow dimensions
from a trashed file or a Model outside the requested page.
"""

from app.db.models import FileType
from app.modules.library.model_views.projections import mesh_facts


class TestMeshFacts:
    def test_pairs_the_latest_live_mesh_with_the_last_complete_extent(
        self, db_session, make_model, make_file
    ) -> None:
        model = make_model()
        other = {"bbox_x_mm": 7, "bbox_y_mm": 8, "bbox_z_mm": 9}
        make_file(model, file_type=FileType.STL, metadata=other)
        extent = {"bbox_x_mm": 1, "bbox_y_mm": 2, "bbox_z_mm": 3}
        make_file(model, file_type=FileType.STL, metadata=extent)
        latest = make_file(
            model, file_type=FileType.STL, metadata={"bbox_x_mm": 4, "bbox_y_mm": 5}
        )
        make_file(model, file_type=FileType.STL, trashed=True, metadata=other)
        make_file(model, file_type=FileType.GCODE, metadata=other)
        make_file(make_model(), file_type=FileType.STL, metadata=other)

        meshes, boxes = mesh_facts(db_session, {model.id: model.active_design_version_id})

        assert meshes == {model.id: latest.id}
        assert {key: box.model_dump() for key, box in boxes.items()} == {
            model.id: {"x_mm": 1, "y_mm": 2, "z_mm": 3}
        }
