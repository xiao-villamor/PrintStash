"""Pure progress-coalescing behaviour for external-library scans."""

import pytest

import app.modules.sources.root_binding as source_root_binding
from app.core.config import _overlay
from app.modules.sources.external_library.progress import ScanProgressCoalescer


class TestScanProgressCoalescer:
    def test_empty_scan_flushes_only_after_work_appears(self) -> None:
        progress = ScanProgressCoalescer(total=0, last_flush_at=10.0)

        assert progress.should_flush(0, now=10.0) is False
        assert progress.should_flush(1, now=10.0) is True

    def test_percentage_step_triggers_a_bounded_progress_write(self) -> None:
        progress = ScanProgressCoalescer(total=100, last_flush_at=10.0)

        assert progress.should_flush(0, now=10.0) is False
        assert progress.should_flush(1, now=10.0) is True
        assert progress.last_percent == 1

    def test_elapsed_interval_triggers_a_bounded_progress_write(self) -> None:
        progress = ScanProgressCoalescer(total=10_000, last_flush_at=10.0)

        assert progress.should_flush(1, now=11.0) is True
        assert progress.last_flush_at == 11.0

    def test_progress_within_a_second_is_not_written(self) -> None:
        # Four writes a second, each a Job update and a Tasks notice, for a
        # scan that runs an hour; once a second is as often as anyone reads it.
        progress = ScanProgressCoalescer(total=10_000, last_flush_at=10.0)

        assert progress.should_flush(1, now=10.25) is False
        assert progress.should_flush(2, now=10.99) is False

    def test_final_item_always_flushes_progress(self) -> None:
        progress = ScanProgressCoalescer(total=3, last_flush_at=10.0)

        assert progress.should_flush(3, now=10.0) is True
        assert progress.last_percent == 100


class TestInstallationIdentity:
    def test_invalid_identity_is_never_used_for_root_binding(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "storage_identity", "not-a-valid-identity")

        assert source_root_binding._installation_identity() == ""
