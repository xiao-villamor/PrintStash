"""A deep NAS tree with long folder names scans completely (#633).

Commercial model packs nest five or six folders deep and spell every level
out in full: the pack, the month, the set, the miniature, the supported or
presupported variant. A folder name of 150 characters is ordinary there, and
the slug chain of six of them is longer than the 512 characters
``collections.path`` once held. SQLite stored all of it, so every test passed;
PostgreSQL raised ``StringDataRightTruncation`` on the first such folder and,
because the scan kept using the failed transaction, on every file after it.

The tree here exceeds each old limit at least once: a folder name over 128
characters, a slug chain over 512 and an absolute file path over 1024.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlmodel import Session, select

from app.db.models import (
    Collection,
    ExternalLibraryCollectionMode,
    ExternalLibraryScanStatus,
    Metadata,
    Model,
)
from app.db.scopes import live
from app.modules.derivatives import producers
from app.modules.sources import external_library
from tests._env import use_local_storage
from tests.factories import build_external_library
from tests.integration.modules.sources.external_library._helpers import (
    LONG_FOLDERS,
    LONG_STEM,
    deep_tree,
    drop_gcode,
    enable_feature,
    external_files,
)


class TestDeepTreeScan:
    def test_the_tree_exceeds_the_old_column_limits(self, tmp_path: Path) -> None:
        leaf = deep_tree(tmp_path / "nas")

        assert max(len(name) for name in LONG_FOLDERS) > 128
        assert sum(len(name) + 1 for name in LONG_FOLDERS) > 512
        assert len(str(leaf / f"{LONG_STEM}.gcode")) > 1024
        assert len(f"{LONG_STEM}.gcode".encode()) <= 255

    def test_mirrors_every_folder_as_a_collection(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        deep_tree(nas)
        library = build_external_library(
            db_session,
            nas,
            name="loot",
            collection_mode=ExternalLibraryCollectionMode.MIRROR,
        )

        external_library.scan_library(library.id)

        db_session.expire_all()
        names = {
            row.name
            for row in db_session.exec(select(Collection).where(live(Collection)))
        }
        assert names == set(LONG_FOLDERS)

    def test_indexes_every_file_of_thedeep_tree(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        leaf = deep_tree(nas)
        library = build_external_library(
            db_session,
            nas,
            name="loot",
            collection_mode=ExternalLibraryCollectionMode.MIRROR,
        )

        summary = external_library.scan_library(library.id)

        assert summary["errors"] == []
        assert summary["added"] == 3
        assert {row.path for row in external_files(db_session)} == {
            str(leaf / f"{LONG_STEM}.gcode"),
            str(leaf / "cloak.gcode"),
            str(nas / LONG_FOLDERS[0] / "cover.gcode"),
        }

    def test_files_models_under_their_own_folder(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        deep_tree(nas)
        library = build_external_library(
            db_session,
            nas,
            name="loot",
            collection_mode=ExternalLibraryCollectionMode.MIRROR,
        )

        external_library.scan_library(library.id)

        db_session.expire_all()
        homes = {
            model.name: db_session.get(Collection, model.collection_id).name
            for model in (
                db_session.get(Model, row.model_id)
                for row in external_files(db_session)
            )
        }
        assert homes == {
            LONG_STEM: LONG_FOLDERS[-1],
            "cloak": LONG_FOLDERS[-1],
            "cover": LONG_FOLDERS[0],
        }

    def test_reports_a_clean_scan(self, tmp_path: Path, db_session: Session) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        deep_tree(nas)
        library = build_external_library(
            db_session,
            nas,
            name="loot",
            collection_mode=ExternalLibraryCollectionMode.MIRROR,
        )

        external_library.scan_library(library.id)

        db_session.refresh(library)
        assert library.last_scan_status == ExternalLibraryScanStatus.OK

    def test_a_rescan_changes_nothing(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        deep_tree(nas)
        library = build_external_library(
            db_session,
            nas,
            name="loot",
            collection_mode=ExternalLibraryCollectionMode.MIRROR,
        )
        external_library.scan_library(library.id)

        summary = external_library.scan_library(library.id)

        assert (summary["added"], summary["skipped"], summary["errors"]) == (
            0,
            3,
            [],
        )


class TestScanFailureBoundary:
    """A database error on one file leaves the transaction usable for the next.

    PostgreSQL aborts a transaction on any failed statement. The scan used to
    carry on with that session, so every later file failed with
    ``PendingRollbackError`` and the scan ended in ERROR.
    """

    @staticmethod
    def _failing_flush(monkeypatch: pytest.MonkeyPatch) -> None:
        real_index = external_library._index_external_file

        def index(session, library, source_path, size, mtime, **options):  # type: ignore[no-untyped-def]
            if source_path.name == "bad.gcode":
                # A NOT NULL column emptied: the flush itself fails.
                library.name = None
                session.flush()
            return real_index(session, library, source_path, size, mtime, **options)

        monkeypatch.setattr(external_library, "_index_external_file", index)

    def test_indexes_the_files_after_a_failed_flush(
        self, tmp_path: Path, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        for name, marker in (("a.gcode", "fa"), ("bad.gcode", "fb"), ("c.gcode", "fc")):
            drop_gcode(nas, name, marker=marker)
        library = build_external_library(db_session, nas, name="nas")
        self._failing_flush(monkeypatch)

        summary = external_library.scan_library(library.id)

        assert (summary["added"], len(summary["errors"])) == (2, 1)

    def test_reports_the_failed_flush_as_a_partial_scan(
        self, tmp_path: Path, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        for name, marker in (("a.gcode", "pa"), ("bad.gcode", "pb")):
            drop_gcode(nas, name, marker=marker)
        library = build_external_library(db_session, nas, name="nas")
        self._failing_flush(monkeypatch)

        external_library.scan_library(library.id)

        db_session.refresh(library)
        assert library.last_scan_status == ExternalLibraryScanStatus.PARTIAL

    def test_discards_what_the_failed_file_wrote(
        self, tmp_path: Path, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        drop_gcode(nas, "bad.gcode", marker="kb")
        library = build_external_library(db_session, nas, name="nas")
        self._failing_flush(monkeypatch)

        external_library.scan_library(library.id)

        db_session.refresh(library)
        assert library.name == "nas"


class TestLongSlicerHeaders:
    """Slicer facts are copied from free-form comments of any length.

    A sixteen-slot filament list or a nightly build string overflowed the old
    VARCHAR(32..128) columns, so the metadata derivative failed on PostgreSQL.
    """

    HEADER = (
        "; generated by OrcaSlicer 2.3.0-dev+nightly.20261201 (community build for "
        "Bambu Lab printers with custom profiles)\n"
        f"; printer_model = {'Voron 2.4 350mm Stealthburner Clockwork2 ' * 5}\n"
        f"; filament_type = {';'.join(['PLA-CF'] * 16)}\n"
        f"; filament_vendor = {'Polymaker Professional Engineering Filaments ' * 4}\n"
        "G1 X0 Y0\n"
    )

    def test_keeps_every_long_slicer_fact_whole(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        nas.mkdir()
        (nas / "voron.gcode").write_text(self.HEADER)
        library = build_external_library(db_session, nas, name="nas")

        external_library.scan_library(library.id)
        (artifact,) = external_files(db_session)
        producers.derive_gcode(artifact.id)

        db_session.expire_all()
        metadata = db_session.exec(select(Metadata)).one()
        # Each value is longer than the column that used to hold it.
        assert (
            len(metadata.slicer_version or "") > 32,
            metadata.printer_model
            == ("Voron 2.4 350mm Stealthburner Clockwork2 " * 5).strip(),
            len(metadata.material_brand or "") > 128,
        ) == (True, True, True)


class TestFolderResolution:
    """A folder of thousands of files is resolved once per scan, not per file.

    Resolving a mirrored folder reads one row per level. Done for every file,
    a six-level tree of 16,000 files cost about 100,000 reads; remembering the
    folder leaves one primary-key read per file, which also notices a
    Collection trashed while the scan runs.
    """

    @staticmethod
    def _collection_reads(tmp_path: Path, db_session: Session, files: int) -> int:
        from tests._statements import StatementLog

        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        leaf = nas.joinpath("Pack", "Release", "Miniature", "Supported")
        for index in range(files):
            drop_gcode(leaf, f"part-{index}.gcode", marker=f"r{files}-{index}")
        library = build_external_library(
            db_session,
            nas,
            name="nas",
            collection_mode=ExternalLibraryCollectionMode.MIRROR,
        )
        with StatementLog().recording() as log:
            external_library.scan_library(library.id)
        return sum(
            1
            for statement in log.statements
            if statement.sql.lstrip().startswith("SELECT")
            and "FROM collections" in statement.sql
        )

    def test_reads_one_collection_row_per_further_file(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        few = self._collection_reads(tmp_path / "few", db_session, 2)
        many = self._collection_reads(tmp_path / "many", db_session, 6)

        assert many - few == 4

    @staticmethod
    def _largest_session(
        tmp_path: Path,
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
        folders: int,
    ) -> int:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        for index in range(folders):
            drop_gcode(
                nas / f"Folder {index}", "part.gcode", marker=f"s{folders}-{index}"
            )
        library = build_external_library(
            db_session,
            nas,
            name="nas",
            collection_mode=ExternalLibraryCollectionMode.MIRROR,
        )
        real_index = external_library._index_external_file
        sizes: list[int] = []

        def index(session, library, source_path, size, mtime, **options):  # type: ignore[no-untyped-def]
            real_index(session, library, source_path, size, mtime, **options)
            sizes.append(len(session.identity_map))

        monkeypatch.setattr(external_library, "_index_external_file", index)
        external_library.scan_library(library.id)
        return max(sizes)

    def test_keeps_no_folder_row_in_the_scan_session(
        self, tmp_path: Path, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Every commit expires every row the session holds, so rows kept for
        # each folder made a 16,000-file scan slower than no cache at all.
        few = self._largest_session(tmp_path / "few", db_session, monkeypatch, 3)
        many = self._largest_session(tmp_path / "many", db_session, monkeypatch, 15)

        assert many == few

    def test_revives_a_folder_trashed_while_the_scan_runs(
        self, tmp_path: Path, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.core.time import utcnow

        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        drop_gcode(nas / "Pack", "a.gcode", marker="ta")
        drop_gcode(nas / "Pack", "b.gcode", marker="tb")
        library = build_external_library(
            db_session,
            nas,
            name="nas",
            collection_mode=ExternalLibraryCollectionMode.MIRROR,
        )
        real_index = external_library._index_external_file
        indexed: list[str] = []

        def index(session, library, source_path, size, mtime, **options):  # type: ignore[no-untyped-def]
            real_index(session, library, source_path, size, mtime, **options)
            if not indexed:
                # Someone trashes the folder after its first file indexed.
                folder = session.exec(select(Collection)).one()
                folder.deleted_at = utcnow()
                session.add(folder)
                session.commit()
            indexed.append(source_path.name)

        monkeypatch.setattr(external_library, "_index_external_file", index)

        external_library.scan_library(library.id)

        db_session.expire_all()
        assert db_session.exec(select(Collection)).one().deleted_at is None


class TestIndexedRow:
    """A newly indexed NAS file is written whole in one commit."""

    def test_records_the_path_relative_to_the_library_root(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        drop_gcode(nas / "Pack" / "Hero", "body.gcode", marker="ir")
        library = build_external_library(db_session, nas, name="nas")

        external_library.scan_library(library.id)

        (row,) = external_files(db_session)
        assert row.source_key == "Pack/Hero/body.gcode"

    def test_records_when_the_bytes_were_read(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(db_session)
        nas = tmp_path / "nas"
        drop_gcode(nas, "body.gcode", marker="iv")
        library = build_external_library(db_session, nas, name="nas")

        external_library.scan_library(library.id)

        (row,) = external_files(db_session)
        assert row.source_verified_at is not None
