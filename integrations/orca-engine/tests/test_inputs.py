"""Only the verified source geometry at the editor’s exact poses may reach Orca."""

import hashlib
import json
import struct
from pathlib import Path

import pytest
from presets import ascii_mesh, mesh

from orca_engine.errors import Code, Refusal
from orca_engine.inputs import prepare_inputs
from orca_engine.profiles import load_profile

MESH = mesh()
POSE = {"source": 0, "x": 0, "y": 0, "rx": 0, "ry": 0, "rz": 0, "scale": 100}


def bounds(path: Path):
    vertices = [
        tuple(facet[i : i + 3])
        for facet in struct.iter_unpack("<12f2x", path.read_bytes()[84:])
        for i in [3, 6, 9]
    ]
    return [(min(axis), max(axis)) for axis in zip(*vertices, strict=True)]


@pytest.fixture
def plate(tmp_path, bundle):
    (tmp_path / "model.stl").write_bytes(mesh())
    profile = load_profile(bundle).apply({"brim_type": "no_brim"})

    def stage(
        *, objects=None, source=MESH, extras=(), profile=profile, validate_only=False
    ):
        for index, data in enumerate(extras, 1):
            (tmp_path / f"extra-{index}.stl").write_bytes(data)
        hashes = [hashlib.sha256(data).hexdigest() for data in [source, *extras]]
        dest = None if validate_only else tmp_path / "inputs"
        prepare_inputs(
            tmp_path, hashes, [POSE] if objects is None else objects, profile, dest
        )
        return dest

    return stage


