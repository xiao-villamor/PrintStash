"""An archive selection rebuilds its nested view on every attempt."""

from __future__ import annotations

import hashlib

import pytest
from sqlmodel import select

from app.core.cancellation import cancellation_scope
from app.db.models import File, IngestionEntry, IngestRequestKind, JobState
from app.db.session import get_session_factory
from app.modules.ingestion import background, importer, staging_leases
from app.modules.work.jobs import jobs
from tests._env import use_local_storage
from tests.factories.content import binary_stl, seven_zip_bytes, zip_bytes
from tests.factories.ops import build_job_context

ARM = binary_stl(triangles=5)
HAND = binary_stl(triangles=6)
NAMES = ["parts/arm.zip/arm.stl", "parts/arm.zip/hand.7z/hand.stl"]
FOLDERS = frozenset({"parts/arm.zip", "parts/arm.zip/hand.7z"})


def _prepare(make_user, make_ingest_request, tmp_path, label: str):
    use_local_storage(tmp_path)
    owner = make_user(label)
    request = make_ingest_request(owner, kind=IngestRequestKind.ARCHIVE_SELECTION)
    layer2 = zip_bytes({"arm.stl": ARM, "hand.7z": seven_zip_bytes({"hand.stl": HAND})})
    data = zip_bytes({"parts/arm.zip": layer2})
    archive = tmp_path / "bundle.zip"
    archive.write_bytes(data)
    with get_session_factory().scoped_session() as session:
        staging_leases.create_job_lease(
            session,
            job_id=request.job_id,
            owner_user_id=owner.id,
            path=archive,
            size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            check_capacity=False,
        )
        session.commit()
    return owner, request, archive


def _run(owner, request, archive, *, folders: frozenset[str] = FOLDERS) -> None:
    context = build_job_context(request.job_id)
    with cancellation_scope(context.cancelled):
        background.run_archive_selection(
            job_context=context,
            archive=archive,
            archive_name=archive.name,
            names=NAMES,
            layers=3,
            archive_folders=folders,
            collection=None,
            tags=None,
            source_url=None,
            actor_user_id=owner.id,
            session_factory=get_session_factory(),
        )


class TestNestedSelection:
    def test_a_resumed_import_publishes_each_nested_entry_once(
        self, make_user, make_ingest_request, tmp_path, monkeypatch
    ) -> None:
        owner, request, archive = _prepare(
            make_user, make_ingest_request, tmp_path, "nested-retry"
        )
        ingest = importer._ingest_one_file
        committed: list[str] = []

        class WorkerLost(BaseException):
            """The worker stops between two entries, as a killed process would."""

        def stop_after_first(path, name, **kwargs):
            if committed:
                raise WorkerLost
            committed.append(name)
            return ingest(path, name, **kwargs)

        monkeypatch.setattr(importer, "_ingest_one_file", stop_after_first)
        with pytest.raises(WorkerLost):
            _run(owner, request, archive)
        monkeypatch.setattr(importer, "_ingest_one_file", ingest)

        _run(owner, request, archive)

        with get_session_factory().scoped_session() as session:
            files = session.exec(select(File)).all()
            receipts = session.exec(
                select(IngestionEntry).where(IngestionEntry.job_id == request.job_id)
            ).all()
        assert sorted(
            file.original_filename
            for file in files
            if file.original_filename.endswith(".stl")
        ) == ["arm.stl", "hand.stl"]
        assert len(receipts) == 2

    def test_fails_when_the_view_opens_other_archives_than_its_review(
        self, make_user, make_ingest_request, tmp_path
    ) -> None:
        owner, request, archive = _prepare(
            make_user, make_ingest_request, tmp_path, "nested-stale"
        )

        _run(owner, request, archive, folders=frozenset({"parts/arm.zip"}))

        status = jobs.get(request.job_id)
        assert status is not None
        assert (status.state, status.error) == (JobState.FAILED, "archive_review_stale")
