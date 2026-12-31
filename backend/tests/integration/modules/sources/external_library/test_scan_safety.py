"""The scan refusing to conclude that an unreachable share was emptied.

This is the file that stands between a user and the worst thing this feature
could do. A scan decides what to remove by diffing the folder against the index,
so a share that failed to mount presents as "every file was deleted" — and the
naive reconcile would soft-delete the user's entire library on a network hiccup.
The guard is to abort instead: an unmounted root, or an empty root that used to
hold indexed files, is a failed scan rather than a successful deletion.

The rest is refusing to strand state. A scan takes a claim so two of them cannot
interleave over the same rows, which means an unexpected exception must still
release it — a library stuck in RUNNING never scans again, and nothing in the UI
explains why. And one bad file is not a bad share: a single unparseable or locked
file is recorded in `errors` and the scan finishes as PARTIAL, which is honest,
rather than green (a lie) or aborted (throwing away the rest of the folder)."""

from __future__ import annotations

import shutil
from datetime import timedelta
from pathlib import Path

import pytest
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    ExternalLibraryScanStatus,
    File,
    JobKind,
)
from app.db.scopes import live
from app.modules.sources import external_library
from app.modules.sources.external_library import mounted_scan, pinned_tree
from tests._env import use_local_storage
from tests.factories import build_external_library
from tests.factories.ops import build_job, build_job_context
from tests.integration.modules.sources.external_library._helpers import (
    drop_gcode,
    enable_feature,
    external_files,
)


