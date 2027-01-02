"""A mounted scan that is disturbed half way never turns a doubt into a deletion.

The disturbance arrives through the Job's progress report for a file, which is
the moment a real share drops or a slicer saves over a file being scanned.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    ExternalLibrary,
    ExternalLibraryScanStatus,
    File,
    JobKind,
    Metadata,
    Model,
)
from app.db.session import get_session_factory
from app.modules.library import trash
from app.modules.sources import external_library
from app.modules.sources.external_library import mounted_scan
from app.modules.storage.hashing import sha256_file
from tests._env import use_local_storage
from tests.factories import build_external_library
from tests.factories.ops import build_job, build_job_context
from tests.integration.modules.sources.external_library._helpers import (
    drop_gcode,
    enable_feature,
    external_files,
)


class DisturbedContext:
    """A Job context that runs *disturb* once, before the *at*-th file is read."""

    def __init__(self, inner, disturb: Callable[[str], None], *, at: int = 1) -> None:
        self.inner = inner
        self.disturb = disturb
        self.remaining = at

    def update(self, **fields) -> None:
        self.inner.update(**fields)
        if "current_item" in fields:
            self.remaining -= 1
            if self.remaining == 0:
                self.disturb(fields["current_item"])

    def __getattr__(self, name):
        return getattr(self.inner, name)


@pytest.fixture
def nas(tmp_path: Path, db_session: Session) -> Iterator[Path]:
    use_local_storage(tmp_path)
    enable_feature(db_session)
    root = tmp_path / "nas"
    root.mkdir()
    yield root


@pytest.fixture
def disturbed(db_session: Session):
    """Scan a library while *disturb* happens to it."""

    def scan(
        library: ExternalLibrary, disturb: Callable[[str], None], *, at: int = 1
    ) -> dict:
        job = build_job(
            db_session, kind=JobKind.SOURCES_SCAN, subject=f"library/{library.id}"
        )
        return external_library.scan_library(
            library.id,
            job_context=DisturbedContext(build_job_context(job.id), disturb, at=at),
        )

    return scan


def _names(session: Session) -> set[str]:
    return {Path(row.path).name for row in external_files(session)}


class TestDisturbedScan:
    def test_a_scan_cut_between_files_keeps_what_it_indexed(
        self, nas: Path, db_session: Session, disturbed
    ) -> None:
        for name in ("kept.gcode", "gone.gcode"):
            drop_gcode(nas, name, marker=name)
        library = build_external_library(db_session, nas)
        external_library.scan_library(library.id)
        (nas / "gone.gcode").unlink()
        (nas / "kept.gcode").unlink()
        for name in ("new-1.gcode", "new-2.gcode"):
            drop_gcode(nas, name, marker=name)
        drop_gcode(nas, "kept.gcode", marker="kept.gcode")

        def cut(_name: str) -> None:
            raise asyncio.CancelledError

        with pytest.raises(asyncio.CancelledError):
            disturbed(library, cut, at=3)

        after_cut = _names(db_session)
        assert {"kept.gcode", "gone.gcode"} < after_cut
        db_session.refresh(library)
        assert library.last_scan_status == ExternalLibraryScanStatus.RUNNING

        library.scan_claim_expires_at = utcnow() - timedelta(minutes=1)
        db_session.add(library)
        db_session.commit()
        assert external_library.libraries_due_for_scan(db_session) == [library.id]

        summary = external_library.scan_library(library.id)

        assert summary["removed"] == 1
        assert summary["added"] == 4 - len(after_cut)
        assert _names(db_session) == {"kept.gcode", "new-1.gcode", "new-2.gcode"}

    def test_a_new_file_saved_over_during_the_scan_waits_for_the_next(
        self, nas: Path, db_session: Session, disturbed
    ) -> None:
        path = drop_gcode(nas, "growing.gcode", marker="first half")
        library = build_external_library(db_session, nas)

        def save_over(_name: str) -> None:
            with path.open("ab") as output:
                output.write(b"; second half\n")

        summary = disturbed(library, save_over)

        assert (summary["added"], summary["aborted"]) == (0, False)
        assert summary["errors"] == [f"{path}: external_file_changed"]
        assert external_files(db_session) == []
        db_session.refresh(library)
        assert library.last_scan_status == ExternalLibraryScanStatus.PARTIAL

        assert external_library.scan_library(library.id)["added"] == 1
        assert external_files(db_session)[0].sha256 == sha256_file(path)

    def test_an_indexed_file_saved_over_during_the_scan_keeps_its_row(
        self, nas: Path, db_session: Session, disturbed
    ) -> None:
        path = drop_gcode(nas, "part.gcode", marker="v1")
        library = build_external_library(db_session, nas)
        external_library.scan_library(library.id)
        indexed = external_files(db_session)[0]
        before = (indexed.id, indexed.sha256, indexed.size_bytes)
        drop_gcode(nas, "part.gcode", marker="version two")

        summary = disturbed(
            library, lambda _name: drop_gcode(nas, "part.gcode", marker="v3, longer")
        )

        assert (summary["updated"], summary["removed"]) == (0, 0)
        assert summary["errors"] == [f"{path}: external_file_changed"]
        kept = external_files(db_session)[0]
        assert (kept.id, kept.sha256, kept.size_bytes) == before

        assert external_library.scan_library(library.id)["updated"] == 1

    def test_a_root_that_disappears_while_files_are_read_retires_nothing(
        self, tmp_path: Path, nas: Path, db_session: Session, disturbed
    ) -> None:
        for name in ("kept.gcode", "deleted.gcode"):
            drop_gcode(nas, name, marker=name)
        library = build_external_library(db_session, nas)
        external_library.scan_library(library.id)
        (nas / "deleted.gcode").unlink()

        summary = disturbed(
            library, lambda _name: os.rename(nas, tmp_path / "unplugged")
        )

        assert summary["error"] == "root_changed_during_scan"
        assert (summary["aborted"], summary["removed"]) == (True, 0)
        assert _names(db_session) == {"kept.gcode", "deleted.gcode"}
        db_session.refresh(library)
        assert library.last_scan_status == ExternalLibraryScanStatus.ERROR
        assert library.scan_claim_token is None

        os.rename(tmp_path / "unplugged", nas)
        assert external_library.scan_library(library.id)["removed"] == 1


def _model_of(session: Session, name: str) -> Model:
    return session.exec(select(Model).where(Model.name == Path(name).stem)).one()


def _purge(name: str) -> None:
    """Delete a file's row for good, as purging the Trash does."""
    with get_session_factory().scoped_session() as session:
        row = session.exec(select(File).where(File.path.endswith(name))).one()
        for metadata in session.exec(
            select(Metadata).where(Metadata.file_id == row.id)
        ).all():
            session.delete(metadata)
        session.flush()
        session.delete(row)
        session.commit()


