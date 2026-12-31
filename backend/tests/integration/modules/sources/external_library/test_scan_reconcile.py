"""`scan_library` on a folder it has already indexed.

The first scan is easy; every scan after it is the feature. A share is rescanned
on a schedule, and the reconcile step has to answer "what changed?" from nothing
but size and mtime, because hashing a multi-gigabyte NAS on every pass is not an
option. That trade-off is exactly where this can go wrong in both directions: too
eager and every scheduled scan rehashes an unchanged library over the network;
too lazy and edited files keep serving stale metadata forever.

So these tests pin the decision boundary. An unchanged file is skipped, an mtime
touched without a content change is still skipped (editors and rsync do this
constantly), sub-tolerance mtime jitter is skipped (network filesystems round
timestamps differently than local ones), and changed content reindexes the *same*
row rather than adding a duplicate. A file moved inside the share reads as
remove-then-add, which is the one case where the index legitimately churns — and
a file that is gone soft-deletes rather than vanishing, so a share that briefly
unmounts is recoverable."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import opendal
import pytest
from sqlmodel import Session, select

from app.db.models import (
    ArtifactDerivative,
    Collection,
    DerivativeKind,
    File,
    Model,
)
from app.modules.ingestion import ingestion
from app.modules.library.model_views.browse import revision
from app.modules.sources import external_library
from app.modules.sources.external_library import indexing
from app.modules.storage.storage_opendal import OpenDALStorageBackend
from app.modules.storage.storage_providers import TransportKind, TransportSpec
from tests._env import use_local_storage
from tests.factories import build_derivative, build_external_library
from tests.integration.modules.sources.external_library._helpers import (
    drop_gcode,
    enable_feature,
    external_files,
)


class TestScanLibrary:
    def test_remote_vault_still_indexes_new_nas_file(
        self, tmp_path: Path, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """NAS source paths are never stat'ed through a remote vault adapter."""
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        drop_gcode(nas, "remote-vault.gcode", marker="remote-vault")
        lib = build_external_library(db_session, nas, name="nas")
        remote = OpenDALStorageBackend(
            TransportSpec(
                kind=TransportKind.WEBDAV,
                provider="webdav",
                namespace="webdav/vault-data",
                options={"endpoint_url": "memory://", "root": "vault-data"},
            ),
            operator=opendal.Operator("memory"),
        )
        monkeypatch.setattr(ingestion, "get_backend", lambda: remote)

        summary = external_library.scan_library(lib.id)

        assert summary["added"] == 1
        assert external_files(db_session)[0].is_external is True

    def test_rescan_is_idempotent(self, tmp_path: Path, db_session: Session) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        drop_gcode(nas, "a.gcode")
        lib = build_external_library(db_session, nas, name="nas")

        external_library.scan_library(lib.id)
        summary = external_library.scan_library(lib.id)

        assert summary["added"] == 0
        assert summary["skipped"] == 1
        assert summary["updated"] == 0

    def test_mtime_touch_without_content_change_is_skipped(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        """A backup tool that rewrites mtimes but not bytes must not trigger a
        needless re-import — we just record the new signature."""
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        path = drop_gcode(nas, "stable.gcode", marker="touch")
        lib = build_external_library(db_session, nas, name="nas")
        external_library.scan_library(lib.id)
        before = external_files(db_session)[0]
        old_sha = before.sha256

        future = path.stat().st_mtime + 5000.0
        os.utime(path, (future, future))

        summary = external_library.scan_library(lib.id)

        assert summary["updated"] == 0
        assert summary["skipped"] == 1
        db_session.expire_all()  # scan committed via its own session
        after = db_session.get(File, before.id)
        assert after.sha256 == old_sha  # content unchanged
        assert after.source_mtime == pytest.approx(future)  # signature refreshed

    def test_keeps_browse_revision_when_only_the_mtime_changes(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        nas = tmp_path / "nas"
        path = drop_gcode(nas, "stable.gcode", marker="browse-revision")
        library = build_external_library(db_session, nas)
        external_library.scan_library(library.id)
        before = revision(db_session)
        future = path.stat().st_mtime + 5000.0
        os.utime(path, (future, future))

        external_library.scan_library(library.id)

        assert revision(db_session) == before

    def test_advances_browse_revision_when_bytes_change(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        nas = tmp_path / "nas"
        drop_gcode(nas, "changed.gcode", marker="before")
        library = build_external_library(db_session, nas)
        external_library.scan_library(library.id)
        before = revision(db_session)
        drop_gcode(nas, "changed.gcode", marker="longer after")

        external_library.scan_library(library.id)

        assert revision(db_session).browse_revision != before.browse_revision

    def test_mtime_jitter_within_tolerance_skips_rehash(
        self, tmp_path: Path, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Sub-second/FAT-granularity mtime drift on unchanged content takes the
        cheap skip path — it must not trigger a full sha256 re-hash over the NAS."""
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        path = drop_gcode(nas, "stable.gcode", marker="jitter")
        lib = build_external_library(db_session, nas, name="nas")
        external_library.scan_library(lib.id)

        # Nudge mtime by less than the tolerance (content identical).
        jittered = path.stat().st_mtime + 1.0
        os.utime(path, (jittered, jittered))

        calls = {"n": 0}
        real_hash = indexing.sha256_file

        def counting_hash(p):  # type: ignore[no-untyped-def]
            calls["n"] += 1
            return real_hash(p)

        monkeypatch.setattr(indexing, "sha256_file", counting_hash)

        summary = external_library.scan_library(lib.id)

        assert summary["skipped"] == 1
        assert summary["updated"] == 0
        assert calls["n"] == 0  # no re-hash storm for jitter under the tolerance

    def test_changed_content_reindexes_same_row(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        path = drop_gcode(nas, "a.gcode")
        lib = build_external_library(db_session, nas, name="nas")

        external_library.scan_library(lib.id)
        before = db_session.exec(select(File).where(File.is_external == True)).all()  # noqa: E712
        assert len(before) == 1
        old_sha = before[0].sha256

        # Append bytes so size + content differ.
        with path.open("ab") as fh:
            fh.write(b"\n; mutated\nG1 X1 Y1\n")

        summary = external_library.scan_library(lib.id)

        assert summary["updated"] == 1
        assert summary["added"] == 0
        after = db_session.exec(select(File).where(File.is_external == True)).all()  # noqa: E712
        assert len(after) == 1  # same row, no duplicate / new version
        db_session.refresh(after[0])
        assert after[0].sha256 != old_sha

    def test_a_moved_file_keeps_its_file(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        """A move is recognised by its bytes: the File follows its new path, so
        its id, derivatives and links survive a reorganised share."""
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        old_path = drop_gcode(nas / "incoming", "widget.gcode", marker="move")
        lib = build_external_library(db_session, nas, name="nas")
        external_library.scan_library(lib.id)
        (before,) = external_files(db_session)
        (nas / "sorted").mkdir()
        shutil.move(str(old_path), str(nas / "sorted" / "widget-v2.gcode"))

        summary = external_library.scan_library(lib.id)

        (after,) = external_files(db_session)
        assert (summary["moved"], summary["added"], summary["removed"]) == (1, 0, 0)
        assert (after.id, after.source_key, after.original_filename) == (
            before.id,
            "sorted/widget-v2.gcode",
            "widget-v2.gcode",
        )

    def test_a_moved_file_keeps_its_derivatives(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        old_path = drop_gcode(nas, "widget.gcode", marker="derived")
        lib = build_external_library(db_session, nas, name="nas")
        external_library.scan_library(lib.id)
        (indexed,) = external_files(db_session)
        derivative = build_derivative(db_session, indexed, DerivativeKind.THUMBNAIL)
        (nas / "sorted").mkdir()
        shutil.move(str(old_path), str(nas / "sorted" / "widget.gcode"))

        external_library.scan_library(lib.id)

        db_session.expire_all()
        assert db_session.get(ArtifactDerivative, derivative.id) is not None

    def test_a_moved_model_follows_its_mirrored_folder(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        old_path = drop_gcode(nas / "incoming", "widget.gcode", marker="folder")
        lib = build_external_library(db_session, nas, name="nas")
        external_library.scan_library(lib.id)
        (nas / "sorted").mkdir()
        shutil.move(str(old_path), str(nas / "sorted" / "widget.gcode"))

        external_library.scan_library(lib.id)

        (moved,) = external_files(db_session)
        model = db_session.get(Model, moved.model_id)
        assert model is not None
        collection = db_session.get(Collection, model.collection_id)
        assert collection is not None
        assert collection.name == "sorted"

    def test_a_move_beside_a_deletion_removes_only_the_deleted_file(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        moved = drop_gcode(nas, "moved.gcode", marker="moved")
        deleted = drop_gcode(nas, "deleted.gcode", marker="deleted")
        for index in range(3):
            drop_gcode(nas, f"kept-{index}.gcode", marker=f"kept-{index}")
        lib = build_external_library(db_session, nas, name="nas")
        external_library.scan_library(lib.id)
        (nas / "archive").mkdir()
        shutil.move(str(moved), str(nas / "archive" / "moved.gcode"))
        deleted.unlink()

        summary = external_library.scan_library(lib.id)

        assert (summary["moved"], summary["removed"]) == (1, 1)
        assert sorted(row.source_key for row in external_files(db_session)) == [
            "archive/moved.gcode",
            "kept-0.gcode",
            "kept-1.gcode",
            "kept-2.gcode",
        ]

    def test_a_reorganised_share_is_not_a_mass_removal(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        """Moving every file to new folders would otherwise read as the whole
        source deleted and block on approval."""
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        for index in range(10):
            drop_gcode(nas, f"part-{index}.gcode", marker=f"part-{index}")
        lib = build_external_library(db_session, nas, name="nas")
        external_library.scan_library(lib.id)
        (nas / "sorted").mkdir()
        for index in range(10):
            shutil.move(
                str(nas / f"part-{index}.gcode"),
                str(nas / "sorted" / f"part-{index}.gcode"),
            )

        summary = external_library.scan_library(lib.id)

        assert (summary["moved"], summary["error"]) == (10, None)

    def test_a_removed_file_trashes_the_model_it_was_alone_in(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        path = drop_gcode(nas, "gone.gcode")
        # A distinct-content file so the folder stays non-empty (not an "unmount")
        # and dedup keeps it under a *different* model than gone.gcode.
        stays = drop_gcode(nas, "stays.gcode")
        with stays.open("ab") as fh:
            fh.write(b"\n; distinct content\nG1 X5 Y5\n")
        lib = build_external_library(db_session, nas, name="nas")
        external_library.scan_library(lib.id)

        f = db_session.exec(
            select(File).where(File.original_filename == "gone.gcode")
        ).first()
        model_id = f.model_id
        path.unlink()

        summary = external_library.scan_library(lib.id)

        assert summary["removed"] == 1
        db_session.expire_all()
        f2 = db_session.get(File, f.id)
        assert f2.deleted_at is not None  # soft-deleted, not hard-deleted
        model = db_session.get(Model, model_id)
        assert model.deleted_at is not None
