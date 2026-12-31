"""Local databases exclude a second API. Shared vaults guard individual resources."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config import _overlay
from app.core.topology import acquire_process_lock, release_process_lock


class TestProcessLock:
    def test_second_api_process_for_same_vault_fails_fast(self, tmp_path: Path) -> None:
        _overlay["db_url"] = f"sqlite:///{tmp_path / 'vault.db'}"
        first = acquire_process_lock()
        try:
            with pytest.raises(RuntimeError, match="single API process"):
                acquire_process_lock()
        finally:
            release_process_lock(first)

    def test_process_lock_never_truncates_preexisting_file(
        self, tmp_path: Path
    ) -> None:
        _overlay["db_url"] = f"sqlite:///{tmp_path / 'vault.db'}"
        lock_path = tmp_path / ".printstash-api.lock"
        original = b"pre-existing operator bytes\n"
        lock_path.write_bytes(original)

        handle = acquire_process_lock()
        try:
            assert lock_path.read_bytes() == original
        finally:
            release_process_lock(handle)

        assert lock_path.read_bytes() == original


class TestResourceOwnership:
    def test_process_exit_releases_the_printer(self, tmp_path):
        from app.core.topology import try_lease

        _overlay["staging_dir"] = tmp_path
        _overlay["db_url"] = "postgresql://localhost/test"
        with try_lease("printer-1"):
            assert try_lease("printer-1") is None
            with try_lease("printer-2") as other:
                assert not other.closed
        with try_lease("printer-1") as successor:
            assert not successor.closed

    def test_generation_waits_for_every_reader(self, tmp_path):
        from app.core.topology import try_lease

        _overlay["staging_dir"] = tmp_path
        _overlay["db_url"] = "postgresql://localhost/test"
        with try_lease("generation", shared=True):
            with try_lease("generation", shared=True):
                assert try_lease("generation") is None
            assert try_lease("generation") is None
        with try_lease("generation"):
            assert try_lease("generation", shared=True) is None
