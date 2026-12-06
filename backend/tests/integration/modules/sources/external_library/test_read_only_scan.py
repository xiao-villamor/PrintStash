"""A read-only mounted source is scanned without PrintStash writing into it.

Most shares a user points PrintStash at are mounted ``:ro`` or owned by someone
else, so a source is read-only unless write-back is switched on. Read-only
means the folder is evidence and nothing else: no marker, no probe file, no
changed timestamp. The proof is a snapshot of every entry's inode, size and
mtime before and after; it holds even where the process could write (a test
running as root ignores a 0555 mode).

Without a marker, "this is still the right folder" rests on two things that
need no write: the root's device and inode stay the same for the whole scan,
and a scan that would remove more than a few indexed files stops and asks.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlmodel import Session

from app.db.models import ExternalLibrary, ExternalLibraryScanStatus
from app.modules.sources import external_library
from tests._env import use_local_storage
from tests.factories import build_external_library
from tests.integration.modules.sources.external_library._helpers import (
    drop_gcode,
    enable_feature,
    external_files,
    make_read_only,
    make_writable,
    tree_snapshot,
)


@pytest.fixture
def nas(tmp_path: Path) -> Iterator[Path]:
    root = tmp_path / "nas"
    root.mkdir()
    yield root
    if root.exists():
        make_writable(root)


class TestReadOnlyScan:
    def test_scan_leaves_a_read_only_root_untouched(
        self, tmp_path: Path, nas: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        drop_gcode(nas / "parts", "bracket.gcode", marker="bracket")
        drop_gcode(nas, "benchy.gcode", marker="benchy")
        make_read_only(nas)
        before = tree_snapshot(nas)
        library = build_external_library(db_session, nas, writeback_enabled=False)

        summary = external_library.scan_library(library.id)

        assert (summary["added"], summary["error"]) == (2, None)
        assert tree_snapshot(nas) == before

    def test_scan_indexes_a_read_only_root(
        self, tmp_path: Path, nas: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        drop_gcode(nas / "parts", "bracket.gcode", marker="bracket")
        make_read_only(nas)
        library = build_external_library(db_session, nas, writeback_enabled=False)

        external_library.scan_library(library.id)

        assert [row.source_key for row in external_files(db_session)] == [
            "parts/bracket.gcode"
        ]

    def test_missing_root_aborts_without_catalog_changes(
        self, tmp_path: Path, nas: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        drop_gcode(nas, "kept.gcode", marker="kept")
        library = build_external_library(db_session, nas, writeback_enabled=False)
        external_library.scan_library(library.id)
        shutil.rmtree(nas)

        summary = external_library.scan_library(library.id)

        assert summary["error"] == "root_path_missing_or_unreadable"
        assert len(external_files(db_session)) == 1

    def test_wrong_mount_is_blocked_without_catalog_changes(
        self, tmp_path: Path, nas: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        for index in range(10):
            drop_gcode(nas, f"ours-{index}.gcode", marker=f"ours-{index}")
        library = build_external_library(db_session, nas, writeback_enabled=False)
        external_library.scan_library(library.id)
        indexed = {row.id for row in external_files(db_session)}
        # Another share is mounted at the same path: same spelling, none of
        # the files this source indexed.
        shutil.rmtree(nas)
        for index in range(10):
            drop_gcode(nas, f"theirs-{index}.gcode", marker=f"theirs-{index}")

        summary = external_library.scan_library(library.id)

        assert summary["error"] == "mass_removal_blocked"
        assert {row.id for row in external_files(db_session)} == indexed

    def test_wrong_mount_records_the_removals_awaiting_approval(
        self, tmp_path: Path, nas: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        for index in range(10):
            drop_gcode(nas, f"ours-{index}.gcode", marker=f"ours-{index}")
        library = build_external_library(db_session, nas, writeback_enabled=False)
        external_library.scan_library(library.id)
        shutil.rmtree(nas)
        nas.mkdir()
        drop_gcode(nas, "theirs.gcode", marker="theirs")

        external_library.scan_library(library.id)

        db_session.expire_all()
        stored = db_session.get(ExternalLibrary, library.id)
        assert stored is not None
        assert stored.pending_removal_count == 10
        assert stored.last_scan_status == ExternalLibraryScanStatus.ERROR

    def test_root_replaced_during_scan_aborts_before_catalog_changes(
        self,
        tmp_path: Path,
        nas: Path,
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        drop_gcode(nas, "ours.gcode", marker="ours")
        library = build_external_library(db_session, nas, writeback_enabled=False)
        external_library.scan_library(library.id)
        indexed = {row.id for row in external_files(db_session)}
        drop_gcode(nas, "new.gcode", marker="new")
        walk = external_library._walk_pinned

        def walk_then_remount(*args, **kwargs):  # type: ignore[no-untyped-def]
            snapshot = walk(*args, **kwargs)
            # The share drops and another directory takes its path while the
            # scan still holds the old listing.
            os.rename(nas, tmp_path / "old-nas")
            nas.mkdir()
            drop_gcode(nas, "other.gcode", marker="other")
            return snapshot

        monkeypatch.setattr(external_library, "_walk_pinned", walk_then_remount)

        summary = external_library.scan_library(library.id)

        assert summary["error"] == "root_changed_during_scan"
        assert {row.id for row in external_files(db_session)} == indexed
