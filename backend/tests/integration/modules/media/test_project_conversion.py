"""The native slicer project converter as its worker and producer call it."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile

import pytest

from app.modules.media import project_conversion, project_report
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.project_conversion import (
    ConversionFailure,
    ProjectConversionError,
)
from app.modules.media.three_mf_profile import ProjectSlicer, read_profile, read_slicer
from tests.fixtures.three_mf_projects import (
    build_bambu_project,
    build_orca_project,
    build_sliced_project,
)
from tests.paths import FIXTURES_DIR

LIMITS = {"max_memory_bytes": 256 << 20, "timeout_seconds": 60.0}
SETTINGS = "Metadata/project_settings.config"

pytestmark = pytest.mark.usefixtures("native_3mf")


def members(payload: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def converted(tmp_path, payload: bytes, slicer: ProjectSlicer) -> bytes:
    source = tmp_path / "project.3mf"
    source.write_bytes(payload)
    destination = tmp_path / "converted.3mf"
    project_conversion.write(
        source,
        slicer,
        destination,
        max_output_bytes=project_conversion.output_limit(len(payload)),
        **LIMITS,
    )
    return destination.read_bytes()


class TestWrite:
    def test_rewrites_orca_settings_for_bambu_studio(self, tmp_path):
        source = build_orca_project()

        result = converted(tmp_path, source, ProjectSlicer.ORCA_SLICER)

        settings = json.loads(members(result)[SETTINGS])
        assert float(settings["skin_infill_line_width"]) == pytest.approx(0.44)
        assert float(settings["skeleton_infill_line_width"]) == pytest.approx(0.4)
        assert settings["top_color_penetration_layers"] == "4"
        assert settings["bottom_color_penetration_layers"] == "3"
        assert settings["ensure_vertical_shell_thickness"] == "enabled"

    def test_rewrites_bambu_settings_for_orcaslicer(self, tmp_path):
        result = converted(tmp_path, build_bambu_project(), ProjectSlicer.BAMBU_STUDIO)

        settings = json.loads(members(result)[SETTINGS])
        assert settings["ensure_vertical_shell_thickness"] == "ensure_all"

    def test_keeps_every_other_part_as_saved(self, tmp_path):
        source = build_orca_project()

        result = converted(tmp_path, source, ProjectSlicer.ORCA_SLICER)

        before, after = members(source), members(result)
        report = json.loads(after.pop(project_report.REPORT_NAME))
        assert report["direction"] == "orca_to_bambu"
        assert after.keys() == before.keys()
        rewritten = {SETTINGS, "[Content_Types].xml"}
        assert {
            name: data for name, data in after.items() if name not in rewritten
        } == {name: data for name, data in before.items() if name not in rewritten}
        assert (
            b'PartName="/Metadata/printstash_conversion.json"'
            in after["[Content_Types].xml"]
        )

    @pytest.mark.parametrize(
        ("name", "slicer", "shell"),
        [
            ("orca-2.3.0", ProjectSlicer.ORCA_SLICER, "enabled"),
            ("orca-2.3.2", ProjectSlicer.ORCA_SLICER, "enabled"),
            ("orca-2.4.0", ProjectSlicer.ORCA_SLICER, "enabled"),
            ("orca-2.5.3", ProjectSlicer.ORCA_SLICER, "enabled"),
            ("bambu-02.09.02.65", ProjectSlicer.BAMBU_STUDIO, "ensure_all"),
            ("bambu-resaved-by-orca", ProjectSlicer.ORCA_SLICER, "enabled"),
        ],
    )
    def test_real_projects_keep_geometry_and_plate_placements(
        self, tmp_path, name, slicer, shell
    ):
        source = (FIXTURES_DIR / "project-conversion" / f"{name}.3mf").read_bytes()
        before = members(source)
        after = members(converted(tmp_path, source, slicer))

        for member in before:
            if member.endswith(".model") or member == "Metadata/model_settings.config":
                assert before[member] == after[member]
        saved = json.loads(after[SETTINGS])
        assert saved["ensure_vertical_shell_thickness"] == shell
        if name == "orca-2.5.3":
            original = json.loads(before[SETTINGS])
            assert (
                saved["initial_layer_travel_acceleration"]
                == original["travel_acceleration"]
            )
            report = json.loads(after[project_report.REPORT_NAME])
            assert any(
                row["key"] == "paint_seam" and row["status"] == "unverified"
                for row in report["properties"]
            )

    @pytest.mark.parametrize(
        ("name", "slicer"),
        [
            ("orca-inherited-2.5.3", ProjectSlicer.ORCA_SLICER),
            ("bambu-inherited-02.09.02.65", ProjectSlicer.BAMBU_STUDIO),
        ],
    )
    def test_reports_inherited_preset_names_as_unverified(self, tmp_path, name, slicer):
        source = (FIXTURES_DIR / "project-conversion" / f"{name}.3mf").read_bytes()
        settings = json.loads(members(source)[SETTINGS])

        after = members(converted(tmp_path, source, slicer))
        report = json.loads(after[project_report.REPORT_NAME])
        property_ = next(
            row for row in report["properties"] if row["key"] == "inherits_group"
        )

        assert len(settings["inherits_group"]) == 4
        assert all(settings["inherits_group"])
        assert property_["source_value"] == settings["inherits_group"]
        assert property_["status"] == "unverified"
        assert property_["note"] == "preset_resolution"
        assert (
            json.loads(after[SETTINGS])["inherits_group"] == settings["inherits_group"]
        )

    def test_records_embedded_conversion_provenance_on_reupload(self, tmp_path):
        result = converted(tmp_path, build_orca_project(), ProjectSlicer.ORCA_SLICER)
        embedded = members(result)[project_report.REPORT_NAME]

        path = tmp_path / "converted.3mf"
        profile = read_profile(path)
        assert profile is not None
        assert profile.embedded_conversion is not None
        assert profile.embedded_conversion.direction == "orca_to_bambu"
        assert (
            profile.embedded_conversion.digest == hashlib.sha256(embedded).hexdigest()
        )
        assert read_slicer(path) is None

    @pytest.mark.parametrize(
        ("source", "reason"),
        [
            (build_sliced_project(with_mesh=True), ConversionFailure.SLICED_PROJECT),
            (
                build_orca_project(members={"_xmlsignatures/origin.psdor": ""}),
                ConversionFailure.SIGNED_PROJECT,
            ),
            (
                build_orca_project(settings={"nozzle_diameter": ["0.4", "0.6"]}),
                ConversionFailure.UNSUPPORTED_PROJECT_SETTING,
            ),
        ],
        ids=["sliced", "signed", "mixed-nozzles"],
    )
    def test_refuses_what_it_cannot_convert_safely(self, tmp_path, source, reason):
        destination = tmp_path / "converted.3mf"
        path = tmp_path / "project.3mf"
        path.write_bytes(source)

        with pytest.raises(ProjectConversionError) as refused:
            project_conversion.write(
                path,
                ProjectSlicer.ORCA_SLICER,
                destination,
                max_output_bytes=1 << 30,
                **LIMITS,
            )

        assert refused.value.reason is reason
        assert not destination.exists()

    def test_refuses_to_pass_its_output_limit(self, tmp_path):
        path = tmp_path / "project.3mf"
        path.write_bytes(build_orca_project())
        destination = tmp_path / "converted.3mf"

        with pytest.raises(ProjectConversionError) as refused:
            project_conversion.write(
                path,
                ProjectSlicer.ORCA_SLICER,
                destination,
                max_output_bytes=512,
                **LIMITS,
            )

        assert refused.value.reason is ThumbnailFailureReason.RESOURCE_LIMIT
        assert not destination.exists()

    def test_refuses_an_archive_that_is_not_a_project(self, tmp_path):
        path = tmp_path / "project.3mf"
        path.write_bytes(b"not a zip")

        with pytest.raises(ProjectConversionError) as refused:
            project_conversion.write(
                path,
                ProjectSlicer.ORCA_SLICER,
                tmp_path / "converted.3mf",
                max_output_bytes=1 << 20,
                **LIMITS,
            )

        assert refused.value.reason is ThumbnailFailureReason.INVALID_SOURCE


class TestPrepare:
    def test_converts_in_a_supervised_worker(self, tmp_path):
        payload = build_orca_project()
        source = tmp_path / "project.3mf"
        source.write_bytes(payload)
        workspace = tmp_path / "work"
        workspace.mkdir()

        with project_conversion.prepare(
            source,
            slicer=ProjectSlicer.ORCA_SLICER,
            expected_sha256=hashlib.sha256(payload).hexdigest(),
            workspace=workspace,
        ) as output:
            data = output.stream.read()

        assert hashlib.sha256(data).hexdigest() == output.sha256
        settings = json.loads(members(data)[SETTINGS])
        assert settings["ensure_vertical_shell_thickness"] == "enabled"

    def test_reports_the_workers_refusal(self, tmp_path):
        payload = build_sliced_project(with_mesh=True)
        source = tmp_path / "project.3mf"
        source.write_bytes(payload)
        workspace = tmp_path / "work"
        workspace.mkdir()

        with pytest.raises(ProjectConversionError) as refused:
            with project_conversion.prepare(
                source,
                slicer=ProjectSlicer.BAMBU_STUDIO,
                expected_sha256=hashlib.sha256(payload).hexdigest(),
                workspace=workspace,
            ):
                pass

        assert refused.value.reason is ConversionFailure.SLICED_PROJECT

    def test_refuses_a_source_that_changed_since_it_was_hashed(self, tmp_path):
        source = tmp_path / "project.3mf"
        source.write_bytes(build_orca_project())
        workspace = tmp_path / "work"
        workspace.mkdir()

        with pytest.raises(ProjectConversionError) as refused:
            with project_conversion.prepare(
                source,
                slicer=ProjectSlicer.ORCA_SLICER,
                expected_sha256="0" * 64,
                workspace=workspace,
            ):
                pass

        assert refused.value.reason is ThumbnailFailureReason.SOURCE_CHANGED
