"""An external edit cannot transfer an operator's approval or lose a saved upload.

The same scan has to preserve an interrupted import's recovery key and the
names owned by a copy while changing the bytes future decisions will review.
"""

import hashlib
import os
from pathlib import Path

import pytest
from sqlmodel import select

from app.db.models import (
    ExternalLibraryTombstone,
    File,
    FileRevisionStatus,
    FileType,
    JobKind,
    JobState,
)
from app.db.session import get_session_factory
from app.modules.ingestion.commit_outcome import settle_if_committed
from app.modules.ingestion.ingestion import StagedArtifact, commit_staged_artifact
from app.modules.library import revisions, trash
from app.modules.library.source_tombstones import PendingWriteback
from app.modules.sources import external_library
from app.modules.sources.external_library import mounted_files, mounted_scan
from app.modules.work.jobs import jobs
from tests._env import use_local_storage
from tests.factories.ops import build_job_context
from tests.integration.modules.sources.external_library._helpers import (
    enable_feature,
    external_files,
    gcode_bytes,
    stage,
)


@pytest.fixture
def trials(tmp_path, db_session, make_external_library):
    use_local_storage(tmp_path)
    enable_feature(db_session)
    root = tmp_path / "mount"
    root.mkdir()
    library = make_external_library(root, writeback_enabled=True)
    first, second = gcode_bytes("first"), gcode_bytes("second trial")
    for number, payload in enumerate((first, second)):
        PendingWriteback(
            library.id, f"pending-{number}.gcode", hashlib.sha256(payload).hexdigest()
        ).reserve(db_session)
    db_session.commit()
    return library.id, root, first, second


def _scan(library_id):
    summary = external_library.scan_library(library_id)
    assert not summary["errors"] and not summary["aborted"]
    return summary


def _move(session, file, path):
    Path(file.path).rename(path)
    summary = _scan(file.external_library_id)
    assert summary["moved"] == 1
    assert summary["added"] == summary["removed"] == 0
    session.refresh(file)
    assert Path(file.path) == path
    assert file.deleted_at is None and not file.is_recommended


class TestPrepareGcodeRefresh:
    def test_replacement_follows_a_copy_back_to_its_earlier_names(
        self, db_session, trials
    ):
        library_id, root, first, second = trials
        a, b, c = (root / f"{letter}.gcode" for letter in "abc")
        other = root / "other.gcode"
        a.write_bytes(first)
        other.write_bytes(first)
        assert _scan(library_id)["added"] == 2
        copy = db_session.exec(select(File).where(File.path == str(a))).one()
        _move(db_session, copy, b)
        identity = copy.ingestion_key
        copy.is_recommended = True
        copy.revision_status = FileRevisionStatus.KNOWN_GOOD
        db_session.commit()

        b.write_bytes(second)
        assert _scan(library_id)["updated"] == 1

        db_session.refresh(copy)
        assert copy.sha256 == hashlib.sha256(second).hexdigest()
        assert copy.revision_status == FileRevisionStatus.NEEDS_TEST
        assert copy.manual_promotion_only and not copy.is_recommended
        for path in (c, a, b):
            _move(db_session, copy, path)
            assert copy.ingestion_key == identity
        reservations = {
            row.source_key: row.sha256
            for row in db_session.exec(
                select(ExternalLibraryTombstone).where(
                    ExternalLibraryTombstone.library_id == library_id
                )
            )
        }
        assert all(reservations[p.name] == copy.sha256 for p in (a, b, c))
        assert reservations[other.name] == hashlib.sha256(first).hexdigest()

    def test_refresh_preserves_recovery_of_a_committed_upload(
        self, db_session, trials, make_job
    ):
        library_id, root, _, second = trials
        job = make_job(kind=JobKind.INGESTION_UPLOAD)
        name = "uploaded.gcode"
        context = build_job_context(job.id)
        committed = commit_staged_artifact(
            StagedArtifact(
                staged_path=stage(name, gcode_bytes("ordinary")),
                original_filename=name,
                model_name="Independent upload",
                file_type=FileType.GCODE,
                target_library_id=library_id,
            ),
            ingestion_key=job.id,
        )
        file = db_session.get_one(File, committed.file_id)
        original = Path(file.path)
        assert original.parent == root and file.ingestion_key == job.id

        original.write_bytes(second)
        assert _scan(library_id)["updated"] == 1

        assert settle_if_committed(
            context, original_filename=name, session_factory=get_session_factory()
        )
        db_session.refresh(job)
        db_session.refresh(file)
        assert job.state == JobState.COMPLETED
        status = jobs.get(job.id)
        assert status is not None and status.file_id == file.id == committed.file_id
        assert file.ingestion_key == job.id
        assert file.manual_promotion_only and not file.is_recommended
        _move(db_session, file, root / "renamed.gcode")
        _move(db_session, file, original)
        assert file.ingestion_key == job.id

    def test_a_changed_reservation_blocks_refresh(self, db_session, trials):
        library_id, root, first, second = trials
        path = root / "copy.gcode"
        path.write_bytes(first)
        assert _scan(library_id)["added"] == 1
        file = db_session.exec(select(File).where(File.path == str(path))).one()
        guard = db_session.exec(
            select(ExternalLibraryTombstone).where(
                ExternalLibraryTombstone.library_id == library_id,
                ExternalLibraryTombstone.source_key == path.name,
            )
        ).one()
        guard.reason = "pending_writeback"
        guard.sha256 = "e" * 64
        db_session.commit()
        path.write_bytes(second)

        summary = external_library.scan_library(library_id)

        assert summary["updated"] == 0
        assert summary["errors"] == [f"{path}: writeback_claim_changed"]
        db_session.refresh(guard)
        db_session.refresh(file)
        assert guard.reason == "pending_writeback"
        assert guard.sha256 == "e" * 64
        assert file.sha256 == hashlib.sha256(first).hexdigest()


