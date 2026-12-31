"""Cancelling or retrying a library import acts only on its own staged archive.

The archive a person uploaded stays staged until the import completes. Cancelling must
free it, a retry must find it, and neither may touch what another import is reading.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from sqlmodel import Session

from app.core.time import ensure_utc, utcnow
from app.db.models import Job, JobKind, JobState, User
from app.modules.ingestion import staging_leases
from app.modules.ingestion.library_transfer import jobs
from tests.factories import build_job, build_user


@pytest.fixture
def owner(db_session: Session) -> User:
    return build_user(db_session)


def _staged_import(session: Session, owner: User, archive: Path) -> Job:
    archive.write_bytes(b"archive")
    job = build_job(
        session,
        kind=JobKind.INGESTION_LIBRARY_IMPORT,
        state=JobState.FAILED,
        owner=owner,
    )
    job.subject_key = f"job/{job.id}"
    staging_leases.create_job_lease(
        session,
        job_id=job.id,
        owner_user_id=owner.id,
        path=archive,
        size_bytes=archive.stat().st_size,
        sha256="a" * 64,
    )
    session.commit()
    return job


class TestCancelImport:
    def test_frees_only_the_archive_of_the_cancelled_import(
        self, db_session: Session, owner: User, tmp_path: Path
    ) -> None:
        cancelled = _staged_import(db_session, owner, tmp_path / "cancelled.zip")
        other = _staged_import(db_session, owner, tmp_path / "other.zip")
        [definition] = jobs.definitions()

        definition.cancel(db_session, cancelled.subject_key)
        db_session.commit()

        assert not (tmp_path / "cancelled.zip").exists()
        assert staging_leases.job_leases(db_session, cancelled.id) == []
        assert (tmp_path / "other.zip").read_bytes() == b"archive"
        assert len(staging_leases.job_leases(db_session, other.id)) == 1


class TestRetryImport:
    def test_keeps_the_staged_archive_for_longer(
        self, db_session: Session, owner: User, tmp_path: Path
    ) -> None:
        job = _staged_import(db_session, owner, tmp_path / "library.zip")
        [lease] = staging_leases.job_leases(db_session, job.id)
        lease.expires_at = utcnow() + timedelta(minutes=1)
        db_session.commit()
        [definition] = jobs.definitions()

        assert definition.retry(db_session, job.subject_key) is True
        db_session.commit()

        db_session.refresh(lease)
        assert ensure_utc(lease.expires_at) > utcnow() + timedelta(hours=1)

    def test_is_refused_once_the_archive_is_gone(
        self, db_session: Session, owner: User, tmp_path: Path
    ) -> None:
        job = _staged_import(db_session, owner, tmp_path / "library.zip")
        (tmp_path / "library.zip").unlink()
        [definition] = jobs.definitions()

        assert definition.retry(db_session, job.subject_key) is False
