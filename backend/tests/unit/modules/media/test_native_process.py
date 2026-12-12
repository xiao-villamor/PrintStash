"""Host and process observation preserve conservative native ceilings."""

from pathlib import Path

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
