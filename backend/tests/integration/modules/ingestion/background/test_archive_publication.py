"""ZIP lookahead preserves publication order, durable membership and safe retries."""

from __future__ import annotations

import hashlib
import json

import pytest
from sqlmodel import select

import app.modules.ingestion.background as ingest_background
from app.core.config import _overlay
from app.db.models import File
from app.db.session import get_session_factory
from app.modules.ingestion import importer
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.work.jobs import jobs
from tests.factories.ops import build_job_context


@pytest.fixture
def archive_admin(make_user):
    return make_user("archive-admin", superuser=True)


class TestArchivePublication:
    def test_next_member_sync_overlaps_the_first_publication(
        self, archive_admin, make_ingest_request, tmp_path, monkeypatch, local_storage
    ):
        import threading

        from app.db.models import IngestRequestKind
        from app.modules.ingestion import ingestion
        from tests.factories.content import gcode, zip_bytes

        request = make_ingest_request(
            archive_admin,
            kind=IngestRequestKind.ARCHIVE_SELECTION,
            selection_json=json.dumps({"_entry_identity_version": 1}),
        )
        bodies = {f"member-{i}.gcode": gcode(marker=str(i)) for i in range(3)}
        source = tmp_path / "selection.zip"
        source.write_bytes(zip_bytes(bodies, compress=False))
        monkeypatch.setitem(_overlay, "ingestion_batch_max_files", 2)
        reads = []
        publications = []
        synced = threading.Event()
        extract = importer.extract_selected_archive_entries
        publish = ingestion._publish

        def observe_extract(*args, **kwargs):
            # Real extraction returns only after validating and syncing the bytes.
            files = extract(*args, **kwargs)
            [(path, name)] = files
            reads.append((name, threading.get_ident()))
            if name == "member-1.gcode" and path.read_bytes() == bodies[name]:
                synced.set()
            return files

        def observe_publication(session, command, *args):
            if not publications:
                synced.wait(timeout=3)
            publications.append((command.original_filename, len(reads)))
            return publish(session, command, *args)

        monkeypatch.setattr(
            importer, "extract_selected_archive_entries", observe_extract
        )
        monkeypatch.setattr(ingestion, "_publish", observe_publication)
        ingest_background.run_archive_selection(
            job_context=build_job_context(request.job_id),
            archive=source,
            archive_name=source.name,
            names=list(bodies),
            layers=1,
            archive_folders=frozenset(),
            collection=None,
            tags=None,
            source_url=None,
            actor_user_id=archive_admin.id,
            session_factory=get_session_factory(),
        )

        assert publications[0] == ("member-0.gcode", 2)
        assert [name for name, _ in publications] == list(bodies)
        assert [name for name, _ in reads] == list(bodies)
        assert len({thread for _, thread in reads}) == 1
        with get_session_factory().scoped_session() as session:
            files = session.exec(select(File).order_by(File.id)).all()
            assert [
                get_backend().read_bytes(f.path)
                for f in files
                if f.original_filename in bodies
            ] == list(bodies.values())

    def test_directory_sync_failure_does_not_acknowledge_a_prepared_member(
        self, archive_admin, make_ingest_request, tmp_path, monkeypatch, local_storage
    ):
        import errno
        import os

        from app.core.cancellation import cancellation_scope
        from app.db.models import IngestRequestKind, JobState
        from app.modules.ingestion import staging_leases
        from app.modules.storage.storage_backend.local import LocalStorageBackend
        from app.modules.work import service
        from tests.factories.content import gcode, zip_bytes

        request = make_ingest_request(
            archive_admin,
            kind=IngestRequestKind.ARCHIVE_SELECTION,
            selection_json=json.dumps({"_entry_identity_version": 1}),
        )
        members = {f"sync-{i}.gcode": gcode(marker=f"sync-{i}") for i in range(3)}
        source = tmp_path / "sync.zip"
        source.write_bytes(zip_bytes(members, compress=False))
        monkeypatch.setitem(_overlay, "ingestion_batch_max_files", 2)
        with get_session_factory().scoped_session() as session:
            staging_leases.create_job_lease(
                session,
                job_id=request.job_id,
                owner_user_id=archive_admin.id,
                path=source,
                size_bytes=source.stat().st_size,
                sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
            )
            session.commit()
        link = LocalStorageBackend._link_staged
        sync = os.fsync
        publications = []
        failed = []

        def observe_link(self, src, staged, dest, parent_fd, *args, **kwargs):
            publications.append(dest)

            def fail_destination(fd):
                if fd == parent_fd and len(publications) == 2:
                    failed.append(dest)
                    raise OSError(errno.EIO, "destination sync")
                return sync(fd)

            with monkeypatch.context() as fault:
                fault.setattr(os, "fsync", fail_destination)
                return link(self, src, staged, dest, parent_fd, *args, **kwargs)

        def select_archive():
            context = build_job_context(request.job_id)
            with cancellation_scope(context.cancelled):
                ingest_background.run_archive_selection(
                    job_context=context,
                    archive=source,
                    archive_name=source.name,
                    names=list(members),
                    layers=1,
                    archive_folders=frozenset(),
                    collection=None,
                    tags=None,
                    source_url=None,
                    actor_user_id=archive_admin.id,
                    session_factory=get_session_factory(),
                )

        def committed():
            with get_session_factory().scoped_session() as session:
                return [
                    (row.id, row.original_filename, get_backend().read_bytes(row.path))
                    for row in session.exec(select(File).order_by(File.id))
                    if row.original_filename in members
                ]

        with monkeypatch.context() as fault:
            fault.setattr(LocalStorageBackend, "_link_staged", observe_link)
            select_archive()
        assert len(publications) >= 2
        assert failed == [publications[1]]
        first, third = committed()
        assert first[1:] == ("sync-0.gcode", members["sync-0.gcode"])
        assert third[1:] == ("sync-2.gcode", members["sync-2.gcode"])
        status = jobs.get(request.job_id)
        assert status is not None and status.failed == 1
        service.retry(request.job_id, actor=archive_admin)
        select_archive()
        status = jobs.get(request.job_id)
        assert status is not None and status.state is JobState.COMPLETED
        assert status.failed == 0
        files = committed()
        assert files[:2] == [first, third]
        assert sorted(row[1:] for row in files) == list(members.items())
