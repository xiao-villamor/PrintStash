"""A rescan pays for what changed, not for what a source holds.

Every enabled source is rescanned on its schedule, and nearly every rescan finds
nothing to do. Each used to load every indexed file again, one statement per
file. A statement count does not depend on the machine, so it is what these
tests hold. The rest of the file proves the shortcut never hides a change: the
bytes are still read again when they are due, and one source never judges
another's files.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import ExternalLibraryArchiveMode, File, Model
from app.modules.library import trash
from app.modules.sources import external_library
from app.modules.sources.external_library.source_markers import HASH_MAX_AGE
from tests._env import use_local_storage
from tests._statements import StatementLog
from tests.factories import build_external_library
from tests.factories.content import zip_bytes
from tests.integration.modules.sources.external_library._helpers import (
    drop_gcode,
    enable_feature,
    external_files,
    gcode_bytes,
)


@pytest.fixture
def nas(tmp_path: Path, db_session: Session) -> Path:
    use_local_storage(tmp_path)
    enable_feature(db_session)
    root = tmp_path / "nas"
    root.mkdir()
    return root


def _lay_files(root: Path, count: int) -> None:
    for index in range(count):
        drop_gcode(root / f"Pack {index}", "part.gcode", marker=f"{root}-{index}")


def _lay_archives(root: Path, count: int) -> None:
    for index in range(count):
        folder = root / f"Kit {index}"
        folder.mkdir(parents=True)
        (folder / "bundle.zip").write_bytes(
            zip_bytes({"part.gcode": gcode_bytes(f"{root}-{index}")})
        )


@pytest.fixture
def rescan_statements(nas: Path, db_session: Session) -> Callable[..., int]:
    """How many statements a rescan runs over *count* items laid out by *lay*."""

    def run(
        count: int,
        lay: Callable[[Path, int], None],
        archives: ExternalLibraryArchiveMode,
        change: Callable[[Path], object] = lambda _root: None,
    ) -> int:
        root = nas / f"{count}"
        lay(root, count)
        library = build_external_library(db_session, root, archive_mode=archives)
        external_library.scan_library(library.id)
        change(root)
        with StatementLog().recording() as log:
            summary = external_library.scan_library(library.id)
        assert summary["errors"] == []
        return log.count

    return run


@pytest.fixture
def loaded_files() -> Iterator[list[int]]:
    """The ids of the File rows loaded while the test runs."""
    loaded: list[int] = []

    def record(row: File, _context) -> None:
        loaded.append(row.id)

    event.listen(File, "load", record)
    yield loaded
    event.remove(File, "load", record)


class TestRescanCost:
    @pytest.mark.parametrize(
        ("lay", "archives"),
        [
            pytest.param(_lay_files, ExternalLibraryArchiveMode.IGNORE, id="files"),
            pytest.param(_lay_archives, ExternalLibraryArchiveMode.LIST, id="listed"),
            pytest.param(_lay_archives, ExternalLibraryArchiveMode.INDEX, id="indexed"),
        ],
    )
    def test_an_unchanged_rescan_runs_as_many_statements_at_any_size(
        self, rescan_statements, lay, archives: ExternalLibraryArchiveMode
    ) -> None:
        assert rescan_statements(12, lay, archives) == rescan_statements(
            2, lay, archives
        )

    def test_one_changed_file_costs_the_same_in_a_larger_source(
        self, rescan_statements
    ) -> None:
        def change(root: Path) -> None:
            drop_gcode(root / "Pack 0", "part.gcode", marker=f"{root} edited")

        ignore = ExternalLibraryArchiveMode.IGNORE

        assert rescan_statements(12, _lay_files, ignore, change) == rescan_statements(
            2, _lay_files, ignore, change
        )

    def test_an_unchanged_rescan_loads_no_file_row(
        self, nas: Path, db_session: Session, loaded_files: list[int]
    ) -> None:
        _lay_files(nas, 3)
        library = build_external_library(db_session, nas)
        external_library.scan_library(library.id)
        loaded_files.clear()

        summary = external_library.scan_library(library.id)

        assert (summary["skipped"], loaded_files) == (3, [])


class TestRescanJudgement:
    @pytest.mark.parametrize(
        ("age", "updated"),
        [
            pytest.param(HASH_MAX_AGE + timedelta(hours=1), 1, id="due"),
            pytest.param(HASH_MAX_AGE - timedelta(hours=1), 0, id="believed"),
        ],
    )
    def test_reads_bytes_changed_behind_the_same_markers_once_they_are_due(
        self, nas: Path, db_session: Session, age: timedelta, updated: int
    ) -> None:
        path = drop_gcode(nas, "part.gcode", marker="one")
        library = build_external_library(db_session, nas)
        external_library.scan_library(library.id)
        before = path.stat()
        path.write_bytes(gcode_bytes("two"))
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert path.stat().st_size == before.st_size
        row = external_files(db_session)[0]
        row.source_verified_at = utcnow() - age
        db_session.add(row)
        db_session.commit()

        summary = external_library.scan_library(library.id)

        assert summary["updated"] == updated

    def test_judges_only_the_files_of_its_own_source(
        self, nas: Path, db_session: Session
    ) -> None:
        (nas / "one").mkdir()
        gone = drop_gcode(nas / "two", "part.gcode", marker="shared")
        drop_gcode(nas / "one", "part.gcode", marker="shared")
        scanned = build_external_library(db_session, nas / "one")
        other = build_external_library(db_session, nas / "two")
        external_library.scan_library(scanned.id)
        external_library.scan_library(other.id)
        gone.unlink()

        summary = external_library.scan_library(scanned.id)

        assert (summary["skipped"], summary["removed"]) == (1, 0)
        assert {row.external_library_id for row in external_files(db_session)} == {
            scanned.id,
            other.id,
        }

    def test_never_indexes_a_symlinked_file(
        self, nas: Path, db_session: Session
    ) -> None:
        target = drop_gcode(nas, "part.gcode", marker="real")
        library = build_external_library(db_session, nas)
        external_library.scan_library(library.id)
        (nas / "link.gcode").symlink_to(target)

        summary = external_library.scan_library(library.id)

        assert (summary["added"], summary["skipped"]) == (0, 1)

    def test_leaves_a_trashed_model_in_the_trash(
        self, nas: Path, db_session: Session
    ) -> None:
        drop_gcode(nas, "part.gcode")
        library = build_external_library(db_session, nas)
        external_library.scan_library(library.id)
        model = db_session.exec(select(Model).where(Model.name == "part")).one()
        trash.soft_delete_model(db_session, model)
        db_session.commit()

        summary = external_library.scan_library(library.id)

        assert (summary["added"], summary["skipped"]) == (0, 1)
        db_session.refresh(model)
        assert model.deleted_at is not None

    def test_a_restored_model_keeps_its_file(
        self, nas: Path, db_session: Session
    ) -> None:
        drop_gcode(nas, "part.gcode")
        library = build_external_library(db_session, nas)
        external_library.scan_library(library.id)
        model = db_session.exec(select(Model).where(Model.name == "part")).one()
        file_id = external_files(db_session)[0].id
        trash.soft_delete_model(db_session, model)
        db_session.commit()
        external_library.scan_library(library.id)
        trash.restore_model(db_session, model)

        summary = external_library.scan_library(library.id)

        assert (summary["added"], summary["skipped"]) == (0, 1)
        assert [row.id for row in external_files(db_session)] == [file_id]
