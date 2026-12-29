"""Reading a slicer project's plates out of its 3MF.

Bambu Studio and its forks save each plate's name, objects and preview in the
package, and lay the plates out side by side in one build space. The viewer
shows one plate by keeping only the geometry inside that plate's rectangle, so a
wrong rectangle shows the wrong parts, or none. These tests pin the rectangles
to the slicer's own layout and to its rule for which plate an object is on.
Plates that cannot be placed with certainty keep their names and previews but
get no rectangle, since a wrong one would mislead.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from app.modules.media.three_mf_plates import (
    DeclaredPlate,
    Plate,
    PlateLayout,
    PlateLayoutError,
    PlateLayoutFailure,
    PlatePlacementIssue,
    PlateRegion,
    UnplacedPlates,
    read_image,
    read_layout,
)
from tests.factories.content import png
from tests.fixtures.three_mf_projects import (
    build_3d_builder_component_project,
    build_multi_plate_project,
)


def _write(tmp_path: Path, data: bytes) -> Path:
    path = tmp_path / "project.3mf"
    path.write_bytes(data)
    return path


def _replace_member(
    data: bytes, name: str, content: bytes, *, compression: int = zipfile.ZIP_STORED
) -> bytes:
    source = zipfile.ZipFile(io.BytesIO(data))
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for info in source.infolist():
            if info.filename != name:
                archive.writestr(info, source.read(info))
        archive.writestr(name, content, compress_type=compression)
    return output.getvalue()


def _creality_project(
    printer: object, placements: tuple[tuple[float, float], ...], *, bed: int = 260
) -> bytes:
    return build_multi_plate_project(
        names=tuple(f"Plate {index + 1}" for index in range(len(placements))),
        placements=placements,
        printable_area=("0x0", f"{bed}x0", f"{bed}x{bed}", f"0x{bed}"),
        application="Creality Print V6.3.1",
        project_settings={} if printer is None else {"printer_model": printer},
    )


class TestReadLayout:
    def test_reads_each_plates_metadata(self, tmp_path):
        path = _write(tmp_path, build_multi_plate_project())

        layout = read_layout(path)

        assert isinstance(layout, PlateLayout)
        assert layout.plates == (
            Plate(
                number=1,
                name="Main parts",
                object_count=1,
                image_member="Metadata/plate_1.png",
                region=PlateRegion(0.0, 0.0, 256.0, 256.0),
            ),
            Plate(
                number=2,
                name="Wall mount",
                object_count=1,
                image_member="Metadata/plate_2.png",
                region=PlateRegion(307.2, 0.0, 563.2, 256.0),
            ),
        )

    def test_lays_a_fifth_plate_out_on_a_second_row_below_the_first(self, tmp_path):
        # Five plates take ceil(sqrt(5)) = 3 columns; plate 4 starts row two at -Y.
        path = _write(
            tmp_path,
            build_multi_plate_project(
                names=("A", "B", "C", "D", "E"),
                placements=(
                    (128.0, 128.0),
                    (435.2, 128.0),
                    (742.4, 128.0),
                    (128.0, -179.2),
                    (435.2, -179.2),
                ),
            ),
        )

        layout = read_layout(path)

        assert isinstance(layout, PlateLayout)
        assert [vars(plate.region) for plate in layout.plates[2:4]] == [
            pytest.approx(vars(PlateRegion(614.4, 0.0, 870.4, 256.0))),
            pytest.approx(vars(PlateRegion(0.0, -307.2, 256.0, -51.2))),
        ]

    def test_offsets_each_region_by_a_bed_that_does_not_start_at_zero(self, tmp_path):
        path = _write(
            tmp_path,
            build_multi_plate_project(
                printable_area=("-10x-5", "190x-5", "190x195", "-10x195"),
                placements=((90.0, 90.0), (330.0, 90.0)),
            ),
        )

        layout = read_layout(path)

        assert isinstance(layout, PlateLayout)
        assert layout.plates[1].region == PlateRegion(230.0, -5.0, 430.0, 195.0)

    def test_accepts_a_placement_overhanging_its_plate_within_half_the_gap(
        self, tmp_path
    ):
        # The gap between 256 mm plates is 51.2 mm; 280 mm is 24 mm past plate 1.
        path = _write(
            tmp_path,
            build_multi_plate_project(placements=((280.0, 128.0), (435.2, 128.0))),
        )

        layout = read_layout(path)

        assert isinstance(layout, PlateLayout)
        assert len(layout.plates) == 2

    def test_places_the_plates_of_a_printer_whose_plate_model_outgrows_its_bed(
        self, tmp_path
    ):
        """Issue #901: the last two origins are the reporter's."""
        path = _write(
            tmp_path,
            _creality_project(
                "SPARKX i7",
                (
                    (130.0, 130.0),
                    (448.0, 130.0),
                    (766.0, 130.0),
                    (130.0, -228.8),
                    (448.0, -228.8),
                    (766.0, -228.8),
                    (102.852776, -681.918252),
                    (419.887726, -677.572841),
                ),
            ),
        )

        layout = read_layout(path)

        assert isinstance(layout, PlateLayout)
        assert [vars(plate.region) for plate in layout.plates[6:]] == [
            pytest.approx(vars(PlateRegion(0.0, -717.6, 260.0, -457.6))),
            pytest.approx(vars(PlateRegion(318.0, -717.6, 578.0, -457.6))),
        ]

    @pytest.mark.parametrize(
        ("printer", "bed", "stride"),
        [
            pytest.param("Creality K1", 220, (279.6, 297.6), id="k1"),
            pytest.param("Creality K1 Max", 300, (369.6, 393.6), id="k1-max"),
            pytest.param("Creality K2", 260, (331.2, 351.6), id="k2"),
            pytest.param("Creality CR-10 SE", 220, (324.0, 342.0), id="cr-10-se"),
        ],
    )
    def test_places_each_printers_plates_by_its_own_plate_model(
        self, tmp_path, printer, bed, stride
    ):
        near, far = 6.0, bed - 6.0
        path = _write(
            tmp_path,
            _creality_project(
                printer,
                (
                    (near, near),
                    (far + stride[0], near),
                    (near, near - stride[1]),
                    (near + stride[0], near - stride[1]),
                ),
                bed=bed,
            ),
        )

        layout = read_layout(path)

        assert isinstance(layout, PlateLayout)
        assert vars(layout.plates[3].region) == pytest.approx(
            vars(
                PlateRegion(stride[0], -stride[1], stride[0] + bed, bed - stride[1]),
            )
        )

    def test_keeps_the_beds_own_grid_when_the_build_was_saved_with_it(self, tmp_path):
        path = _write(
            tmp_path,
            _creality_project(
                "SPARKX i7",
                ((130.0, 130.0), (442.0, 130.0), (130.0, -58.0)),
            ),
        )

        layout = read_layout(path)

        assert isinstance(layout, PlateLayout)
        assert vars(layout.plates[2].region) == pytest.approx(
            vars(PlateRegion(0.0, -312.0, 260.0, -52.0))
        )

    def test_prefers_the_grid_that_holds_the_whole_object(self, tmp_path):
        path = _write(
            tmp_path,
            _creality_project(
                "SPARKX i7",
                ((130.0, 130.0), (448.0, 130.0), (130.0, -323.8)),
            ),
        )

        layout = read_layout(path)

        assert isinstance(layout, PlateLayout)
        assert vars(layout.plates[2].region) == pytest.approx(
            vars(PlateRegion(0.0, -358.8, 260.0, -98.8))
        )

    @pytest.mark.parametrize(
        "printer", [None, "Someone's Printer", ["SPARKX i7"]], ids=repr
    )
    def test_assumes_no_larger_grid_for_an_unrecognized_printer(
        self, tmp_path, printer
    ):
        path = _write(
            tmp_path,
            _creality_project(
                printer, ((130.0, 130.0), (448.0, 130.0), (130.0, -341.0))
            ),
        )

        layout = read_layout(path)

        assert isinstance(layout, UnplacedPlates)
        assert layout.issue is PlatePlacementIssue.MISMATCH

    def test_places_no_plate_when_no_known_grid_holds_the_build(self, tmp_path):
        path = _write(
            tmp_path,
            _creality_project("SPARKX i7", ((130.0, 130.0), (130.0, 130.0))),
        )

        layout = read_layout(path)

        assert isinstance(layout, UnplacedPlates)

    def test_uses_the_beds_own_grid_when_the_geometry_is_unreadable(self, tmp_path):
        data = _creality_project("SPARKX i7", ((130.0, 130.0), (442.0, 130.0)))
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            model = archive.read("3D/3dmodel.model")
        path = _write(
            tmp_path,
            _replace_member(
                data, "3D/3dmodel.model", model.replace(b'x="5"', b'x="wide"')
            ),
        )

        layout = read_layout(path)

        assert isinstance(layout, PlateLayout)
        assert layout.plates[1].region == PlateRegion(312.0, 0.0, 572.0, 260.0)

    def test_leaves_an_unnamed_plate_without_a_name(self, tmp_path):
        path = _write(tmp_path, build_multi_plate_project(names=("", "Wall mount")))

        layout = read_layout(path)

        assert layout is not None
        assert layout.plates[0].name is None

    def test_leaves_a_plate_whose_preview_is_missing_without_an_image(self, tmp_path):
        path = _write(tmp_path, build_multi_plate_project(images=False))

        layout = read_layout(path)

        assert layout is not None
        assert [plate.image_member for plate in layout.plates] == [None, None]

    def test_counts_an_empty_plate_without_reading_the_build(self, tmp_path):
        settings = """<config><plate>
            <metadata key="plater_id" value="1"/>
            <metadata key="plater_name" value="Empty"/>
        </plate></config>"""
        path = _write(tmp_path, build_multi_plate_project(model_settings=settings))

        layout = read_layout(path)

        assert layout is not None
        assert layout.plates[0].object_count == 0

    def test_has_no_layout_without_plate_metadata(self, tmp_path):
        path = _write(tmp_path, build_3d_builder_component_project())

        assert read_layout(path) is None

    def test_has_no_layout_when_the_settings_declare_no_plates(self, tmp_path):
        path = _write(
            tmp_path, build_multi_plate_project(model_settings="<config></config>")
        )

        assert read_layout(path) is None

    @pytest.mark.parametrize(
        ("origin", "cube_offset"),
        [
            pytest.param((275.2, 128.0), (160.0, 0.0), id="origin-in-the-gap"),
            pytest.param((128.0, 128.0), (307.2, 0.0), id="origin-on-plate-one"),
            pytest.param((595.0, 128.0), (-27.0, 0.0), id="reaching-past-the-edge"),
        ],
    )
    def test_places_an_object_by_its_geometry_when_the_origin_is_elsewhere(
        self, tmp_path, origin, cube_offset
    ):
        path = _write(
            tmp_path,
            build_multi_plate_project(
                placements=((128.0, 128.0), origin),
                cube_offsets=((0.0, 0.0), cube_offset),
            ),
        )

        layout = read_layout(path)

        assert isinstance(layout, PlateLayout)
        assert layout.plates[1].region == PlateRegion(307.2, 0.0, 563.2, 256.0)

    @pytest.mark.parametrize(
        "printable_area",
        [None, ("0x0", "256x0"), ("0x0", "256x0", "wide"), ("0x0", "0x0", "0x0")],
        ids=["missing", "two-points", "unparsable", "zero-area"],
    )
    def test_places_no_plate_without_a_usable_bed(self, tmp_path, printable_area):
        path = _write(
            tmp_path, build_multi_plate_project(printable_area=printable_area)
        )

        layout = read_layout(path)

        assert isinstance(layout, UnplacedPlates)
        assert layout.issue is PlatePlacementIssue.BED_UNKNOWN

    def test_keeps_the_declared_plates_when_an_object_is_off_its_plate(self, tmp_path):
        path = _write(
            tmp_path,
            build_multi_plate_project(placements=((128.0, 128.0), (128.0, 128.0))),
        )

        layout = read_layout(path)

        assert layout == UnplacedPlates(
            (
                DeclaredPlate(1, "Main parts", 1, "Metadata/plate_1.png"),
                DeclaredPlate(2, "Wall mount", 1, "Metadata/plate_2.png"),
            ),
            PlatePlacementIssue.MISMATCH,
        )

    def test_places_no_plate_when_an_object_only_touches_its_edge(self, tmp_path):
        path = _write(
            tmp_path,
            build_multi_plate_project(
                placements=((-100.0, 128.0), (435.2, 128.0)),
                cube_offsets=((95.0, 0.0), (0.0, 0.0)),
            ),
        )

        layout = read_layout(path)

        assert isinstance(layout, UnplacedPlates)

    def test_places_no_plate_when_the_doubtful_geometry_is_unreadable(self, tmp_path):
        data = build_multi_plate_project(
            placements=((128.0, 128.0), (128.0, 128.0)),
            cube_offsets=((0.0, 0.0), (307.2, 0.0)),
        )
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            model = archive.read("3D/3dmodel.model")
        path = _write(
            tmp_path,
            _replace_member(
                data, "3D/3dmodel.model", model.replace(b'x="302.2"', b'x="wide"')
            ),
        )

        layout = read_layout(path)

        assert isinstance(layout, UnplacedPlates)

    def test_places_no_plate_listing_an_object_the_build_does_not_place(self, tmp_path):
        settings = """<config><plate>
            <metadata key="plater_id" value="1"/>
            <model_instance>
              <metadata key="object_id" value="9"/>
              <metadata key="instance_id" value="0"/>
            </model_instance>
        </plate></config>"""
        path = _write(tmp_path, build_multi_plate_project(model_settings=settings))

        layout = read_layout(path)

        assert isinstance(layout, UnplacedPlates)
        assert layout.issue is PlatePlacementIssue.MISMATCH

    @pytest.mark.parametrize(
        "settings",
        [
            "<config><plate>",
            '<!DOCTYPE config [<!ENTITY x "y">]><config/>',
            '<config><plate><metadata key="plater_id" value="2"/></plate></config>',
            '<config><plate><metadata key="plater_id" value="one"/></plate></config>',
            """<config><plate>
                <metadata key="plater_id" value="1"/>
                <metadata key="plater_id" value="2"/>
            </plate></config>""",
        ],
        ids=["truncated", "dtd", "numbering-gap", "non-numeric", "duplicate-key"],
    )
    def test_refuses_malformed_plate_metadata(self, tmp_path, settings):
        path = _write(tmp_path, build_multi_plate_project(model_settings=settings))

        with pytest.raises(PlateLayoutError) as raised:
            read_layout(path)

        assert raised.value.failure is PlateLayoutFailure.MALFORMED

    def test_refuses_a_plate_name_beyond_the_stored_length(self, tmp_path):
        path = _write(
            tmp_path, build_multi_plate_project(names=("x" * 1025, "Wall mount"))
        )

        with pytest.raises(PlateLayoutError) as raised:
            read_layout(path)

        assert raised.value.failure is PlateLayoutFailure.LIMITS

    def test_refuses_bytes_that_are_not_an_archive(self, tmp_path):
        path = _write(tmp_path, b"not a zip")

        with pytest.raises(PlateLayoutError) as raised:
            read_layout(path)

        assert raised.value.failure is PlateLayoutFailure.MALFORMED

    @pytest.mark.parametrize("unit", [None, "inch"], ids=["default-mm", "inches"])
    def test_places_objects_using_the_models_length_unit(self, tmp_path, unit):
        data = build_multi_plate_project(
            placements=((5.0, 5.0), (17.0, 5.0))
            if unit == "inch"
            else ((128.0, 128.0), (435.2, 128.0))
        )
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            model = archive.read("3D/3dmodel.model")
        model = model.replace(
            b' unit="millimeter"', b' unit="inch"' if unit == "inch" else b""
        )
        path = _write(tmp_path, _replace_member(data, "3D/3dmodel.model", model))

        layout = read_layout(path)

        assert isinstance(layout, PlateLayout)
        assert [plate.object_count for plate in layout.plates] == [1, 1]
        assert layout.plates[1].region == PlateRegion(307.2, 0.0, 563.2, 256.0)

    def test_places_an_untransformed_object_at_the_origin(self, tmp_path):
        data = build_multi_plate_project(names=("Origin",), placements=((0, 0),))
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            model = archive.read("3D/3dmodel.model")
        model = model.replace(b' transform="1 0 0 0 1 0 0 0 1 0 0 0"', b"")
        path = _write(tmp_path, _replace_member(data, "3D/3dmodel.model", model))

        layout = read_layout(path)

        assert isinstance(layout, PlateLayout)
        assert layout.plates[0].object_count == 1
        assert layout.plates[0].region == PlateRegion(0.0, 0.0, 256.0, 256.0)

    @pytest.mark.parametrize(
        ("original", "replacement"),
        [
            (b'unit="millimeter"', b'unit="unknown"'),
            (b'objectid="1"', b""),
            (b'objectid="1"', b'objectid="0"'),
            (b"1 0 0 0 1 0 0 0 1 128.0 128.0 0", b"1 0 0"),
            (b"128.0 128.0 0", b"bad 128.0 0"),
            (b"128.0 128.0 0", b"nan 128.0 0"),
            (b"128.0 128.0 0", b"128.0 inf 0"),
            (b"<model unit=", b"<!DOCTYPE model><model unit="),
        ],
        ids=[
            "unknown-unit",
            "missing-object-id",
            "zero-object-id",
            "short-transform",
            "non-numeric-position",
            "nan-x",
            "infinite-y",
            "dtd",
        ],
    )
    def test_refuses_malformed_build_placements(self, tmp_path, original, replacement):
        data = build_multi_plate_project()
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            model = archive.read("3D/3dmodel.model")
        path = _write(
            tmp_path,
            _replace_member(
                data, "3D/3dmodel.model", model.replace(original, replacement)
            ),
        )

        with pytest.raises(PlateLayoutError) as raised:
            read_layout(path)

        assert raised.value.failure is PlateLayoutFailure.MALFORMED

    @pytest.mark.parametrize(
        "content",
        [
            pytest.param(b"{", id="truncated"),
            pytest.param(b"[" * 200_000 + b"]" * 200_000, id="nested-past-the-stack"),
        ],
    )
    def test_refuses_project_settings_that_are_not_json(self, tmp_path, content):
        data = _replace_member(
            build_multi_plate_project(), "Metadata/project_settings.config", content
        )
        path = _write(tmp_path, data)

        with pytest.raises(PlateLayoutError) as raised:
            read_layout(path)

        assert raised.value.failure is PlateLayoutFailure.MALFORMED

    def test_places_no_plate_when_project_settings_are_not_an_object(self, tmp_path):
        data = _replace_member(
            build_multi_plate_project(), "Metadata/project_settings.config", b"[]"
        )
        path = _write(tmp_path, data)

        layout = read_layout(path)

        assert isinstance(layout, UnplacedPlates)
        assert layout.issue is PlatePlacementIssue.BED_UNKNOWN

    def test_refuses_more_than_sixty_four_plates(self, tmp_path):
        settings = (
            "<config>"
            + "".join(
                f'<plate><metadata key="plater_id" value="{number}"/></plate>'
                for number in range(1, 66)
            )
            + "</config>"
        )
        path = _write(tmp_path, build_multi_plate_project(model_settings=settings))

        with pytest.raises(PlateLayoutError) as raised:
            read_layout(path)

        assert raised.value.failure is PlateLayoutFailure.LIMITS

    @pytest.mark.parametrize(
        ("size", "compression"),
        [(16 * 1024 * 1024 + 1, zipfile.ZIP_STORED), (64 * 1024, zipfile.ZIP_DEFLATED)],
        ids=["oversized", "compression-ratio"],
    )
    def test_bounds_settings_before_reading_them(self, tmp_path, size, compression):
        data = _replace_member(
            build_multi_plate_project(),
            "Metadata/model_settings.config",
            b" " * size,
            compression=compression,
        )
        path = _write(tmp_path, data)

        with pytest.raises(PlateLayoutError) as raised:
            read_layout(path)

        assert raised.value.failure is PlateLayoutFailure.LIMITS


