"""Several real meshes become one 3MF that other readers accept."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from app.modules.media import arranged_3mf
from app.modules.media.arranged_3mf import ArrangedPart, MeshBounds, MeshInput
from app.modules.media.canonical_3mf import SourceFormat
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError
from app.modules.media.scene_measurements import measure_scene
from app.modules.media.three_mf_scene import read_scene
from tests.factories.geometry import tetrahedron, three_mf
from tests.factories.meshes import box_stl, exported_items

pytestmark = pytest.mark.usefixtures("native_3mf")
OUTPUT_BYTES = 1 << 20


def _at(x: float, y: float) -> arranged_3mf.Transform:
    return ((1, 0, 0, x), (0, 1, 0, y), (0, 0, 1, 0))


@pytest.fixture
def source(tmp_path: Path):
    def write(
        data: bytes, name: str, source_format: SourceFormat = SourceFormat.STL
    ) -> MeshInput:
        path = tmp_path / name
        path.write_bytes(data)
        return MeshInput(path, source_format, hashlib.sha256(data).hexdigest())

    return write


class TestMeasure:
    def test_reads_the_bounds_of_every_source(self, source, tmp_path):
        box = source(box_stl(20, 30, 40, origin=(-5, 7, 2)), "box.stl")
        project = source(
            three_mf(
                meshes={1: tetrahedron()},
                build=((1, None), (1, "1 0 0 0 1 0 0 0 1 100 0 0")),
            ),
            "project.3mf",
            SourceFormat.THREE_MF,
        )

        measured = arranged_3mf.measure([box, project], workspace=tmp_path)

        assert measured == [
            MeshBounds((-5, 7, 2), (15, 37, 42)),
            MeshBounds((0, 0, 0), (110, 20, 30)),
        ]

    def test_names_the_source_it_could_not_read(self, source, tmp_path):
        broken = source(b"not a mesh", "broken.stl")
        box = source(box_stl(1, 1, 1), "box.stl")

        measured = arranged_3mf.measure([broken, box], workspace=tmp_path)

        assert measured == [
            ThumbnailFailureReason.INVALID_SOURCE,
            MeshBounds((0, 0, 0), (1, 1, 1)),
        ]


class TestPrepare:
    def test_a_strict_reader_accepts_names_with_markup(self, source, tmp_path):
        import lib3mf

        name = 'Leg <A> & "B" é 盖子'
        part = ArrangedPart(source(box_stl(1, 2, 3), "leg.stl"), name, (_at(0, 0),))

        with arranged_3mf.prepare(
            [part], workspace=tmp_path, output_bytes=OUTPUT_BYTES
        ) as package:
            data = package.read()

        model = lib3mf.get_wrapper().CreateModel()
        reader = model.QueryReader("3mf")
        reader.SetStrictModeActive(True)
        reader.ReadFromBuffer(data)
        assert reader.GetWarningCount() == 0
        objects = model.GetMeshObjects()
        assert objects.MoveNext()
        assert objects.GetCurrentMeshObject().GetName() == name

    def test_the_library_reads_back_the_same_scale(self, source, tmp_path):
        part = ArrangedPart(
            source(box_stl(20, 30, 40), "box.stl"), "Box", (_at(10, 10), _at(50, 10))
        )

        with arranged_3mf.prepare(
            [part], workspace=tmp_path, output_bytes=OUTPUT_BYTES
        ) as package:
            data = package.read()
        exported = tmp_path / "exported.3mf"
        exported.write_bytes(data)

        assert [item.size for item in exported_items(data)] == [(20, 30, 40)] * 2
        reopened = measure_scene(read_scene(exported))
        assert reopened.bounds_min == pytest.approx((10, 10, 0))
        assert reopened.bounds_max == pytest.approx((70, 40, 40))

    def test_a_full_bed_of_copies_passes_the_request(self, source, tmp_path):
        """A thousand transforms are longer than one command argument may be."""
        copies = tuple(
            _at(index % 40 * 6.123456789, index // 40 * 7.123456789)
            for index in range(1000)
        )
        part = ArrangedPart(source(box_stl(5, 5, 5), "pin.stl"), "Pin", copies)

        with arranged_3mf.prepare(
            [part], workspace=tmp_path, output_bytes=OUTPUT_BYTES
        ) as package:
            assert len(exported_items(package.read())) == 1000

    def test_stops_at_the_disk_it_was_given(self, source, tmp_path):
        part = ArrangedPart(source(box_stl(1, 1, 1), "box.stl"), "Box", (_at(0, 0),))

        with (
            pytest.raises(MeshWorkerError) as refused,
            arranged_3mf.prepare([part], workspace=tmp_path, output_bytes=256),
        ):
            pass

        assert refused.value.reason is ThumbnailFailureReason.RESOURCE_LIMIT
