"""The adapter between the native slicer project converter and its failures."""

from __future__ import annotations

import pytest

from app.modules.media import project_conversion
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError
from app.modules.media.project_conversion import (
    ConversionFailure,
    ProjectConversionError,
)
from app.modules.media.stl_isolation import FAILURE_MAGIC, STLManifest, encode_manifest
from app.modules.media.three_mf_profile import ProjectSlicer


class TestFailureReason:
    @pytest.mark.parametrize(
        ("refusal", "reason"),
        [
            (
                ("unsupported_project", "sliced_project"),
                ConversionFailure.SLICED_PROJECT,
            ),
            (
                ("unsupported_project", "signed_project"),
                ConversionFailure.SIGNED_PROJECT,
            ),
            (
                ("unsupported_project", "unsupported_project_setting"),
                ConversionFailure.UNSUPPORTED_PROJECT_SETTING,
            ),
            (
                ("invalid", "invalid_project_profile"),
                ConversionFailure.INVALID_PROJECT_PROFILE,
            ),
            (("invalid", "invalid_archive"), ThumbnailFailureReason.INVALID_SOURCE),
            (("invalid", "invalid_3mf"), ThumbnailFailureReason.INVALID_SOURCE),
            (
                ("unsupported_capability", "unsupported_3mf_capability"),
                ThumbnailFailureReason.INVALID_SOURCE,
            ),
            (("budget", "deadline_exceeded"), ThumbnailFailureReason.TIMEOUT),
            (("budget", "output_limit"), ThumbnailFailureReason.RESOURCE_LIMIT),
            (("budget", "memory_limit"), ThumbnailFailureReason.RESOURCE_LIMIT),
        ],
    )
    def test_maps_a_native_refusal_to_its_derivative_failure(self, refusal, reason):
        assert project_conversion.failure_reason(*refusal) is reason

    def test_raises_on_a_refusal_outside_the_contract(self):
        with pytest.raises(ValueError, match="cancelled/cancelled"):
            project_conversion.failure_reason("cancelled", "cancelled")


class TestDecodeReply:
    def test_reads_the_output_manifest(self):
        manifest = STLManifest(42, "ab" * 32)

        assert project_conversion.decode_reply(encode_manifest(manifest)) == manifest

    @pytest.mark.parametrize(
        "reason",
        [*ConversionFailure, ThumbnailFailureReason.SOURCE_CHANGED],
        ids=str,
    )
    def test_raises_the_refusal_the_worker_reported(self, reason):
        with pytest.raises(ProjectConversionError) as refused:
            project_conversion.decode_reply(project_conversion.encode_failure(reason))

        assert refused.value.reason is reason

    @pytest.mark.parametrize(
        "payload",
        [FAILURE_MAGIC + b"unheard_of", FAILURE_MAGIC + b"\xff", b"garbage"],
    )
    def test_reports_an_unreadable_reply_as_a_worker_failure(self, payload):
        with pytest.raises(MeshWorkerError) as failed:
            project_conversion.decode_reply(payload)

        assert failed.value.reason is ThumbnailFailureReason.WORKER_FAILED


class TestTargets:
    def test_each_slicer_converts_to_the_other(self):
        assert project_conversion.TARGETS == {
            ProjectSlicer.ORCA_SLICER: ProjectSlicer.BAMBU_STUDIO,
            ProjectSlicer.BAMBU_STUDIO: ProjectSlicer.ORCA_SLICER,
        }

    @pytest.mark.parametrize(
        ("target", "name"),
        [
            (ProjectSlicer.BAMBU_STUDIO, "bracket (Converted for Bambu Studio).3mf"),
            (ProjectSlicer.ORCA_SLICER, "bracket (Converted for OrcaSlicer).3mf"),
        ],
    )
    def test_names_the_download_for_its_target(self, target, name):
        assert project_conversion.converted_filename("bracket.3mf", target) == name

    def test_leaves_room_for_rewritten_settings(self):
        assert project_conversion.output_limit(100) == 100 + 6 * 1024 * 1024


class TestUnavailable:
    def test_refuses_to_write_without_the_converter(self, tmp_path, monkeypatch):
        monkeypatch.setattr(project_conversion.CONVERTER, "_module", None)

        with pytest.raises(ProjectConversionError) as refused:
            project_conversion.write(
                tmp_path / "a.3mf",
                ProjectSlicer.ORCA_SLICER,
                tmp_path / "b.3mf",
                max_memory_bytes=1,
                max_output_bytes=1,
                timeout_seconds=1,
            )

        assert refused.value.reason is ThumbnailFailureReason.UNSUPPORTED_FORMAT

    def test_main_requires_the_converter(self, monkeypatch, capsys):
        monkeypatch.setattr(project_conversion.CONVERTER, "_module", None)

        assert project_conversion.main(["--require"]) == 1
        assert "available=false" in capsys.readouterr().out