class TestReadImage:
    def test_returns_the_plates_preview(self, tmp_path):
        path = _write(tmp_path, build_multi_plate_project())

        image = read_image(path, "Metadata/plate_2.png")

        assert image == png(width=5, height=4)

    @pytest.mark.parametrize(
        "member", ["3D/3dmodel.model", "Metadata/../plate_1.png", "Metadata/a/b.png"]
    )
    def test_refuses_a_member_outside_the_plate_previews(self, tmp_path, member):
        path = _write(tmp_path, build_multi_plate_project())

        with pytest.raises(PlateLayoutError):
            read_image(path, member)

    def test_refuses_a_preview_that_is_not_a_png(self, tmp_path):
        data = _replace_member(
            build_multi_plate_project(), "Metadata/plate_1.png", b"GIF89a"
        )
        path = _write(tmp_path, data)

        with pytest.raises(PlateLayoutError) as raised:
            read_image(path, "Metadata/plate_1.png")

        assert raised.value.failure is PlateLayoutFailure.MALFORMED

    def test_refuses_a_missing_preview(self, tmp_path):
        path = _write(tmp_path, build_multi_plate_project(images=False))

        with pytest.raises(PlateLayoutError) as raised:
            read_image(path, "Metadata/plate_1.png")

        assert raised.value.failure is PlateLayoutFailure.MALFORMED

    @pytest.mark.parametrize(
        ("size", "compression"),
        [(8 * 1024 * 1024 + 1, zipfile.ZIP_STORED), (64 * 1024, zipfile.ZIP_DEFLATED)],
        ids=["oversized", "compression-ratio"],
    )
    def test_bounds_preview_bytes_before_reading_them(
        self, tmp_path, size, compression
    ):
        data = _replace_member(
            build_multi_plate_project(),
            "Metadata/plate_1.png",
            b"\x89PNG\r\n\x1a\n" + b" " * (size - 8),
            compression=compression,
        )
        path = _write(tmp_path, data)

        with pytest.raises(PlateLayoutError) as raised:
            read_image(path, "Metadata/plate_1.png")

        assert raised.value.failure is PlateLayoutFailure.LIMITS

    def test_refuses_a_preview_from_a_corrupt_archive(self, tmp_path):
        path = _write(tmp_path, b"not a zip")

        with pytest.raises(PlateLayoutError) as raised:
            read_image(path, "Metadata/plate_1.png")

        assert raised.value.failure is PlateLayoutFailure.MALFORMED
