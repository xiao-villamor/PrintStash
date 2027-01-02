"""Import preserves physical project data without passing an uploaded project to a slicer.

The browser and the job must see identical parts. A stale digest, unsafe package
or ambiguous placement must never turn into a different printable model.
"""

import errno
import hashlib
import io
import json
import stat
import struct
import zipfile
from contextlib import contextmanager
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.errors import OperationError
from app.db.models import FileType
from app.modules.media import mesh_isolation
from app.modules.slicing import imports
from tests.factories.content import zip_bytes
from tests.factories.geometry import expanding_three_mf, tetrahedron, three_mf
from tests.factories.slicing import slice_plan
from tests.paths import FIXTURES_DIR

MODEL = "3D/3dmodel.model"
SETTINGS = "Metadata/project_settings.config"
LAYOUT = "Metadata/model_settings.config"
PROJECTS = FIXTURES_DIR / "project-conversion"


def _inspect(source: Path, directory: Path, file_type: FileType = FileType.THREE_MF):
    return imports.inspect_source(
        source,
        file_type=file_type,
        source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
        directory=directory,
    )


def _project(directory: Path, data: bytes):
    source = directory / "project.3mf"
    source.write_bytes(data)
    return source


def _entries():
    with zipfile.ZipFile(io.BytesIO(three_mf())) as original:
        return {name: original.read(name) for name in original.namelist()}


def _unsafe(attack):
    entries = _entries()
    if attack == "traversal":
        entries["../escaped"] = b"no"
    if attack == "external":
        entries["_rels/.rels"] = entries["_rels/.rels"].replace(
            b'Target="/3D/', b'TargetMode="External" Target="https://invalid.local/3D/'
        )
    if attack == "duplicate":
        entries[MODEL.lower()] = entries[MODEL]
    if attack == "doctype":
        entries[MODEL] = (
            b'<!DOCTYPE model [<!ENTITY x SYSTEM "file:///missing">]>' + entries[MODEL]
        )
    if attack == "bomb":
        entries["Metadata/image.png"] = bytes(1024 * 1024)
    if attack == "link":
        stream = io.BytesIO(zip_bytes(entries))
        with zipfile.ZipFile(stream, "a") as archive:
            link = zipfile.ZipInfo("Metadata/link")
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(link, "../escaped")
        return stream.getvalue()
    return zip_bytes(entries)


