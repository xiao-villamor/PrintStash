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
from app.modules.sources.external_library import mounted_scan
from app.modules.sources.external_library.pinned_tree import walk_pinned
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
        walk = walk_pinned

        def walk_then_remount(*args, **kwargs):  # type: ignore[no-untyped-def]
            snapshot = walk(*args, **kwargs)
            # The share drops and another directory takes its path while the
            # scan still holds the old listing.
            os.rename(nas, tmp_path / "old-nas")
            nas.mkdir()
            drop_gcode(nas, "other.gcode", marker="other")
            return snapshot

        monkeypatch.setattr(mounted_scan, "walk_pinned", walk_then_remount)

        summary = external_library.scan_library(library.id)

        assert summary["error"] == "root_changed_during_scan"
        assert {row.id for row in external_files(db_session)} == indexed


def _index_parts(session: Session, nas: Path, count: int) -> ExternalLibrary:
    for index in range(count):
        drop_gcode(nas, f"part-{index}.gcode", marker=f"part-{index}")
    library = build_external_library(session, nas, writeback_enabled=False)
    external_library.scan_library(library.id)
    return library


def _stored(session: Session, library: ExternalLibrary) -> ExternalLibrary:
    session.expire_all()
    stored = session.get(ExternalLibrary, library.id)
    assert stored is not None
    return stored


