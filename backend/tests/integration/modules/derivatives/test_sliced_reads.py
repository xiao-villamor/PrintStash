"""Plate estimates and archive images describe the current sliced Artifact.

A card read asks for a few Models. Their archive images must come from those
Models' Artifacts alone, at a cost that does not grow with the catalog's other
Metadata publications.
"""

import json

import pytest
from pydantic import ValidationError

from app.db.models import DerivativeKind, DerivativeState, File, FileType
from app.modules.derivatives.kinds import recipes_for
from app.modules.derivatives.sliced_reads import meshless_archives, plate_metadata
from app.modules.media.sliced_archive import ArchiveImage
from app.schemas.plates import GcodePlateMetadata, GcodePlateMetadataRead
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


@pytest.fixture
def sliced_file(make_model, make_file) -> File:
    return make_file(
        make_model(), filename="plates.gcode.3mf", file_type=FileType.GCODE
    )


class TestPlateMetadata:
    def test_preserves_published_plate_order(
        self, db_session, sliced_file, make_derivative, sql_statements
    ):
        make_derivative(
            sliced_file,
            DerivativeKind.METADATA,
            output_json=json.dumps(
                {
                    "plate_metadata": [
                        {"number": 10, "metadata": {"estimated_time_s": 100}},
                        {"number": 2, "metadata": {"filament_weight_g": 20}},
                    ]
                }
            ),
        )
        db_session.refresh(sliced_file)

        with sql_statements.recording():
            plates = plate_metadata(db_session, sliced_file)

        assert plates == [
            GcodePlateMetadataRead(
                number=10, metadata=GcodePlateMetadata(estimated_time_s=100)
            ),
            GcodePlateMetadataRead(
                number=2, metadata=GcodePlateMetadata(filament_weight_g=20)
            ),
        ]
        assert (sql_statements.count, sql_statements.max_bound_parameters) == (1, 1)

    def test_returns_no_estimates_without_a_publication(
        self, db_session, sliced_file, sql_statements
    ):
        with sql_statements.recording():
            plates = plate_metadata(db_session, sliced_file)

        assert plates == []
        assert (sql_statements.count, sql_statements.max_bound_parameters) == (1, 1)

    @pytest.mark.parametrize(
        "output", ["{}", '{"plate_metadata": []}'], ids=["legacy", "empty"]
    )
    def test_accepts_publications_without_plate_details(
        self, db_session, sliced_file, make_derivative, sql_statements, output
    ):
        make_derivative(sliced_file, DerivativeKind.METADATA, output_json=output)
        db_session.refresh(sliced_file)

        with sql_statements.recording():
            plates = plate_metadata(db_session, sliced_file)

        assert plates == []
        assert (sql_statements.count, sql_statements.max_bound_parameters) == (1, 1)

    def test_ignores_an_obsolete_recipe(
        self, db_session, sliced_file, make_derivative, sql_statements
    ):
        make_derivative(
            sliced_file,
            DerivativeKind.METADATA,
            recipe_version=recipes_for(sliced_file)[DerivativeKind.METADATA] - 1,
            output_json="broken",
        )
        db_session.refresh(sliced_file)

        with sql_statements.recording():
            plates = plate_metadata(db_session, sliced_file)

        assert plates == []
        assert (sql_statements.count, sql_statements.max_bound_parameters) == (1, 1)

    @pytest.mark.parametrize(
        "state",
        [state for state in DerivativeState if state is not DerivativeState.READY],
        ids=lambda state: state.value,
    )
    def test_skips_unpublished_output(
        self, db_session, sliced_file, make_derivative, sql_statements, state
    ):
        make_derivative(
            sliced_file, DerivativeKind.METADATA, state=state, output_json="broken"
        )
        db_session.refresh(sliced_file)

        with sql_statements.recording():
            plates = plate_metadata(db_session, sliced_file)

        assert plates == []
        assert (sql_statements.count, sql_statements.max_bound_parameters) == (1, 1)

    @pytest.mark.parametrize(
        ("output", "error"),
        [
            pytest.param("broken", json.JSONDecodeError, id="invalid-json"),
            pytest.param("[]", AttributeError, id="non-object"),
            pytest.param('{"plate_metadata": null}', TypeError, id="null-plates"),
            pytest.param(
                '{"plate_metadata": [{"number": 1}]}',
                ValidationError,
                id="invalid-plate",
            ),
        ],
    )
    def test_surfaces_corrupt_published_output(
        self, db_session, sliced_file, make_derivative, sql_statements, output, error
    ):
        make_derivative(sliced_file, DerivativeKind.METADATA, output_json=output)
        db_session.refresh(sliced_file)

        with sql_statements.recording(), pytest.raises(error):
            plate_metadata(db_session, sliced_file)

        assert (sql_statements.count, sql_statements.max_bound_parameters) == (1, 1)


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