class TestUserActsDuringTheScan:
    """The scan compares once and applies later; a person can act in between."""

    @pytest.fixture
    def library(self, nas: Path, db_session: Session) -> ExternalLibrary:
        for name in ("a.gcode", "b.gcode"):
            drop_gcode(nas, name, marker=name)
        library = build_external_library(db_session, nas)
        external_library.scan_library(library.id)
        return library

    def test_a_changed_move_cannot_carry_a_recommendation_to_trial_bytes(
        self, nas: Path, db_session: Session, library: ExternalLibrary, monkeypatch
    ) -> None:
        assert library.id is not None
        files = {f.original_filename: f for f in external_files(db_session)}
        original, trial = files["a.gcode"], files["b.gcode"]
        assert original.is_recommended
        trial.is_recommended = False
        trial.manual_promotion_only = True
        db_session.commit()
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
            summary = external_library.scan_library(library.id)

        assert not summary["errors"] and summary["moved"] == 0
        assert not any(row.path == str(target) for row in external_files(db_session))
        assert external_library.scan_library(library.id)["added"] == 1
        found = db_session.exec(select(File).where(File.path == str(target))).one()
        assert found.sha256 == trial.sha256
        assert found.manual_promotion_only and not found.is_recommended

    def test_a_model_trashed_during_the_scan_stays_trashed(
        self, nas: Path, db_session: Session, disturbed, library: ExternalLibrary
    ) -> None:
        drop_gcode(nas, "b.gcode", marker="b edited")

        def trash_it(_name: str) -> None:
            with get_session_factory().scoped_session() as session:
                trash.soft_delete_model(session, _model_of(session, "b.gcode"))
                session.commit()

        summary = disturbed(library, trash_it)

        assert (summary["added"], summary["errors"]) == (0, [])
        db_session.expire_all()
        assert _model_of(db_session, "b.gcode").deleted_at is not None
        assert external_library.scan_library(library.id)["added"] == 0

    def test_a_model_restored_during_the_scan_stays_restored(
        self, db_session: Session, disturbed, library: ExternalLibrary
    ) -> None:
        trash.soft_delete_model(db_session, _model_of(db_session, "b.gcode"))
        db_session.commit()

        def restore(_name: str) -> None:
            with get_session_factory().scoped_session() as session:
                trash.restore_model(session, _model_of(session, "b.gcode"))

        summary = disturbed(library, restore)

        assert (summary["added"], summary["removed"]) == (0, 0)
        db_session.expire_all()
        assert _model_of(db_session, "b.gcode").deleted_at is None
        assert _names(db_session) == {"a.gcode", "b.gcode"}

    def test_a_model_refiled_during_the_scan_keeps_its_new_collection(
        self, db_session: Session, disturbed, library: ExternalLibrary, make_collection
    ) -> None:
        shelf_id = make_collection(name="Shelf").id

        def refile(_name: str) -> None:
            with get_session_factory().scoped_session() as session:
                model = _model_of(session, "b.gcode")
                model.collection_id = shelf_id
                session.add(model)
                session.commit()

        disturbed(library, refile)

        db_session.expire_all()
        assert _model_of(db_session, "b.gcode").collection_id == shelf_id

    @pytest.mark.parametrize("change", ["deleted", "edited", "moved"])
    def test_a_changed_file_purged_during_the_scan_does_not_stop_it(
        self,
        nas: Path,
        db_session: Session,
        disturbed,
        library: ExternalLibrary,
        monkeypatch: pytest.MonkeyPatch,
        change: str,
    ) -> None:
        apply = {
            "deleted": lambda: (nas / "b.gcode").unlink(),
            "edited": lambda: drop_gcode(nas, "b.gcode", marker="b edited"),
            "moved": lambda: (nas / "b.gcode").rename(nas / "c.gcode"),
        }
        apply[change]()
        compare = mounted_scan.compare_with_catalog

        def compare_then_purge(*args, **options):
            changes = compare(*args, **options)
            _purge("b.gcode")
            return changes

        monkeypatch.setattr(mounted_scan, "compare_with_catalog", compare_then_purge)

        summary = external_library.scan_library(library.id)

        assert (summary["aborted"], summary["errors"]) == (False, [])
        assert _names(db_session) == {"a.gcode"}
