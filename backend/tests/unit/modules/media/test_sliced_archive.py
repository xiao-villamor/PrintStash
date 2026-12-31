"""Inspect toolpath-only 3MF metadata and select its embedded preview images."""

from pathlib import Path
from zipfile import ZipFile

import pytest

from app.modules.media.preview_contracts import PreviewImageKind
from app.modules.media.sliced_archive import (
    ArchiveImage,
    SlicedGeometry,
    inspect_sliced_archive,
    read_archive_image,
    read_plate_filaments,
)
from app.modules.media.three_mf_preview import EmbeddedGcodeError
from tests.factories.content import png
from tests.fixtures.three_mf_projects import build_sliced_project


def _sliced(tmp_path: Path, entries: dict[str, str | bytes], plates=(1,)) -> Path:
    path = tmp_path / "sliced.gcode.3mf"
    path.write_bytes(build_sliced_project(plate_numbers=plates))
    with ZipFile(path, "a") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return path


class TestReadPlateFilaments:
    @pytest.mark.parametrize(
        "project",
        [
            pytest.param("{", id="truncated"),
            pytest.param("[" * 200_000 + "]" * 200_000, id="nested-past-the-stack"),
        ],
    )
    def test_keeps_plate_filaments_without_readable_project_settings(
        self, tmp_path, project
    ):
        path = _sliced(
            tmp_path,
            {
                "Metadata/project_settings.config": project,
                "Metadata/slice_info.config": """<config><plate>
                    <metadata key="index" value="1"/>
                    <filament id="1" type="PLA" color="#FFFFFF" used_g="3.5"/>
                </plate></config>""",
            },
        )

        count, plates = read_plate_filaments(path)

        assert count is None
        assert [len(filaments) for filaments in plates.values()] == [1]


