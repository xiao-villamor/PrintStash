"""Repositories must stay outside the live storage tree."""

import pytest

from app.core.config import _overlay
from app.modules.storage.storage_paths import (
    StoragePathOverlapError,
    validate_runtime_storage_paths,
)


class TestValidateRuntimeStoragePaths:
    def test_rejects_a_repository_in_managed_storage(self, tmp_path, monkeypatch):
        monkeypatch.setitem(_overlay, "data_dir", tmp_path / "files")
        monkeypatch.setitem(_overlay, "rustic_root", tmp_path / "files" / "snapshots")
        with pytest.raises(StoragePathOverlapError, match="rustic_root"):
            validate_runtime_storage_paths()