class TestPrepareInputs:
    def test_stages_transformed_plate(self, plate):
        dest = plate(objects=[POSE | {"x": 10, "y": -5, "rz": 90, "scale": 50}])

        assert bounds(dest / "object-0.stl") == [(65, 75), (57.5, 62.5), (0, 15)]

    def test_applies_xyz_rotation_order(self, plate):
        dest = plate(objects=[POSE | {"rx": 90, "ry": 90, "rz": 90}])

        assert bounds(dest / "object-0.stl") == [(45, 75), (55, 75), (0, 10)]

    def test_keeps_individual_objects(self, plate):
        dest = plate(
            objects=[POSE | {"x": -20}, POSE | {"x": 20}, POSE | {"source": 1}],
            extras=[mesh(15, 10, 5)],
        )

        assert bounds(dest / "object-0.stl") == [(35, 45), (55, 75), (0, 30)]
        assert bounds(dest / "object-1.stl") == [(75, 85), (55, 75), (0, 30)]
        assert bounds(dest / "object-2.stl") == [(52.5, 67.5), (60, 70), (0, 5)]

    def test_stages_the_approved_settings(self, plate, bundle):
        profile = load_profile(bundle).apply({"wall_loops": 5})

        dest = plate(profile=profile)

        assert json.loads((dest / "process.json").read_bytes()) == profile.process
        assert json.loads((dest / "machine.json").read_bytes()) == profile.machine
        assert json.loads((dest / "filament.json").read_bytes()) == profile.filament

    def test_accepts_exact_bed_envelope(self, plate, tmp_path):
        source = mesh(120, 130, 140)
        (tmp_path / "model.stl").write_bytes(source)

        dest = plate(source=source)

        assert bounds(dest / "object-0.stl") == [(0, 120), (0, 130), (0, 140)]

    def test_accepts_exact_spacing(self, plate):
        dest = plate(objects=[POSE, POSE | {"x": 12}])

        assert (dest / "object-1.stl").is_file()

    def test_accepts_valid_ascii(self, plate, tmp_path):
        source = ascii_mesh()
        (tmp_path / "model.stl").write_bytes(source)

        dest = plate(source=source)

        assert bounds(dest / "object-0.stl") == [(55, 65), (55, 75), (0, 30)]

    def test_checks_only_scaled_dimensions(self, plate, tmp_path):
        source = mesh(200, 40, 160)
        (tmp_path / "model.stl").write_bytes(source)

        dest = plate(source=source, objects=[POSE | {"scale": 50}])

        assert bounds(dest / "object-0.stl") == [(10, 110), (55, 75), (0, 80)]

    @pytest.mark.parametrize(
        "source",
        [
            b"",
            bytes(84),
            bytes(80) + struct.pack("<I", 2_000_001),
            mesh()[:-1],
            mesh(height=float("nan")),
            mesh(depth=0),
            ascii_mesh().replace(b"endfacet", b""),
            ascii_mesh() + b"G1 X2",
            ascii_mesh().replace(b"1e1", b"NaN"),
            ascii_mesh().replace(b"1e1", b"2e100"),
            b"solid part\n" + b" " * 2049 + b"\nendsolid part",
        ],
        ids=[
            "missing",
            "empty",
            "too-many",
            "truncated",
            "non-finite",
            "flat",
            "incomplete-ascii",
            "trailing-ascii",
            "nan-ascii",
            "huge-ascii",
            "long-line",
        ],
    )
    def test_rejects_invalid_mesh(self, plate, tmp_path, source):
        (tmp_path / "model.stl").write_bytes(source)

        with pytest.raises(Refusal) as error:
            plate(source=source)

        assert error.value.code == Code.INVALID_SOURCE

    def test_rejects_source_link(self, plate, tmp_path):
        source = tmp_path / "model.stl"
        other = tmp_path / "other.stl"
        source.rename(other)
        source.symlink_to(other)

        with pytest.raises(Refusal, match="regular file"):
            plate()

    def test_rejects_stale_source(self, plate, tmp_path):
        (tmp_path / "model.stl").write_bytes(mesh(height=20))

        with pytest.raises(Refusal, match="changed"):
            plate()

    @pytest.mark.parametrize(
        "objects",
        [
            [],
            [POSE] * 17,
            [POSE | {"source": 1}],
            [POSE | {"source": False}],
            [POSE | {"x": 55.01}],
            [POSE | {"y": -55.01}],
            [POSE | {"scale": 0}],
            [POSE | {"scale": 500}],
            [POSE | {"x": float("nan")}],
            [POSE | {"rz": 36001}],
            [POSE | {"file": "/tmp/other.stl"}],
            [POSE, POSE | {"x": 11.999}],
        ],
        ids=[
            "empty",
            "too-many",
            "missing-source",
            "bool",
            "outside-x",
            "outside-y",
            "zero-scale",
            "too-tall",
            "nan",
            "angle",
            "injected-path",
            "overlap",
        ],
    )
    def test_rejects_invalid_layout(self, plate, objects):
        with pytest.raises(Refusal) as error:
            plate(objects=objects, validate_only=True)

        assert error.value.code == Code.INVALID_PLATE

    def test_reserves_brim(self, plate, bundle):
        profile = load_profile(bundle).apply(
            {"brim_type": "outer_only", "brim_width": 3}
        )

        with pytest.raises(Refusal, match="volume"):
            plate(objects=[POSE | {"x": 54}], profile=profile)

    def test_reserves_skirt(self, plate, bundle):
        profile = load_profile(bundle).apply({"brim_type": "no_brim", "skirt_loops": 3})

        with pytest.raises(Refusal, match="volume"):
            plate(objects=[POSE | {"x": 54}], profile=profile)

    def test_reserves_excluded_region(self, plate, bundle):
        machine = bundle / "machine.json"
        value = json.loads(machine.read_bytes())
        machine.write_text(
            json.dumps(value | {"bed_exclude_area": ["0x0", "30x0", "30x20", "0x20"]})
        )

        with pytest.raises(Refusal, match="exclusion"):
            plate(objects=[POSE | {"x": -40, "y": -40}], profile=load_profile(bundle))

    def test_preserves_existing_destination(self, plate, tmp_path):
        directory = tmp_path / "inputs"
        directory.mkdir()
        original = directory / "process.json"
        original.write_bytes(b"original")

        with pytest.raises(Refusal):
            plate()

        assert original.read_bytes() == b"original"

    def test_bounds_oversize_source(self, plate, tmp_path):
        with (tmp_path / "model.stl").open("wb") as stream:
            stream.truncate(50 * 1024**2 + 1)

        with pytest.raises(Refusal, match="size limit"):
            plate()

    def test_rejects_rotated_flat_source(self, plate, tmp_path):
        source = mesh(height=0)
        (tmp_path / "model.stl").write_bytes(source)

        with pytest.raises(Refusal) as error:
            plate(source=source, objects=[POSE | {"rx": 43, "ry": 29}])

        assert error.value.code == Code.INVALID_SOURCE
