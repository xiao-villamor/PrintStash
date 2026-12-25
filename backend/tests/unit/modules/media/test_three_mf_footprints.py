"""Measuring where an object of a 3MF build stands.

A plate is only trusted when the slicer's rule holds for every object on it, and
that rule goes by extent. A footprint that is wrong, or that reads as "nothing
there" when the geometry was unreadable, would attach parts to the wrong plate.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from app.core.config import _overlay
from app.modules.media import three_mf_footprints as footprints
from app.modules.media.three_mf_footprints import (
    BuildInstance,
    Footprint,
    UnmeasurableFootprint,
)

CORE = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
PRODUCTION = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06"
IDENTITY = "1 0 0 0 1 0 0 0 1"
QUARTER_TURN = "0 1 0 -1 0 0 0 0 1"
MESH = """<mesh><vertices>
  <vertex x="0" y="0" z="0"/><vertex x="20" y="0" z="0"/><vertex x="0" y="5" z="1e1"/>
</vertices><triangles><triangle v1="0" v2="1" v3="2"/></triangles></mesh>"""


def _model(resources: str, build: str = "", *, unit: str = "millimeter") -> str:
    return (
        f'<model unit="{unit}" xmlns="{CORE}" xmlns:p="{PRODUCTION}">'
        f"<resources>{resources}</resources><build>{build}</build></model>"
    )


def _measure(
    tmp_path: Path, root: str, *instances: BuildInstance, **parts: str
) -> dict[BuildInstance, Footprint]:
    path = tmp_path / "project.3mf"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("3D/3dmodel.model", root)
        for name, content in parts.items():
            archive.writestr(f"3D/Objects/{name}.model", content)
    with zipfile.ZipFile(path) as archive:
        return footprints.measure(archive, frozenset(instances))


class TestMeasure:
    def test_measures_an_object_where_the_build_places_it(self, tmp_path):
        root = _model(
            f'<object id="1">{MESH}</object>',
            f'<item objectid="1" transform="{IDENTITY} 100 200 0"/>',
        )

        measured = _measure(tmp_path, root, BuildInstance(1, 0))

        assert measured == {BuildInstance(1, 0): Footprint(100, 200, 120, 205)}

    def test_measures_each_instance_of_an_object_apart(self, tmp_path):
        root = _model(
            f'<object id="1">{MESH}</object>',
            f'<item objectid="1"/><item objectid="1" transform="{IDENTITY} 50 0 0"/>',
        )

        measured = _measure(tmp_path, root, BuildInstance(1, 0), BuildInstance(1, 1))

        assert measured == {
            BuildInstance(1, 0): Footprint(0, 0, 20, 5),
            BuildInstance(1, 1): Footprint(50, 0, 70, 5),
        }

    def test_composes_a_component_transform_with_its_items(self, tmp_path):
        root = _model(
            f"""<object id="1">{MESH}</object><object id="2"><components>
              <component objectid="1" transform="{IDENTITY} 10 0 0"/>
            </components></object>""",
            f'<item objectid="2" transform="{QUARTER_TURN} 100 0 0"/>',
        )

        measured = _measure(tmp_path, root, BuildInstance(2, 0))

        assert measured == {BuildInstance(2, 0): Footprint(95, 10, 100, 30)}

    def test_covers_every_component_of_an_object(self, tmp_path):
        root = _model(
            f"""<object id="1">{MESH}</object><object id="2"><components>
              <component objectid="1"/>
              <component objectid="1" transform="{IDENTITY} 0 40 0"/>
            </components></object>""",
            '<item objectid="2"/>',
        )

        measured = _measure(tmp_path, root, BuildInstance(2, 0))

        assert measured == {BuildInstance(2, 0): Footprint(0, 0, 20, 45)}

    def test_reads_geometry_from_a_production_part_in_its_own_unit(self, tmp_path):
        root = _model(
            """<object id="2"><components>
              <component p:path="/3D/Objects/part.model" objectid="1"/>
            </components></object>""",
            f'<item objectid="2" transform="{IDENTITY} 100 0 0"/>',
        )
        part = _model(f'<object id="1">{MESH}</object>', unit="centimeter")

        measured = _measure(tmp_path, root, BuildInstance(2, 0), part=part)

        assert measured == {BuildInstance(2, 0): Footprint(100, 0, 300, 50)}

    def test_reads_an_object_longer_than_one_window(self, tmp_path, monkeypatch):
        monkeypatch.setattr(footprints.package, "_CHUNK_BYTES", 64)
        root = _model(
            f'<object id="1">{MESH}</object><object id="2">{MESH}</object>',
            f'<item objectid="2" transform="{IDENTITY} 7 0 0"/>',
        )

        measured = _measure(tmp_path, root, BuildInstance(2, 0))

        assert measured == {BuildInstance(2, 0): Footprint(7, 0, 27, 5)}

    @pytest.mark.parametrize(
        ("resources", "build"),
        [
            pytest.param(f'<object id="1">{MESH}</object>', "", id="not-built"),
            pytest.param("", '<item objectid="1"/>', id="missing-object"),
            pytest.param('<object id="1"/>', '<item objectid="1"/>', id="no-geometry"),
            pytest.param(
                f'<object id="1">{MESH}</object><object id="1">{MESH}</object>',
                '<item objectid="1"/>',
                id="duplicate-object",
            ),
            pytest.param(
                '<object id="1"><components><component objectid="1"/></components></object>',
                '<item objectid="1"/>',
                id="cycle",
            ),
            pytest.param(
                '<object id="1"><mesh><vertices><vertex y="0" x="0" z="0"/></vertices></mesh></object>',
                '<item objectid="1"/>',
                id="unfamiliar-vertex",
            ),
            pytest.param(
                '<object id="1"><mesh><vertices><vertex x="nan" y="0" z="0"/></vertices></mesh></object>',
                '<item objectid="1"/>',
                id="non-finite-vertex",
            ),
            pytest.param(
                f'<object id="1">{MESH}</object>',
                '<item objectid="1" transform="1 0 0"/>',
                id="short-transform",
            ),
            pytest.param(
                '<object id="1"><components><component p:path="/3D/gone.model" objectid="1"/></components></object>',
                '<item objectid="1"/>',
                id="missing-part",
            ),
        ],
    )
    def test_refuses_an_object_it_cannot_measure(self, tmp_path, resources, build):
        with pytest.raises(UnmeasurableFootprint):
            _measure(tmp_path, _model(resources, build), BuildInstance(1, 0))

    @pytest.mark.parametrize("limit", ["MAX_PLACED_VERTICES", "MAX_PLACED_MESHES"])
    def test_refuses_work_beyond_its_limits(self, tmp_path, monkeypatch, limit):
        monkeypatch.setattr(footprints, limit, 1)
        root = _model(
            f"""<object id="1">{MESH}</object><object id="2"><components>
              <component objectid="1"/><component objectid="1"/>
            </components></object>""",
            '<item objectid="2"/>',
        )

        with pytest.raises(UnmeasurableFootprint):
            _measure(tmp_path, root, BuildInstance(2, 0))

    def test_refuses_parts_beyond_the_configured_model_size(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setitem(_overlay, "mesh_3mf_max_xml_mb", 0)
        root = _model(f'<object id="1">{MESH}</object>', '<item objectid="1"/>')

        with pytest.raises(UnmeasurableFootprint):
            _measure(tmp_path, root, BuildInstance(1, 0))
