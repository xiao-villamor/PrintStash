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
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import ExternalLibrary, ExternalLibraryScanStatus, JobKind
from app.modules.sources import external_library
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