class TestInspectSource:
    def test_reads_a_single_process_value_in_a_slicer_array(self, tmp_path):
        project = {
            "initial_layer_speed": ["38"],
            "default_acceleration": ["500"],
            "inner_wall_speed": ["50", "75"],
            "fan_min_speed": ["30"],
        }
        source = _project(
            tmp_path, three_mf(extras={SETTINGS: json.dumps(project).encode()})
        )

        result = _inspect(source, tmp_path)

        assert result.manifest.settings == {
            "initial_layer_speed": 38,
            "expert": {"default_acceleration": 500},
        }
        assert "import_settings" in result.manifest.warnings

    def test_imports_valid_flat_expert_process_keys(self, tmp_path):
        project = {
            "initial_layer_print_height": "0.24",
            "top_surface_pattern": "concentric",
            "inner_wall_acceleration": "0",
            "outer_wall_acceleration": "99",
            "support_on_build_plate_only": "1",
            "ironing_flow": "15%",
            "ironing_spacing": "1.01",
            "fan_min_speed": ["30", "50"],
            "fan_max_speed": "45",
            "expert": {"ironing_flow": 99, "post_process": "never"},
        }
        source = _project(
            tmp_path, three_mf(extras={SETTINGS: json.dumps(project).encode()})
        )

        result = _inspect(source, tmp_path)

        assert result.manifest.settings == {
            "expert": {
                "initial_layer_print_height": 0.24,
                "top_surface_pattern": "concentric",
                "inner_wall_acceleration": 0,
                "support_on_build_plate_only": True,
                "ironing_flow": 15,
            }
        }
        assert "import_settings" in result.manifest.warnings
        assert "never" not in result.manifest.model_dump_json()

    @pytest.mark.parametrize(
        "altered",
        [
            {"post_process": "never"},
            {"fan_max_speed": 55},
            {"initial_layer_print_height": 0.125},
            {"outer_wall_acceleration": 99},
        ],
    )
    def test_blocks_untrusted_expert_manifest(self, tmp_path, altered):
        source = _project(tmp_path, three_mf())
        manifest = _inspect(source, tmp_path).manifest.model_dump(mode="json")
        manifest["settings"]["expert"] = altered

        with pytest.raises(ValidationError):
            imports.ImportManifest.model_validate(manifest)

    def test_rechecks_the_project_receipt(self, tmp_path, monkeypatch):
        source = _project(tmp_path, three_mf(extras={"records": b"metadata"}))
        imported = _inspect(source, tmp_path)
        plan = slice_plan(1, 2, 3, imported.manifest.source_sha256)
        approved = imports.receipt(imported.manifest, acknowledged=True)
        monkeypatch.setattr(imports, "inspect_source", lambda *args, **kwargs: imported)

        for project, code in (
            (None, "slicing_invalid_source"),
            (
                approved.model_copy(update={"acknowledged": False}),
                "slicing_project_review",
            ),
            (approved.model_copy(update={"parts": ("0" * 64,)}), "slicing_stale"),
            (
                approved.model_copy(update={"manifest_sha256": "0" * 64}),
                "slicing_stale",
            ),
        ):
            request = plan.model_copy(update={"project": project})
            with pytest.raises(OperationError, match=code):
                imports.checked_parts(request, source, tmp_path)

        request = plan.model_copy(update={"project": approved})
        assert imports.checked_parts(request, source, tmp_path) == imported.parts

    def test_surfaces_storage_pressure(self, tmp_path, monkeypatch):
        source = _project(tmp_path, three_mf())

        def full(*args, **kwargs):
            raise OSError(errno.ENOSPC, "No storage available")

        monkeypatch.setattr(mesh_isolation, "prepared_worker_result", full)

        with pytest.raises(OperationError, match="storage_capacity_exceeded"):
            _inspect(source, tmp_path)

        assert list(tmp_path.iterdir()) == [source]

    def test_skips_unsupported_source_formats(self, tmp_path):
        source = _project(tmp_path, three_mf())

        with pytest.raises(OperationError, match="slicing_import_unsupported"):
            _inspect(source, tmp_path, FileType.STL)

        assert list(tmp_path.iterdir()) == [source]

    @pytest.mark.parametrize(
        "subtype,expected",
        [
            ("parameter_modifier", "modifier"),
            ("modifier_part", "modifier"),
            ("negative_part", "negative"),
            ("support_blocker", None),
        ],
    )
    def test_keeps_only_representable_modifiers(self, tmp_path, subtype, expected):
        from trimesh.creation import box

        modifier = box((2, 4, 6)) if expected else tetrahedron()
        layout = (
            '<config><object id="3"><part id="1" subtype="normal_part"/>'
            f'<part id="2" subtype="{subtype}">'
            '<metadata key="wall_loops" value="4"/></part></object></config>'
        )
        source = _project(
            tmp_path,
            three_mf(
                meshes={1: box((20, 20, 20)), 2: modifier},
                assemblies={3: [(1, None), (2, "1 0 0 0 1 0 0 0 1 1 2 3")]},
                build=((3, None),),
                extras={LAYOUT: layout.encode()},
            ),
        )

        result = _inspect(source, tmp_path)

        assert result.manifest.parts[0].triangles == 12
        (item,) = result.manifest.plates[0].objects
        if expected is None:
            assert not item.modifiers
            assert "import_modifiers" in result.manifest.warnings
        else:
            (volume,) = item.modifiers
            assert "import_modifiers" not in result.manifest.warnings
            assert volume.kind == expected
            assert (volume.x, volume.y, volume.z) == (1, 2, 13)
            assert (volume.width, volume.depth, volume.height) == (2, 4, 6)
            if volume.kind == "modifier":
                assert volume.overrides == {"wall_loops": 4}

    @pytest.mark.parametrize("defect", ["open", "split", "inverted", "winding"])
    def test_warns_about_a_broken_box(self, tmp_path, defect):
        from trimesh.creation import box

        modifier = box((2, 4, 6))
        if defect == "open":
            modifier.faces[0] = modifier.faces[1]
        elif defect == "split":
            modifier.unmerge_vertices()
        elif defect == "inverted":
            modifier.invert()
        else:
            modifier.faces[0] = modifier.faces[0, ::-1]
        layout = (
            b'<config><object id="3"><part id="1" subtype="normal_part"/>'
            b'<part id="2" subtype="negative_part"/></object></config>'
        )
        source = _project(
            tmp_path,
            three_mf(
                meshes={1: box((20, 20, 20)), 2: modifier},
                assemblies={3: [(1, None), (2, None)]},
                build=((3, None),),
                extras={LAYOUT: layout},
            ),
        )

        manifest = _inspect(source, tmp_path).manifest

        assert not manifest.plates[0].objects[0].modifiers
        assert "import_modifiers" in manifest.warnings
        assert manifest.requires_confirmation

    @pytest.mark.parametrize("detail", ["custom", "unreferenced", "paint", "bed"])
    def test_reports_ignored_project_metadata(self, tmp_path, detail):
        entries = _entries()
        warning = "import_metadata"
        if detail == "custom":
            entries[MODEL] = entries[MODEL].replace(
                b"<item ", b'<item xmlns:a="urn:custom" a:feature="private" '
            )
        elif detail == "unreferenced":
            entries["3D/ignored.model"] = entries[MODEL]
        elif detail == "paint":
            entries[MODEL] = entries[MODEL].replace(
                b"<triangle ", b'<triangle paint_color="private" '
            )
            warning = "import_materials"
        else:
            entries[SETTINGS] = b'{"printable_area":["private"]}'
            warning = "import_settings"
        source = _project(tmp_path, zip_bytes(entries))

        result = _inspect(source, tmp_path)

        assert result.manifest.requires_confirmation
        assert warning in result.manifest.warnings
        assert "private" not in result.manifest.model_dump_json()

    def test_maps_standard_material_extensions(self, tmp_path):
        entries = _entries()
        entries[MODEL] = (
            entries[MODEL]
            .replace(
                b"<model ",
                b'<model requiredextensions="m" xmlns:m="http://schemas.microsoft.com/3dmanufacturing/material/2015/02" ',
            )
            .replace(
                b'<object id="1"',
                b'<m:colorgroup id="2"><m:color color="#f1018b"/>'
                b'<m:color color="#32cdf8"/></m:colorgroup>'
                b'<object id="1" pid="2" pindex="1"',
            )
            .replace(b"<triangle ", b'<triangle p1="0" p2="1" p3="0" ', 1)
        )

        project = _inspect(_project(tmp_path, zip_bytes(entries)), tmp_path).manifest

        assert [f.color for f in project.filaments] == ["#F1018B", "#32CDF8"]
        (item,) = project.plates[0].objects
        assert item.filament == 2
        assert not item.colors
        assert "import_materials" in project.warnings

    @pytest.mark.parametrize("change", ["content", "link", "source"])
    def test_rejects_output_tampering(self, tmp_path, monkeypatch, change):
        source = _project(tmp_path, three_mf())
        original = mesh_isolation.prepared_worker_result

        @contextmanager
        def altered(*args, **kwargs):
            with original(*args, **kwargs) as result:
                _, staging = result
                part = staging / "0.stl"
                if change == "content":
                    part.write_bytes(bytes(part.stat().st_size))
                elif change == "link":
                    part.unlink()
                    part.symlink_to(source)
                else:
                    source.write_bytes(b"changed")
                yield result

        monkeypatch.setattr(mesh_isolation, "prepared_worker_result", altered)

        with pytest.raises(OperationError, match="slicing_(invalid_source|stale)"):
            _inspect(source, tmp_path)

        assert list(tmp_path.iterdir()) == [source]

    @pytest.mark.parametrize("case", ["signature", "external"])
    def test_refuses_unsafe_step(self, tmp_path, case):
        source = tmp_path / "input.stp"
        data = (FIXTURES_DIR / "cascadio_material.stp").read_bytes()
        if case == "external":
            data = data.replace(
                b"DATA;", b"DATA;\n#999999=EXTERNAL_SOURCE('file:///private');", 1
            )
        else:
            data = b"not STEP"
        source.write_bytes(data)

        with pytest.raises(
            OperationError, match="slicing_(invalid_source|import_unsupported)"
        ):
            _inspect(source, tmp_path, FileType.STEP)

        assert list(tmp_path.iterdir()) == [source]

    def test_accepts_the_maximum_number_of_instances(self, tmp_path):
        items = tuple((1, f"1 0 0 0 1 0 0 0 1 {i * 12} 0 0") for i in range(16))
        source = _project(tmp_path, three_mf(build=items))

        result = _inspect(source, tmp_path)

        assert len(result.parts) == 1
        assert [item.x for item in result.manifest.plates[0].objects] == list(
            range(-90, 91, 12)
        )

    @pytest.mark.parametrize(
        "detail", ["property", "mesh", "extension", "degenerate", "extruders"]
    )
    def test_rejects_ambiguous_mesh_data(self, tmp_path, detail):
        entries = _entries()
        if detail == "property":
            entries[MODEL] = entries[MODEL].replace(
                b'<object id="1"',
                b'<basematerials id="2"><base name="Blue" displaycolor="#0011AA"/>'
                b'</basematerials><object id="1" pid="2" pindex="1"',
            )
        elif detail == "mesh":
            entries[MODEL] = entries[MODEL].replace(b"</mesh>", b"</mesh><mesh/>")
        elif detail == "extension":
            entries[MODEL] = entries[MODEL].replace(
                b"<model ", b'<model xmlns:x="urn:unknown" requiredextensions="x" '
            )
        elif detail == "degenerate":
            entries[MODEL] = entries[MODEL].replace(b'v2="2"', b'v2="0"', 1)
        else:
            entries[SETTINGS] = json.dumps({"filament_type": ["PLA"] * 5}).encode()
        source = _project(tmp_path, zip_bytes(entries))

        with pytest.raises(
            OperationError, match="slicing_(invalid_source|import_unsupported)"
        ):
            _inspect(source, tmp_path)

        assert list(tmp_path.iterdir()) == [source]

    def test_preserves_assignments_across_plates(self, tmp_path):
        declared = "".join(
            f'<plate><metadata key="plater_id" value="{i}"/>'
            f'<metadata key="wall_loops" value="{i + 1}"/>'
            '<model_instance><metadata key="object_id" value="1"/>'
            f'<metadata key="instance_id" value="{i - 1}"/></model_instance></plate>'
            for i in range(1, 17)
        )
        source = _project(
            tmp_path,
            three_mf(
                build=((1, None),) * 16,
                extras={LAYOUT: f"<config>{declared}</config>".encode()},
            ),
        )

        result = _inspect(source, tmp_path)

        assert len(result.manifest.plates) == 16
        assert len(result.parts) == 1
        assert all(p.objects[0].source == 0 for p in result.manifest.plates)
        assert result.manifest.plates[0].settings == {"wall_loops": 2}
        assert result.manifest.plates[1].settings == {"wall_loops": 3}
        assert "import_placement" in result.manifest.warnings

    @pytest.mark.parametrize("fixture", ["orca-2.5.3.3mf", "bambu-02.09.02.65.3mf"])
    def test_keeps_the_saved_project_layout(self, tmp_path, fixture):
        source = PROJECTS / fixture

        result = _inspect(source, tmp_path)
        replay = _inspect(source, tmp_path)

        project = result.manifest
        assert replay.manifest.model_dump_json() == project.model_dump_json()
        assert project.format == "3mf"
        assert project.units == "millimeter"
        assert project.printer_model == "Bambu Lab X1 Carbon"
        assert project.nozzle_mm == 0.4
        assert project.settings["layer_height"] == 0.2
        assert project.settings["sparse_infill_density"] == 21
        assert [(f.material, f.color) for f in project.filaments] == [
            ("PLA", "#FFAA00"),
            ("PLA", "#00C5D8"),
        ]
        assert [(p.number, p.name) for p in project.plates] == [
            (1, "Assembly"),
            (2, "Spare"),
        ]
        first, second = project.plates
        (assembly,) = first.objects
        (rotated,) = second.objects
        assert (assembly.x, assembly.y) == pytest.approx((0, 0))
        assert (rotated.x, rotated.y) == pytest.approx((-31.2, -13))
        assert assembly.overrides == {"wall_loops": 5}
        assert rotated.overrides == {"wall_loops": 4}
        assert rotated.filament == 2
        assert assembly.colors
        assert assembly.supports
        assert project.requires_confirmation
        assert "import_settings" in project.warnings
        assert "import_metadata" in project.warnings
        assert [(p.width, p.depth, p.height) for p in project.parts] == [
            (14, 12, 12),
            (12, 14, 8),
        ]
        assert [p.sha256 for p in project.parts] == [
            hashlib.sha256(path.read_bytes()).hexdigest() for path in result.parts
        ]
        assert [path.read_bytes() for path in replay.parts] == [
            path.read_bytes() for path in result.parts
        ]

    def test_converts_a_standard_build_to_millimetres(self, tmp_path):
        transform = "1 0 0 0 1 0 0 0 1 12 0 0"
        source = _project(
            tmp_path, three_mf(unit="inch", build=((1, None), (1, transform)))
        )

        result = _inspect(source, tmp_path)

        (part,) = result.manifest.parts
        assert (part.width, part.depth, part.height) == pytest.approx((254, 508, 762))
        (plate,) = result.manifest.plates
        left, right = plate.objects
        assert left.source == right.source == 0
        assert (left.x, right.x) == pytest.approx((-152.4, 152.4))
        (path,) = result.parts
        assert path.stat().st_size == part.size_bytes == 84 + 50 * 4
        assert struct.unpack_from("<I", path.read_bytes(), 80) == (4,)

    def test_honors_the_step_face_budget(self, tmp_path, monkeypatch):
        from app.core.config import _overlay

        monkeypatch.setitem(_overlay, "mesh_max_render_triangles", 1)
        source = FIXTURES_DIR / "cascadio_material.stp"

        with pytest.raises(OperationError, match="slicing_import_limit"):
            _inspect(source, tmp_path, FileType.STEP)

        assert list(tmp_path.iterdir()) == []

    def test_rejects_a_step_surface(self, tmp_path):
        solid = (FIXTURES_DIR / "cascadio_material.stp").read_bytes()
        surface = (
            solid.replace(
                b"ADVANCED_BREP_SHAPE_REPRESENTATION",
                b"MANIFOLD_SURFACE_SHAPE_REPRESENTATION",
            )
            .replace(
                b"MANIFOLD_SOLID_BREP('Part 1',#104)",
                b"SHELL_BASED_SURFACE_MODEL('Part 1',(#104))",
            )
            .replace(
                b"CLOSED_SHELL('',(#98,#99,#100,#101,#102,#103))",
                b"OPEN_SHELL('',(#98,#99,#100,#101,#102))",
            )
        )
        source = tmp_path / "surface.step"
        source.write_bytes(surface)

        with pytest.raises(OperationError, match="slicing_invalid_source"):
            _inspect(source, tmp_path, FileType.STEP)

        assert list(tmp_path.iterdir()) == [source]

    def test_tessellates_a_step_solid_in_millimetres(self, tmp_path):
        source = FIXTURES_DIR / "cascadio_material.stp"

        result = _inspect(source, tmp_path, FileType.STEP)

        (part,) = result.manifest.parts
        assert result.manifest.format == "step"
        assert "import_step" in result.manifest.warnings
        assert max(part.width, part.depth, part.height) > 10
        assert part.triangles > 0
        assert part.sha256 == hashlib.sha256(result.parts[0].read_bytes()).hexdigest()

    def test_restores_standard_material_properties(self, tmp_path):
        entries = _entries()
        entries[MODEL] = (
            entries[MODEL]
            .replace(
                b'<object id="1"',
                b'<basematerials id="2"><base name="Blue" displaycolor="#0011AAFF"/>'
                b'<base name="Lime" displaycolor="#33AA00"/></basematerials>'
                b'<object id="1" pid="2" pindex="0"',
            )
            .replace(b"<triangle ", b'<triangle pid="2" p1="1" ', 1)
        )
        source = _project(tmp_path, zip_bytes(entries))

        result = _inspect(source, tmp_path)

        assert [item.color for item in result.manifest.filaments] == [
            "#0011AA",
            "#33AA00",
        ]
        (placed,) = result.manifest.plates[0].objects
        (selection,) = placed.colors
        assert (selection.first, selection.last, selection.filament) == (0, 0, 2)

    def test_never_forwards_untrusted_project_actions(self, tmp_path):
        settings = {
            "wall_loops": "7",
            "bottom_shell_layers": "99",
            "layer_height": "0.171",
            "support_type": "not a support",
            "post_process": "do-not-transfer",
            "machine_start_gcode": "do-not-transfer",
        }
        source = _project(
            tmp_path,
            three_mf(
                extras={
                    SETTINGS: json.dumps(settings).encode(),
                    "notes.txt": b"private",
                }
            ),
        )

        result = _inspect(source, tmp_path)

        assert result.manifest.settings == {"wall_loops": 7}
        assert "do-not-transfer" not in result.manifest.model_dump_json()
        assert result.manifest.requires_confirmation
        assert {"import_settings", "import_metadata"} <= set(result.manifest.warnings)

    def test_binds_the_original_artifact_digest(self, tmp_path):
        source = _project(tmp_path, three_mf())

        with pytest.raises(OperationError, match="slicing_stale"):
            imports.inspect_source(
                source,
                file_type=FileType.THREE_MF,
                source_sha256="0" * 64,
                directory=tmp_path,
            )

        assert list(tmp_path.iterdir()) == [source]

    @pytest.mark.parametrize(
        "attack", ["traversal", "external", "link", "duplicate", "doctype", "bomb"]
    )
    def test_rejects_unsafe_packages(self, tmp_path, attack):
        source = _project(tmp_path, _unsafe(attack))

        with pytest.raises(
            OperationError, match="slicing_(invalid_source|import_limit)"
        ):
            _inspect(source, tmp_path)

        assert list(tmp_path.iterdir()) == [source]

    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param(three_mf(unit="parsec"), id="unit"),
            pytest.param(
                three_mf(build=((1, "1 0 0 0 nan 0 0 0 1 0 0 0"),)), id="nonfinite"
            ),
            pytest.param(
                three_mf(build=((1, "1 0 0 0 0 0 0 0 1 0 0 0"),)), id="singular"
            ),
            pytest.param(expanding_three_mf(), id="exponential"),
            pytest.param(three_mf(build=((1, None),) * 17), id="too-many-objects"),
            pytest.param(
                three_mf(
                    extras={
                        LAYOUT: b'<config><plate><metadata key="plater_id" value="1"/><model_instance><metadata key="object_id" value="72"/><metadata key="instance_id" value="0"/></model_instance></plate></config>'
                    }
                ),
                id="unknown-plate-instance",
            ),
        ],
    )
    def test_refuses_an_invalid_build(self, tmp_path, payload):
        source = _project(tmp_path, payload)

        with pytest.raises(
            OperationError,
            match="slicing_(invalid_source|import_unsupported|import_limit)",
        ):
            _inspect(source, tmp_path)

        assert list(tmp_path.iterdir()) == [source]
