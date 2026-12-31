"""An archive's name routes to its backup, under this product's two names."""

import os
from datetime import datetime

import pytest

from app.modules.backups.backup import archive_names


class TestArchiveNames:
    def test_a_new_name_gives_its_id_back(self):
        name = archive_names.new_archive_name(
            "0123456789ab", datetime(2026, 1, 2, 3, 4)
        )

        assert name == "printstash-backup-20260102-030400-0123456789ab.tar.gz"
        assert archive_names.is_archive_name(name)
        assert archive_names.backup_id_from_archive_name(name) == "0123456789ab"

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("nexus3d-backup-20240101-000000-old.tar.gz", True),
            ("printstash-backup-20240101-000000-id.tar.gz.part", False),
            ("holiday-photos.tar.gz", False),
        ],
    )
    def test_only_archives_of_this_product_are_recognised(self, name, expected):
        assert archive_names.is_archive_name(name) is expected

    @pytest.mark.parametrize("name", ["printstash-backup-id.zip", "backup-.tar.gz"])
    def test_a_name_without_an_id_is_refused(self, name):
        with pytest.raises(ValueError, match="backup_key_invalid"):
            archive_names.backup_id_from_archive_name(name)

    def test_a_directory_lists_its_archives_newest_first(self, tmp_path):
        names = [
            "printstash-backup-20240101-000000-a.tar.gz",
            "nexus3d-backup-20240101-000000-b.tar.gz",
            "printstash-backup-20240101-000000-c.tar.gz",
        ]
        for age, name in enumerate(names):
            (tmp_path / name).touch()
            os.utime(tmp_path / name, (1000 - age, 1000 - age))
        (tmp_path / "unrelated.tar.gz").touch()

        assert [path.name for path in archive_names.archives_in(tmp_path)] == names
