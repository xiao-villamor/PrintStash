"""Archive images describe the current sliced Artifact and its latest publication."""

import json

import pytest

from app.db.models import DerivativeKind, FileType
from app.modules.derivatives.sliced_reads import meshless_archives
from app.modules.media.sliced_archive import ArchiveImage


def _publication(sha256: str, plate: int) -> str:
    return json.dumps(
        {
            "geometry": "gcode_only",
            "source_sha256": sha256,
            "archive_images": [
                {
                    "member": f"Metadata/plate_{plate}.png",
                    "plate": plate,
                    "media_type": "image/png",
                }
            ],
        }
    )


class TestMeshlessArchives:
    def test_projects_images_from_the_newest_recipe(
        self, db_session, make_model, make_file, make_derivative
    ):
        model = make_model()
        file = make_file(
            model, filename="plates.gcode.3mf", file_type=FileType.THREE_MF
        )
        for recipe in (1, 2):
            make_derivative(
                file,
                DerivativeKind.METADATA,
                recipe_version=recipe,
                output_json=_publication(file.sha256, recipe),
            )

        assert meshless_archives(db_session, [model.id]) == {
            file.id: (
                model.id,
                file.sha256,
                (ArchiveImage("Metadata/plate_2.png", 2, "image/png"),),
            )
        }

    @pytest.mark.parametrize("file_type", [FileType.THREE_MF, FileType.GCODE])
    def test_does_not_project_images_of_replaced_bytes(
        self, db_session, make_model, make_file, make_derivative, file_type
    ):
        model = make_model()
        file = make_file(model, file_type=file_type)
        make_derivative(
            file, DerivativeKind.METADATA, output_json=_publication("b" * 64, 1)
        )

        assert meshless_archives(db_session, [model.id]) == {}
