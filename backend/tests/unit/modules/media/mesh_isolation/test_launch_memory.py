"""Only a fresh interpreter can still be showing the parent's resident set."""

import sys
from pathlib import Path

import pytest

from app.modules.media import mesh_isolation
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_telemetry import WorkerExitCause


class TestLaunchMemory:
    @pytest.mark.parametrize("staged", [False, True])
    def test_does_not_charge_inherited_pages_to_a_spawned_worker(
        self, monkeypatch, staged
    ):
        # The first snapshot belongs to the spawning process. The worker's
        # own resident set is small once exec has replaced that image.
        inherited = True
        read = Path.read_bytes

        def snapshot(path):
            nonlocal inherited
            if path.parent.parent == Path("/proc"):
                if path.name == "stat":
                    inherited = False
                    return b"123 (worker ) name) R 1 2 3 4 5 4194368 0"
                if path.name == "statm" and inherited:
                    return b"1000000 1000000"
            return read(path)

        monkeypatch.setattr(Path, "read_bytes", snapshot)
        result = mesh_isolation.supervise_result(
            [sys.executable, "-c", "print('ready')"],
            memory_budget=256 * 1024**2,
            timeout_seconds=10,
            on_chunk=(lambda _part: None) if staged else None,
        )

        assert result.payload == b"ready\n"
        assert result.stats.exit_cause is WorkerExitCause.EXITED_ZERO
        peak = result.stats.peak_tree_rss_bytes
        assert peak is None or peak <= 256 * 1024**2

    @pytest.mark.parametrize("staged", [False, True])
    def test_enforces_the_limit_after_an_inherited_snapshot(self, monkeypatch, staged):
        read = Path.read_bytes

        def snapshot(path):
            if path.parent.parent == Path("/proc"):
                if path.name == "stat":
                    return b"123 (worker) R 1 2 3 4 5 64 0"
                if path.name == "statm":
                    return b"1000000 1000000"
            return read(path)

        monkeypatch.setattr(Path, "read_bytes", snapshot)
        with pytest.raises(mesh_isolation.MeshWorkerError) as error:
            mesh_isolation.supervise_result(
                [sys.executable, "-c", "import signal; signal.pause()"],
                memory_budget=256 * 1024**2,
                timeout_seconds=5,
                on_chunk=(lambda _part: None) if staged else None,
            )

        assert error.value.reason is ThumbnailFailureReason.RESOURCE_LIMIT
        assert error.value.supervision.exit_cause is WorkerExitCause.MEMORY_LIMIT
        assert error.value.supervision.peak_tree_rss_bytes > 256 * 1024**2