class TestApplyMoves:
    def test_trashing_a_moving_upload_never_claims_an_experimental_name(
        self, db_session, trials, make_job, make_user, monkeypatch
    ):
        library_id, root, _, _ = trials
        job = make_job(kind=JobKind.INGESTION_UPLOAD)
        actor = make_user(superuser=True)
        name = "initial.gcode"
        committed = commit_staged_artifact(
            StagedArtifact(
                staged_path=stage(name, gcode_bytes("ordinary")),
                original_filename=name,
                model_name="Independent upload",
                file_type=FileType.GCODE,
                target_library_id=library_id,
            ),
            ingestion_key=job.id,
        )
        file = db_session.get_one(File, committed.file_id)
        renamed = Path(file.path).rename(root / "renamed.gcode")
        assert _scan(library_id)["moved"] == 1
        db_session.refresh(file)
        assert file.ingestion_key == job.id and not file.manual_promotion_only
        target = renamed.rename(root / "again.gcode")
        compare = mounted_scan.compare_with_catalog

        def trash_after_comparison(*args, **kwargs):
            changes = compare(*args, **kwargs)
            assert changes.moves.files[str(target)].id == file.id
            revisions.remove_revision(db_session, actor, file.model_id, file.id)
            return changes

        with monkeypatch.context() as patch:
            patch.setattr(mounted_scan, "compare_with_catalog", trash_after_comparison)
            assert _scan(library_id)["moved"] == 0
        trash.restore_resource(db_session, file)

        result = _scan(library_id)

        assert result["moved"] == 1
        assert result["added"] == result["removed"] == 0
        db_session.refresh(file)
        assert file.path == str(target) and file.deleted_at is None
        assert file.is_recommended and not file.manual_promotion_only

    def test_a_changed_move_cannot_carry_a_recommendation_to_trial_bytes(
        self, db_session, trials, monkeypatch
    ) -> None:
        library_id, nas, first, _ = trials
        (nas / "a.gcode").write_bytes(gcode_bytes("other"))
        (nas / "b.gcode").write_bytes(first)
        assert _scan(library_id)["added"] == 2
        files = {f.original_filename: f for f in external_files(db_session)}
        original, trial = files["a.gcode"], files["b.gcode"]
        assert original.is_recommended
        assert trial.manual_promotion_only and not trial.is_recommended
        target = (nas / "a.gcode").rename(nas / "renamed.gcode")
        compare = mounted_scan.compare_with_catalog

        def overwrite_after_comparison(*args, **kwargs):
            changes = compare(*args, **kwargs)
            assert changes.moves.files[str(target)].id == original.id
            stamp = target.stat()
            target.write_bytes((nas / "b.gcode").read_bytes())
            assert target.stat().st_size == stamp.st_size
            os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            return changes

        with monkeypatch.context() as patch:
            patch.setattr(
                mounted_scan, "compare_with_catalog", overwrite_after_comparison
            )
            summary = external_library.scan_library(library_id)

        assert not summary["errors"] and summary["moved"] == 0
        assert not any(row.path == str(target) for row in external_files(db_session))
        assert external_library.scan_library(library_id)["added"] == 1
        found = db_session.exec(select(File).where(File.path == str(target))).one()
        assert found.sha256 == trial.sha256
        assert found.manual_promotion_only and not found.is_recommended

    def test_an_aborted_move_leaves_the_original_export_usable(
        self, db_session, trials, monkeypatch
    ):
        library_id, root, _, _ = trials
        source = root / "export.gcode"
        source.write_bytes(gcode_bytes("export"))
        assert _scan(library_id)["added"] == 1
        file = db_session.exec(select(File).where(File.path == str(source))).one()
        assert file.is_recommended and not file.manual_promotion_only
        identity = file.ingestion_key
        PendingWriteback(library_id, "saving.gcode", file.sha256).reserve(db_session)
        db_session.commit()
        target = source.rename(root / "renamed.gcode")
        prepare = mounted_files.prepare_trial_move
        replacement = gcode_bytes("replacement")

        def replace_before_verification(*args, **kwargs):
            accepted = prepare(*args, **kwargs)
            target.write_bytes(replacement)
            return accepted

        with monkeypatch.context() as patch:
            patch.setattr(
                mounted_files, "prepare_trial_move", replace_before_verification
            )
            result = external_library.scan_library(library_id)

        assert (
            result["aborted"]
            and result["error"] == "scan_failed: external_file_changed"
        )
        assert result["moved"] == 0
        db_session.refresh(file)
        assert file.path == str(source) and file.ingestion_key == identity
        assert file.is_recommended and not file.manual_promotion_only
        target.rename(source)
        assert _scan(library_id)["updated"] == 1
        db_session.refresh(file)
        assert file.sha256 == hashlib.sha256(replacement).hexdigest()
        assert file.is_recommended and not file.manual_promotion_only
