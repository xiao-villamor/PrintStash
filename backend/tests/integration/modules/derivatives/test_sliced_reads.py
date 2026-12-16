"""Archive images describe the current sliced Artifact and its latest publication.

A card read asks for a few Models. Their archive images must come from those
Models' Artifacts alone, at a cost that does not grow with the catalog's other
Metadata publications.
"""

import json

import pytest

from app.db.models import DerivativeKind, FileType
from app.modules.derivatives.sliced_reads import meshless_archives
from app.modules.media.sliced_archive import ArchiveImage
from tests.fakes.sqlite_work import query_plans, sqlite_work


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

    def test_projects_only_the_requested_models_archives(
        self, db_session, make_model, make_file, make_derivative
    ):
        requested, other = make_model(), make_model()
        files = {}
        for model in (requested, other):
            file = make_file(
                model, filename="plates.gcode.3mf", file_type=FileType.THREE_MF
            )
            make_derivative(
                file, DerivativeKind.METADATA, output_json=_publication(file.sha256, 1)
            )
            files[model.id] = file.id

        assert list(meshless_archives(db_session, [requested.id])) == [
            files[requested.id]
        ]

    # PrintStash never gathers statistics, but an operator may ANALYZE a vault.
    @pytest.mark.usefixtures("no_planner_statistics")
    @pytest.mark.parametrize(
        "analyzed", [False, True], ids=["without-statistics", "after-analyze"]
    )
    def test_work_stays_flat_as_unrelated_publications_grow(
        self, db_session, make_model, make_file, make_derivative, analyzed
    ):
        model = make_model()
        file = make_file(
            model, filename="plates.gcode.3mf", file_type=FileType.THREE_MF
        )
        make_derivative(
            file, DerivativeKind.METADATA, output_json=_publication(file.sha256, 1)
        )

        def read() -> tuple[int, list[str]]:
            if analyzed:
                db_session.connection().exec_driver_sql("ANALYZE")
            db_session.commit()
            with query_plans(db_session) as plans, sqlite_work(db_session) as work:
                assert list(meshless_archives(db_session, [model.id])) == [file.id]
            return work.instructions, plans

        small, _ = read()
        for _ in range(400):
            other = make_file(
                make_model(), filename="mesh.3mf", file_type=FileType.THREE_MF
            )
            make_derivative(
                other,
                DerivativeKind.METADATA,
                output_json=json.dumps(
                    {"geometry": "mesh", "source_sha256": other.sha256}
                ),
            )
        large, plans = read()

        assert not [plan for plan in plans if "kind_recipe_state" in plan], plans
        assert large <= max(1000, small * 2)
