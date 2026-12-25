"""Recovering the staged file a killed import had already moved into storage.

Publishing an import consumes its staged file before the Artifact's row commits,
so a process killed in between leaves the only copy in storage, and one killed
during the recovery leaves it back in staging under an identity nobody recorded.
If this goes red, an accepted upload is lost after a power cut although its bytes
are still on the disk, or a file that belongs to someone else is taken for it.
"""

from __future__ import annotations

import errno
import hashlib
from collections.abc import Callable
from pathlib import Path

import pytest
from sqlmodel import Session, col, select

from app.db.models import IngestRequestKind, OwnedStorageObject, StagingLease
from app.db.session import get_session_factory
from app.modules.ingestion.moved_bytes import may_be_restored, restore_moved_bytes
from app.modules.ingestion.staging_leases import (
    create_job_lease,
    open_job_input,
    received_digest,
)
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_ownership import prepare_file

BYTES = b"solid moved\nendsolid moved\n"
DIGEST = hashlib.sha256(BYTES).hexdigest()

type Stage = Callable[[str], tuple[str, Path]]


@pytest.fixture
def stage(db_session: Session, make_user, make_ingest_request, tmp_path: Path) -> Stage:
    """An accepted upload with its staged file and lease."""
    owner = make_user()

    def make(name: str) -> tuple[str, Path]:
        request = make_ingest_request(owner, kind=IngestRequestKind.UPLOAD)
        path = tmp_path / f"{name}.stl"
        path.write_bytes(BYTES)
        create_job_lease(
            db_session,
            job_id=request.job_id,
            owner_user_id=request.owner_user_id,
            path=path,
            size_bytes=len(BYTES),
            sha256=DIGEST,
        )
        db_session.commit()
        return request.job_id, path

    return make


def _move(session: Session, staged: Path) -> str:
    """What an attempt killed between its move and its File row leaves behind."""
    backend = get_backend()
    key = backend.blob_key(staged.stem, 1, staged.name)
    prepare_file(
        session,
        backend,
        key,
        staged,
        object_kind="artifact",
        sha256=DIGEST,
        move=True,
    )
    session.commit()
    assert not staged.exists()
    return key


def _lease(session: Session, job_id: str) -> StagingLease:
    session.expire_all()
    return session.exec(select(StagingLease).where(StagingLease.job_id == job_id)).one()


def _restore(session: Session, job_id: str) -> None:
    session.rollback()
    restore_moved_bytes(get_session_factory(), job_id)
    session.expire_all()


class TestRestoreMovedBytes:
    def test_takes_the_copy_a_killed_recovery_left(
        self, db_session: Session, stage: Stage
    ) -> None:
        job_id, staged = stage("twice")
        _move(db_session, staged)
        staged.write_bytes(BYTES)

        _restore(db_session, job_id)

        assert received_digest(db_session, job_id, staged) == DIGEST
        with open_job_input(db_session, job_id) as path:
            assert path.read_bytes() == BYTES

    def test_leaves_a_file_with_other_bytes_alone(
        self, db_session: Session, stage: Stage
    ) -> None:
        job_id, staged = stage("foreign")
        _move(db_session, staged)
        foreign = BYTES.swapcase()
        staged.write_bytes(foreign)
        inode = staged.stat().st_ino

        _restore(db_session, job_id)

        assert (staged.read_bytes(), staged.stat().st_ino) == (foreign, inode)
        assert received_digest(db_session, job_id, staged) is None

    def test_does_not_follow_a_link_to_the_same_bytes(
        self, db_session: Session, stage: Stage, tmp_path: Path
    ) -> None:
        job_id, staged = stage("linked")
        _move(db_session, staged)
        target = tmp_path / "elsewhere.stl"
        target.write_bytes(BYTES)
        staged.symlink_to(target)

        _restore(db_session, job_id)

        assert staged.is_symlink()
        assert received_digest(db_session, job_id, staged) is None

    def test_gives_no_identity_to_a_receipt_that_never_had_one(
        self, db_session: Session, stage: Stage
    ) -> None:
        job_id, staged = stage("unidentified")
        lease = _lease(db_session, job_id)
        lease.device = lease.inode = lease.ctime_ns = None
        db_session.add(lease)
        db_session.commit()

        _restore(db_session, job_id)

        assert _lease(db_session, job_id).inode is None
        assert staged.read_bytes() == BYTES

    def test_reports_an_object_it_could_not_read(
        self, db_session: Session, stage: Stage, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        job_id, staged = stage("full")
        key = _move(db_session, staged)

        def full(_backend: object, _key: str, dest: Path, **_kw: object) -> None:
            dest.write_bytes(BYTES[:4])
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(type(get_backend()), "download_to_path", full)

        with pytest.raises(OSError, match="No space left on device"):
            _restore(db_session, job_id)

        assert get_backend().exists(key)
        assert [path for path in staged.parent.iterdir() if path.is_file()] == []

    @pytest.mark.parametrize("error", [errno.EIO, errno.ENOENT])
    def test_uses_its_own_object_when_another_imports_fails(
        self,
        db_session: Session,
        stage: Stage,
        monkeypatch: pytest.MonkeyPatch,
        error: int,
    ) -> None:
        _other, other_staged = stage("other")
        job_id, staged = stage("mine")
        _move(db_session, other_staged)
        _move(db_session, staged)
        first = db_session.exec(
            select(OwnedStorageObject.key).order_by(col(OwnedStorageObject.id))
        ).all()
        backend = type(get_backend())
        read, tried = backend.download_to_path, []

        def once_broken(self: object, key: str, dest: Path, **kw: object) -> None:
            tried.append(key)
            if len(tried) == 1:
                raise OSError(error, "unreadable")
            read(self, key, dest, **kw)

        monkeypatch.setattr(backend, "download_to_path", once_broken)

        _restore(db_session, job_id)

        assert sorted(tried) == sorted(first)
        assert received_digest(db_session, job_id, staged) == DIGEST


class TestMayBeRestored:
    def test_bytes_still_in_storage_can_be(
        self, db_session: Session, stage: Stage
    ) -> None:
        job_id, staged = stage("stored")
        _move(db_session, staged)

        assert may_be_restored(db_session, _lease(db_session, job_id))

    def test_bytes_that_are_nowhere_cannot_be(
        self, db_session: Session, stage: Stage
    ) -> None:
        job_id, staged = stage("gone")
        staged.unlink()

        assert not may_be_restored(db_session, _lease(db_session, job_id))