class TestInspectSlicedArchive:
    @pytest.mark.parametrize(
        "model", [None, "<broken>", "<metadata/>", "<model><mesh/></model>"]
    )
    def test_requires_a_metadata_only_model_part(self, tmp_path, model):
        path = _sliced(tmp_path, {} if model is None else {"3D/3dmodel.model": model})

        assert inspect_sliced_archive(path) is None

    def test_requires_embedded_gcode(self, tmp_path):
        path = _sliced(tmp_path, {"3D/3dmodel.model": "<model/>"}, plates=())

        assert inspect_sliced_archive(path) is None

    def test_preserves_single_plate_estimates(self, tmp_path):
        path = _sliced(
            tmp_path,
            {
                "3D/3dmodel.model": "<model/>",
                "Metadata/slice_info.config": """<config><plate>
                    <metadata key="index" value="3"/>
                    <metadata key="prediction" value="22.5"/>
                    <metadata key="weight" value="0"/>
                </plate></config>""",
            },
            plates=(3,),
        )

        result = inspect_sliced_archive(path)

        assert result is not None
        assert result.metadata == {
            "estimated_time_s": 22,
            "filament_weight_g": 0.0,
            "printer_model": None,
            "nozzle_diameter_mm": None,
        }
        assert result.plate_metadata == [{"number": 3, "metadata": result.metadata}]

    @pytest.mark.parametrize(
        ("prediction", "expected"),
        [("2147483647.4", 2147483647), ("2147483647.5", None), ("2147483648", None)],
    )
    def test_bounds_rounded_plate_duration(self, tmp_path, prediction, expected):
        path = _sliced(
            tmp_path,
            {
                "3D/3dmodel.model": "<model/>",
                "Metadata/slice_info.config": f"""<config><plate>
                    <metadata key="index" value="1"/>
                    <metadata key="prediction" value="{prediction}"/>
                    <metadata key="weight" value="12"/>
                </plate></config>""",
            },
        )

        result = inspect_sliced_archive(path)

        assert result is not None
        assert result.metadata["estimated_time_s"] == expected
        assert result.metadata["filament_weight_g"] == 12
        assert result.plate_metadata == [{"number": 1, "metadata": result.metadata}]

    def test_omits_matching_estimates_from_the_summary(self, tmp_path):
        plates = "".join(
            f"""<plate>
                <metadata key="index" value="{number}"/>
                <metadata key="prediction" value="60"/>
                <metadata key="weight" value="5"/>
                <metadata key="nozzle_diameters" value="0.4"/>
            </plate>"""
            for number in (3, 1)
        )
        path = _sliced(
            tmp_path,
            {
                "3D/3dmodel.model": "<model/>",
                "Metadata/slice_info.config": f"<config>{plates}</config>",
            },
            plates=(1, 3),
        )

        result = inspect_sliced_archive(path)

        assert result is not None
        assert result.metadata == {"printer_model": None, "nozzle_diameter_mm": 0.4}

    def test_reports_shared_printer_without_aggregating_plate_estimates(self, tmp_path):
        path = _sliced(
            tmp_path,
            {
                "3D/3dmodel.model": "<model/>",
                "Metadata/slice_info.config": """<config>
                    <plate>
                      <metadata key="index" value="1"/>
                      <metadata key="prediction" value="23.7"/>
                      <metadata key="weight" value="2.5"/>
                      <metadata key="printer_model_id" value="P1S"/>
                      <metadata key="nozzle_diameters" value="0.4"/>
                    </plate>
                    <plate>
                      <metadata key="index" value="3"/>
                      <metadata key="prediction" value="2147483648"/>
                      <metadata key="weight" value="NaN"/>
                      <metadata key="printer_model_id" value="P1S"/>
                      <metadata key="nozzle_diameters" value="0.6"/>
                    </plate>
                    <plate><metadata key="prediction" value="80"/></plate>
                </config>""",
            },
            plates=(1, 3),
        )

        result = inspect_sliced_archive(path)

        assert result is not None
        assert result.geometry == SlicedGeometry.GCODE_ONLY
        assert result.metadata == {"printer_model": "P1S"}
        assert result.plate_metadata == [
            {
                "number": 1,
                "metadata": {
                    "estimated_time_s": 24,
                    "filament_weight_g": 2.5,
                    "printer_model": "P1S",
                    "nozzle_diameter_mm": 0.4,
                },
            },
            {
                "number": 3,
                "metadata": {
                    "estimated_time_s": None,
                    "filament_weight_g": None,
                    "printer_model": "P1S",
                    "nozzle_diameter_mm": 0.6,
                },
            },
        ]

    def test_chooses_photos_followed_by_the_best_preview_for_each_sliced_plate(
        self, tmp_path
    ):
        photo = "Auxiliaries/Model Pictures/cover.png"
        plate = "Metadata/plate_1.png"
        path = _sliced(
            tmp_path,
            {
                "3D/3dmodel.model": "<model/>",
                photo: png(),
                "Auxiliaries/Model Pictures/mislabeled.jpeg": png(),
                "Auxiliaries/Model Pictures/damaged.png": b"not an image",
                "Auxiliaries/Model Pictures/empty.png": b"",
                "Metadata/top_1.png": png(),
                plate: png(),
                "Metadata/pick_1.png": png(width=2, height=2),
                "Metadata/plate_2.png": png(),
                "Metadata/thumbnail.png": png(),
                "README.txt": "Sliced project",
            },
        )

        result = inspect_sliced_archive(path)

        assert result is not None
        assert [
            (image.member, image.plate, image.image_kind) for image in result.images
        ] == [
            (photo, None, PreviewImageKind.PHOTO),
            (plate, 1, PreviewImageKind.SLICER_RENDER),
        ]
        assert read_archive_image(path, result.images[0]) == png()

    def test_falls_back_to_the_largest_archive_thumbnail(self, tmp_path):
        thumbnail = "Auxiliaries/.thumbnails/large.png"
        path = _sliced(
            tmp_path,
            {
                "3D/3dmodel.model": "<model/>",
                "Metadata/thumbnail.png": png(width=2, height=2),
                thumbnail: png(),
            },
        )

        result = inspect_sliced_archive(path)

        assert result is not None
        assert result.images == (ArchiveImage(thumbnail, None, "image/png"),)


class TestReadArchiveImage:
    @pytest.mark.parametrize(
        ("name", "reason"),
        [
            ("missing.png", "embedded_gcode_not_found"),
            ("empty.png", "embedded_gcode_archive_too_large"),
        ],
    )
    def test_rejects_unavailable_image_members(self, tmp_path, name, reason):
        path = _sliced(tmp_path, {"empty.png": b""})

        with pytest.raises(EmbeddedGcodeError, match=f"^{reason}$"):
            read_archive_image(path, ArchiveImage(name, None, "image/png"))