class TestRemovalApproval:
    def test_removals_within_the_limit_apply_without_approval(
        self, tmp_path: Path, nas: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        library = _index_parts(db_session, nas, 10)
        for index in range(5):
            (nas / f"part-{index}.gcode").unlink()

        summary = external_library.scan_library(library.id)

        assert (summary["removed"], summary["error"]) == (5, None)

    def test_an_approved_proposal_is_applied(
        self, tmp_path: Path, nas: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        library = _index_parts(db_session, nas, 10)
        for index in range(8):
            (nas / f"part-{index}.gcode").unlink()
        external_library.scan_library(library.id)
        stored = _stored(db_session, library)
        stored.approved_removal_count = stored.pending_removal_count
        db_session.add(stored)
        db_session.commit()

        summary = external_library.scan_library(library.id)

        assert (summary["removed"], summary["error"]) == (8, None)
        assert len(external_files(db_session)) == 2

    def test_an_applied_approval_is_consumed(
        self, tmp_path: Path, nas: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        library = _index_parts(db_session, nas, 10)
        for index in range(8):
            (nas / f"part-{index}.gcode").unlink()
        external_library.scan_library(library.id)
        stored = _stored(db_session, library)
        stored.approved_removal_count = 8
        db_session.add(stored)
        db_session.commit()

        external_library.scan_library(library.id)

        stored = _stored(db_session, library)
        assert (stored.pending_removal_count, stored.approved_removal_count) == (
            None,
            None,
        )

    def test_more_absences_than_approved_block_again(
        self, tmp_path: Path, nas: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        library = _index_parts(db_session, nas, 10)
        for index in range(7):
            (nas / f"part-{index}.gcode").unlink()
        external_library.scan_library(library.id)
        stored = _stored(db_session, library)
        stored.approved_removal_count = 7
        db_session.add(stored)
        db_session.commit()
        (nas / "part-7.gcode").unlink()

        summary = external_library.scan_library(library.id)

        stored = _stored(db_session, library)
        assert summary["removed"] == 0
        assert (stored.pending_removal_count, stored.approved_removal_count) == (
            8,
            None,
        )

    def test_a_blocked_scan_lists_a_sample_of_what_is_missing(
        self, tmp_path: Path, nas: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        library = _index_parts(db_session, nas, 10)
        for index in range(6):
            (nas / f"part-{index}.gcode").unlink()

        summary = external_library.scan_library(library.id)

        assert summary["missing_sample"] == [
            f"part-{index}.gcode" for index in range(6)
        ]

    def test_a_blocked_scan_indexes_nothing_new(
        self, tmp_path: Path, nas: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        library = _index_parts(db_session, nas, 10)
        for index in range(6):
            (nas / f"part-{index}.gcode").unlink()
        drop_gcode(nas, "new.gcode", marker="new")

        summary = external_library.scan_library(library.id)

        assert summary["added"] == 0
        assert "new.gcode" not in {row.source_key for row in external_files(db_session)}

    def test_a_folder_scan_judges_absence_within_its_folder(
        self, tmp_path: Path, nas: Path, db_session: Session
    ) -> None:
        """Three of three files gone from one folder empties that folder: the
        folder scan removes nothing, even though the source holds many more."""
        use_local_storage(tmp_path)
        enable_feature(db_session)
        for index in range(3):
            drop_gcode(nas / "benchy", f"b-{index}.gcode", marker=f"b-{index}")
        library = _index_parts(db_session, nas, 10)
        for index in range(3):
            (nas / "benchy" / f"b-{index}.gcode").unlink()

        summary = external_library.scan_library(library.id, relative_path="benchy")

        assert (summary["removed"], summary["error"]) == (0, "mass_removal_blocked")
        assert len(external_files(db_session)) == 13

    def test_a_blocked_folder_scan_asks_for_a_full_scan(
        self, tmp_path: Path, nas: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        for index in range(3):
            drop_gcode(nas / "benchy", f"b-{index}.gcode", marker=f"b-{index}")
        library = _index_parts(db_session, nas, 10)
        for index in range(3):
            (nas / "benchy" / f"b-{index}.gcode").unlink()

        external_library.scan_library(library.id, relative_path="benchy")

        stored = _stored(db_session, library)
        assert stored.scan_requested_at is not None
        assert (stored.scan_requested_path, stored.pending_removal_count) == (
            None,
            None,
        )


class TestReadOnlyIdentity:
    def test_a_source_without_a_root_identity_is_scanned_read_only(
        self, tmp_path: Path, nas: Path, db_session: Session
    ) -> None:
        """A row enrolled by no release (it was blocked until enrolled) scans
        as a read-only source after the upgrade."""
        use_local_storage(tmp_path)
        enable_feature(db_session)
        drop_gcode(nas, "legacy.gcode", marker="legacy")
        library = build_external_library(db_session, nas, root_identity=None)
        before = tree_snapshot(nas)

        summary = external_library.scan_library(library.id)

        assert (summary["added"], summary["error"]) == (1, None)
        assert tree_snapshot(nas) == before

    def test_a_disabled_writeback_marker_is_no_longer_checked(
        self, tmp_path: Path, nas: Path, db_session: Session
    ) -> None:
        from app.modules.sources import root_binding
        from app.modules.storage import root_markers

        use_local_storage(tmp_path)
        enable_feature(db_session)
        drop_gcode(nas, "kept.gcode", marker="kept")
        library = build_external_library(db_session, nas, writeback_enabled=True)
        root_binding.disable_writeback(db_session, library)
        (nas / root_markers.ROOT_MARKER_FILENAME).write_text("{}", encoding="utf-8")

        summary = external_library.scan_library(library.id)

        assert (summary["added"], summary["error"]) == (1, None)

    def test_a_directory_swapped_for_a_symlink_after_the_walk_is_not_followed(
        self,
        tmp_path: Path,
        nas: Path,
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        drop_gcode(nas / "parts", "bracket.gcode", marker="bracket")
        outside = tmp_path / "outside"
        drop_gcode(outside, "bracket.gcode", marker="bracket")
        library = build_external_library(db_session, nas, writeback_enabled=False)
        walk = walk_pinned

        def walk_then_swap(*args, **kwargs):  # type: ignore[no-untyped-def]
            snapshot = walk(*args, **kwargs)
            os.rename(nas / "parts", tmp_path / "parts-away")
            (nas / "parts").symlink_to(outside, target_is_directory=True)
            return snapshot

        monkeypatch.setattr(mounted_scan, "walk_pinned", walk_then_swap)

        summary = external_library.scan_library(library.id)

        assert summary["added"] == 0
        assert external_files(db_session) == []

    def test_a_walk_holds_one_descriptor_however_many_folders(
        self, tmp_path: Path, nas: Path
    ) -> None:
        for index in range(60):
            drop_gcode(nas / f"folder-{index}" / "inner", "part.gcode", marker="x")
        before = len(os.listdir("/proc/self/fd"))

        snapshot = walk_pinned(nas)
        try:
            during = len(os.listdir("/proc/self/fd"))
        finally:
            snapshot.close()

        assert len(snapshot.files) == 60
        assert during - before == 1
