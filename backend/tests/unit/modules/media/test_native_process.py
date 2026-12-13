"""Host and process observation preserve conservative native ceilings."""

from pathlib import Path

import pytest

from app.modules.media import native_process


class TestNativeMemoryBudget:
    def test_retains_the_admitted_native_allowance(self, monkeypatch) -> None:
        from types import SimpleNamespace

        from app.runtime import native_runtime
        from app.runtime.native_admission import Resources

        monkeypatch.setattr(
            native_runtime,
            "current_permit",
            lambda: SimpleNamespace(
                resources=Resources(1, 2 * 1024**3), hard_bytes=3 * 1024**3
            ),
        )

        assert native_process.native_memory_budget_bytes() == 3 * 1024**3

    def test_undetected_capacity_remains_bounded(self, monkeypatch) -> None:
        monkeypatch.setattr(native_process, "memory_limit_bytes", lambda: None)

        assert native_process.native_memory_budget_bytes() == 2 * 1024**3


class TestProcessRssBytes:
    @staticmethod
    def _idle_child():
        import subprocess
        import sys

        child = subprocess.Popen(
            [sys.executable, "-c", "print(flush=True); import sys; sys.stdin.read()"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        # Started: its resident size no longer grows while it waits on stdin.
        child.stdout.readline()
        return child

    def test_reports_the_resident_size_the_kernel_reports(self) -> None:
        child = self._idle_child()
        try:
            expected = next(
                int(line.split()[1]) * 1024
                for line in Path(f"/proc/{child.pid}/status").read_text().splitlines()
                if line.startswith("VmRSS:")
            )
            assert native_process.process_rss_bytes(child.pid) == expected
        finally:
            child.communicate()

    def test_an_exited_process_has_no_resident_size(self) -> None:
        child = self._idle_child()
        child.communicate()

        assert native_process.process_rss_bytes(child.pid) is None


class TestWorkerRSS:
    @pytest.mark.parametrize(
        ("spawned", "stat", "initial"),
        [
            pytest.param(
                True, b"42 (new ) worker) S 1 2 3 4 5 4194368", None, id="pre-exec"
            ),
            pytest.param(False, b"42 (template) S 1 2 3 4 5 64", 73, id="template"),
            pytest.param(True, b"42 (worker) S 1 2 3 4 5 4194304", 73, id="running"),
            pytest.param(True, b"42 (worker) S", 73, id="truncated"),
            pytest.param(True, b"42 (worker) S 1 2 3 4 5 ?", 73, id="invalid"),
            pytest.param(True, b"42 (worker) S 1 2 3 4 5 -1", 73, id="negative"),
            pytest.param(True, None, 73, id="missing"),
        ],
    )
    def test_only_discounts_a_confirmed_pre_exec_snapshot(
        self, monkeypatch, spawned, stat, initial
    ):
        def read(path):
            assert path == Path("/proc/42/stat")
            if stat is None:
                raise FileNotFoundError
            return stat

        monkeypatch.setattr(Path, "read_bytes", read)
        monkeypatch.setattr(native_process, "process_tree_rss_bytes", lambda _pid: 73)
        rss = native_process.WorkerRSS(42, spawned=spawned)

        assert rss.sample() == initial
        assert rss.sample() == 73
