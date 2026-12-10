"""The adapter between the native canonical 3MF writer and derivative failures."""

from __future__ import annotations

import pytest

from app.modules.media import canonical_3mf
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError


class TestFailureReason:
    @pytest.mark.parametrize(
        ("refusal", "reason"),
        [
            (("invalid", "invalid_stl"), ThumbnailFailureReason.INVALID_SOURCE),
            (("invalid", "invalid_3mf"), ThumbnailFailureReason.INVALID_SOURCE),
            (("invalid", "empty_scene"), ThumbnailFailureReason.NO_GEOMETRY),
            (
                ("unsupported_capability", "unsupported_capability"),
                ThumbnailFailureReason.UNSUPPORTED_CAPABILITY,
            ),
            (("budget", "deadline_exceeded"), ThumbnailFailureReason.TIMEOUT),
            (("budget", "memory_limit"), ThumbnailFailureReason.RESOURCE_LIMIT),
            (("budget", "resource_limit"), ThumbnailFailureReason.RESOURCE_LIMIT),
        ],
    )
    def test_maps_a_native_refusal_to_its_derivative_failure(self, refusal, reason):
        assert canonical_3mf.failure_reason(*refusal) is reason

    def test_raises_on_a_refusal_outside_the_contract(self):
        with pytest.raises(ValueError, match="cancelled/cancelled"):
            canonical_3mf.failure_reason("cancelled", "cancelled")


class TestOutputLimit:
    def test_bounds_a_small_source_by_the_package_overhead(self):
        assert canonical_3mf.output_limit(100) == 800 + 1024 * 1024

    def test_bounds_a_large_source_by_the_ceiling(self):
        assert canonical_3mf.output_limit(10**9) == canonical_3mf.MAX_OUTPUT_BYTES


class TestWithoutTheWriter:
    def test_write_refuses_without_the_native_writer(self, monkeypatch, tmp_path):
        monkeypatch.setattr(canonical_3mf, "native", lambda: None)

        with pytest.raises(MeshWorkerError) as refused:
            canonical_3mf.write(
                tmp_path / "source.stl",
                canonical_3mf.SourceFormat.STL,
                tmp_path / "out.3mf",
                max_faces=1,
                max_xml_bytes=1,
                max_memory_bytes=1,
                max_output_bytes=1,
                timeout_seconds=1,
            )

        assert refused.value.reason is ThumbnailFailureReason.UNSUPPORTED_FORMAT
        assert not (tmp_path / "out.3mf").exists()

    def test_prepare_refuses_without_the_native_writer(self, monkeypatch, tmp_path):
        monkeypatch.setattr(canonical_3mf, "available", lambda: False)

        with pytest.raises(MeshWorkerError) as refused:
            with canonical_3mf.prepare(
                tmp_path / "source.stl",
                source_format=canonical_3mf.SourceFormat.STL,
                expected_sha256="0" * 64,
                workspace=tmp_path,
            ):
                pytest.fail("nothing is prepared without the writer")

        assert refused.value.reason is ThumbnailFailureReason.UNSUPPORTED_FORMAT

    def test_prepare_reports_an_unreadable_source_as_storage(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(canonical_3mf, "available", lambda: True)

        with pytest.raises(MeshWorkerError) as refused:
            with canonical_3mf.prepare(
                tmp_path / "missing.stl",
                source_format=canonical_3mf.SourceFormat.STL,
                expected_sha256="0" * 64,
                workspace=tmp_path,
            ):
                pytest.fail("a missing source prepares nothing")

        assert refused.value.reason is ThumbnailFailureReason.STORAGE


class TestRequireCommand:
    def test_explains_its_usage(self, capsys):
        assert canonical_3mf.main([]) == 2
        assert "usage:" in capsys.readouterr().out

    @pytest.mark.parametrize(("loaded", "status"), [(True, 0), (False, 1)])
    def test_exits_by_whether_the_writer_loads(
        self, monkeypatch, capsys, loaded, status
    ):
        monkeypatch.setattr(canonical_3mf, "available", lambda: loaded)

        assert canonical_3mf.main(["--require"]) == status
        assert (
            capsys.readouterr().out
            == f"canonical_3mf available={'true' if loaded else 'false'}\n"
        )