class TestScanLibrary:
    @pytest.mark.parametrize(
        ("relative_path", "expected_error"),
        [
            pytest.param("../outside", "path_outside_library_root", id="outside"),
            pytest.param("missing", "path_missing_or_unreadable", id="missing"),
        ],
    )
    def test_partial_scan_rejects_an_untrusted_subtree(
        self,
        tmp_path: Path,
        db_session: Session,
        relative_path: str,
        expected_error: str,
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        nas.mkdir()
        library = build_external_library(db_session, nas, name="bounded-scan")

        summary = external_library.scan_library(library.id, relative_path=relative_path)

        assert summary["aborted"] is True
        assert expected_error in summary["error"]
        assert external_files(db_session, live_only=False) == []

    def test_unmounted_root_aborts_without_deleting(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        drop_gcode(nas, "keep.gcode")
        lib = build_external_library(db_session, nas, name="nas")
        external_library.scan_library(lib.id)

        # Simulate an unmount: the whole root disappears.
        shutil.rmtree(nas)

        summary = external_library.scan_library(lib.id)

        assert summary["aborted"] is True
        assert summary["removed"] == 0
        # Nothing was trashed.
        live_files = db_session.exec(
            select(File).where(File.is_external == True, live(File))  # noqa: E712
        ).all()
        assert len(live_files) == 1
        db_session.refresh(lib)
        assert lib.last_scan_status == ExternalLibraryScanStatus.ERROR

    def test_empty_root_with_indexed_files_aborts(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        path = drop_gcode(nas, "keep.gcode")
        lib = build_external_library(db_session, nas, name="nas")
        external_library.scan_library(lib.id)

        # Root still exists but is empty (e.g. NAS share mounted but unpopulated).
        path.unlink()

        summary = external_library.scan_library(lib.id)

        assert summary["aborted"] is True
        live_files = db_session.exec(
            select(File).where(File.is_external == True, live(File))  # noqa: E712
        ).all()
        assert len(live_files) == 1

    def test_scan_coalesces_while_another_claim_is_active(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        nas = tmp_path / "nas"
        drop_gcode(nas, "a.gcode")
        lib = build_external_library(db_session, nas, name="nas")
        lib.scan_claim_token = "active-claim"
        lib.scan_claim_expires_at = utcnow() + timedelta(minutes=5)
        lib.scan_job_id = "existing-job"
        db_session.add(lib)
        db_session.commit()

        build_job(
            db_session,
            kind=JobKind.SOURCES_SCAN,
            id="duplicate-job",
            subject=f"library/{lib.id}",
        )
        result = external_library.scan_library(
            lib.id, job_context=build_job_context("duplicate-job")
        )

        assert result == {"coalesced": True, "job_id": "existing-job"}
        assert external_files(db_session, live_only=False) == []

    def test_a_scan_continues_past_a_file_that_fails(
        self, tmp_path: Path, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """One unparseable/locked file must not abort the whole NAS sync: it is
        recorded in ``errors`` while the rest of the folder still indexes."""
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        drop_gcode(nas, "good-1.gcode", marker="g1")
        drop_gcode(nas, "bad.gcode", marker="g2")
        drop_gcode(nas, "good-2.gcode", marker="g3")
        lib = build_external_library(db_session, nas, name="nas")

        real_index = mounted_scan.index_mounted_file

        def flaky(session, library, entry, **options):  # type: ignore[no-untyped-def]
            if entry.name == "bad.gcode":
                raise RuntimeError("simulated parse failure")
            return real_index(session, library, entry, **options)

        monkeypatch.setattr(mounted_scan, "index_mounted_file", flaky)

        summary = external_library.scan_library(lib.id)

        assert summary["added"] == 2
        assert summary["aborted"] is False
        assert len(summary["errors"]) == 1
        assert "bad.gcode" in summary["errors"][0]
        db_session.refresh(lib)
        # A completed-with-failures scan is PARTIAL, not a misleading green OK.
        assert lib.last_scan_status == ExternalLibraryScanStatus.PARTIAL

    def test_a_folder_corrected_meanwhile_ends_what_the_old_one_adds(
        self, tmp_path: Path, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The scan lists a folder and its owner then points the library at another.
        What was listed is no longer in the library, so it must not enter it."""
        use_local_storage(tmp_path)
        enable_feature(db_session)
        wrong, right = tmp_path / "wrong", tmp_path / "right"
        for index in range(3):
            drop_gcode(wrong, f"private-{index}.gcode", marker=f"w{index}")
        drop_gcode(right, "part.gcode", marker="r")
        lib = build_external_library(db_session, wrong, name="nas")
        real_index = mounted_scan.index_mounted_file
        indexed = []

        def corrected(session, library, entry, **options):  # type: ignore[no-untyped-def]
            if indexed:
                library.root_path = str(right)
                session.add(library)
                session.commit()
            indexed.append(entry.name)
            return real_index(session, library, entry, **options)

        monkeypatch.setattr(mounted_scan, "index_mounted_file", corrected)

        summary = external_library.scan_library(lib.id)

        assert summary["added"] == 1
        assert len(external_files(db_session)) == 1
        assert [error.rpartition(": ")[2] for error in summary["errors"]] == [
            "path_outside_library_root"
        ] * 2
        db_session.refresh(lib)
        assert lib.last_scan_status == ExternalLibraryScanStatus.PARTIAL

    def test_unexpected_failure_never_strands_scan_running(
        self, tmp_path: Path, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An exception outside the per-file boundary (e.g. a NAS mount dropping
        mid-walk) must land the library in a terminal ERROR state, not leave it
        stranded RUNNING where the scheduler would skip it forever (#24 follow-up)."""
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        drop_gcode(nas, "any.gcode", marker="x")
        lib = build_external_library(db_session, nas, name="nas")

        def boom(*_args, **_kwargs):  # the walk fails, outside any per-file boundary
            raise OSError("transport endpoint is not connected")

        monkeypatch.setattr(mounted_scan, "walk_pinned", boom)

        summary = external_library.scan_library(lib.id)

        assert summary["aborted"] is True
        assert "scan_failed" in summary["error"]
        db_session.refresh(lib)
        assert lib.last_scan_status == ExternalLibraryScanStatus.ERROR
        # last_scanned_at is stamped so the scheduler treats it as due again (a
        # terminal state), rather than a permanently-skipped RUNNING row.
        assert lib.last_scanned_at is not None

    def test_partial_traversal_never_soft_trashes_unobserved_files(
        self, tmp_path: Path, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A nested listing/stat failure makes the whole snapshot incomplete."""
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        first = drop_gcode(nas, "first.gcode", marker="first")
        (nas / "nested").mkdir()
        second = drop_gcode(nas, "nested" + "/second.gcode", marker="second")
        lib = build_external_library(db_session, nas, name="nas")
        external_library.scan_library(lib.id)
        second.unlink()

        listings = 0
        scandir = pinned_tree.os.scandir

        def partial_listing(directory):  # type: ignore[no-untyped-def]
            nonlocal listings
            listings += 1
            if listings > 1:
                raise OSError("nested listing failed")
            return scandir(directory)

        monkeypatch.setattr(pinned_tree.os, "scandir", partial_listing)
        summary = external_library.scan_library(lib.id)

        assert summary["aborted"] is True
        assert summary["removed"] == 0
        indexed = db_session.exec(
            select(File).where(File.external_library_id == lib.id, live(File))
        ).all()
        assert {row.path for row in indexed} == {str(first), str(second)}
