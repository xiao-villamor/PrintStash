"""A source that lists archives shows each archive file in its folder (#635).

A scan of a source whose ``archive_mode`` is ``list`` mirrors every archive
file it sees (ZIP, 7z, RAR, tar, by name) into the catalog, in the collection
its folder files Models into, and drops the row once a completed scan no
longer sees it. The archive is never opened, copied or changed, and a source
that does not list archives (the default) lists none. A scan that stops
before it can judge absence changes no archive rows.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    Collection,
    ExternalLibraryArchiveMode,
    ExternalLibraryCollectionMode,
    LibrarySourceKind,
    SourceArchive,
)
from app.modules.sources import external_library
from app.modules.sources.external_library import remote_scan
from app.modules.sources.library_source import SourceEntry, SourcePage
from tests._env import use_local_storage
from tests.integration.modules.sources.external_library._helpers import (
    drop_gcode,
    enable_feature,
    make_read_only,
    make_writable,
    tree_snapshot,
)

LIST = ExternalLibraryArchiveMode.LIST


@pytest.fixture
def nas(tmp_path: Path, db_session: Session) -> Iterator[Path]:
    use_local_storage(tmp_path)
    enable_feature(db_session)
    root = tmp_path / "nas"
    root.mkdir()
    yield root
    make_writable(root)


def _drop(folder: Path, name: str, data: bytes = b"archive bytes") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    target.write_bytes(data)
    return target


def _listed(session: Session) -> dict[str, str | None]:
    """Each listed archive's source key and its collection's path (a slug), by key.

    Ordered explicitly: an unordered read follows the query plan, which the
    shared test database's statistics can change between runs.
    """
    session.expire_all()
    rows = session.exec(
        select(SourceArchive.source_key, Collection.path)
        .join(Collection, isouter=True)
        .order_by(col(SourceArchive.source_key))
    ).all()
    return dict(rows)


class TestMountedListing:
    def test_lists_archives_in_the_folders_that_hold_them(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        drop_gcode(nas, "Model-1.gcode", marker="model-1")
        _drop(nas, "archive.7z")
        drop_gcode(nas / "SubFolder", "Sub-model-1.gcode", marker="sub-1")
        _drop(nas / "SubFolder", "Sub-archive.zip")
        library = make_external_library(nas, archive_mode=LIST)

        external_library.scan_library(library.id)

        assert _listed(db_session) == {
            "archive.7z": None,
            "SubFolder/Sub-archive.zip": "subfolder",
        }

    @pytest.mark.parametrize(
        "name",
        [
            "a.zip",
            "a.7z",
            "a.rar",
            "a.tar",
            "a.tar.gz",
            "a.tgz",
            "a.tar.bz2",
            "a.tar.xz",
            "A.ZIP",
        ],
    )
    def test_lists_every_archive_format(
        self, nas: Path, db_session: Session, make_external_library, name: str
    ) -> None:
        _drop(nas, name)
        library = make_external_library(nas, archive_mode=LIST)

        external_library.scan_library(library.id)

        assert list(_listed(db_session)) == [name]

    @pytest.mark.parametrize("name", ["notes.gz", "readme.txt", "photo.jpg"])
    def test_leaves_other_files_unlisted(
        self, nas: Path, db_session: Session, make_external_library, name: str
    ) -> None:
        _drop(nas, name)
        library = make_external_library(nas, archive_mode=LIST)

        external_library.scan_library(library.id)

        assert _listed(db_session) == {}

    def test_lists_nothing_for_a_source_that_ignores_archives(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        _drop(nas, "archive.zip")
        library = make_external_library(nas)

        external_library.scan_library(library.id)

        assert _listed(db_session) == {}

    def test_creates_the_collection_of_a_folder_holding_only_archives(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        _drop(nas / "kits" / "2024", "kit.rar")
        library = make_external_library(nas, archive_mode=LIST)

        external_library.scan_library(library.id)

        assert _listed(db_session) == {"kits/2024/kit.rar": "kits/2024"}

    def test_files_archives_under_a_single_target_collection(
        self, nas: Path, db_session: Session, make_external_library, make_collection
    ) -> None:
        target = make_collection("Imported")
        _drop(nas / "deep", "kit.zip")
        library = make_external_library(
            nas,
            archive_mode=LIST,
            collection_mode=ExternalLibraryCollectionMode.SINGLE,
            target_collection_id=target.id,
        )

        external_library.scan_library(library.id)

        assert _listed(db_session) == {"deep/kit.zip": "imported"}

    def test_records_what_the_archive_looked_like_when_scanned(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        archive = _drop(nas, "kit.zip", b"x" * 321)
        os.utime(archive, (1_700_000_000, 1_700_000_000))
        library = make_external_library(nas, archive_mode=LIST)

        external_library.scan_library(library.id)

        row = db_session.exec(select(SourceArchive)).one()
        assert (row.size_bytes, row.source_mtime) == (321, 1_700_000_000)

    def test_reports_how_many_archives_it_listed(
        self, nas: Path, make_external_library
    ) -> None:
        _drop(nas, "a.zip")
        _drop(nas / "b", "b.7z")
        library = make_external_library(nas, archive_mode=LIST)

        summary = external_library.scan_library(library.id)

        assert summary["archives"] == 2

    def test_never_lists_a_symlinked_archive(
        self, nas: Path, tmp_path: Path, db_session: Session, make_external_library
    ) -> None:
        outside = _drop(tmp_path / "elsewhere", "secret.zip")
        (nas / "link.zip").symlink_to(outside)
        library = make_external_library(nas, archive_mode=LIST)

        external_library.scan_library(library.id)

        assert _listed(db_session) == {}

    def test_leaves_a_read_only_root_untouched(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        _drop(nas / "kits", "kit.zip")
        make_read_only(nas)
        before = tree_snapshot(nas)
        library = make_external_library(nas, archive_mode=LIST)

        external_library.scan_library(library.id)

        assert list(_listed(db_session)) == ["kits/kit.zip"]
        assert tree_snapshot(nas) == before


class TestMountedReconciliation:
    def test_refreshes_an_archive_that_changed_size(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        archive = _drop(nas, "kit.zip", b"small")
        library = make_external_library(nas, archive_mode=LIST)
        external_library.scan_library(library.id)
        archive.write_bytes(b"a much larger archive")

        external_library.scan_library(library.id)

        db_session.expire_all()
        row = db_session.exec(select(SourceArchive)).one()
        assert row.size_bytes == len(b"a much larger archive")

    def test_drops_an_archive_removed_from_the_source(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        drop_gcode(nas, "keep.gcode", marker="keep")
        kept = _drop(nas, "kept.zip")
        gone = _drop(nas, "gone.zip")
        library = make_external_library(nas, archive_mode=LIST)
        external_library.scan_library(library.id)
        gone.unlink()

        external_library.scan_library(library.id)

        assert list(_listed(db_session)) == [kept.name]

    def test_follows_an_archive_into_another_folder(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        archive = _drop(nas / "old", "kit.zip")
        library = make_external_library(nas, archive_mode=LIST)
        external_library.scan_library(library.id)
        (nas / "new").mkdir()
        archive.rename(nas / "new" / "kit.zip")

        external_library.scan_library(library.id)

        assert _listed(db_session) == {"new/kit.zip": "new"}

    def test_an_unchanged_archive_revives_its_trashed_folder(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        _drop(nas / "Kit", "kit.zip")
        library = make_external_library(nas, archive_mode=LIST)
        external_library.scan_library(library.id)
        folder = db_session.exec(select(Collection)).one()
        folder.deleted_at = utcnow()
        db_session.add(folder)
        db_session.commit()

        external_library.scan_library(library.id)

        db_session.refresh(folder)
        assert folder.deleted_at is None

    @pytest.mark.parametrize(
        "mode",
        [ExternalLibraryCollectionMode.MIRROR, ExternalLibraryCollectionMode.SINGLE],
        ids=["mirrored", "single-target"],
    )
    def test_an_unchanged_archive_returns_to_the_collection_of_its_folder(
        self,
        nas: Path,
        db_session: Session,
        make_external_library,
        make_collection,
        mode: ExternalLibraryCollectionMode,
    ) -> None:
        _drop(nas / "Kit", "kit.zip")
        library = make_external_library(
            nas,
            archive_mode=LIST,
            collection_mode=mode,
            target_collection_id=make_collection(name="Target").id,
        )
        external_library.scan_library(library.id)
        row = db_session.exec(select(SourceArchive)).one()
        home = row.collection_id
        row.collection_id = make_collection(name="Elsewhere").id
        db_session.add(row)
        db_session.commit()

        external_library.scan_library(library.id)

        db_session.refresh(row)
        assert row.collection_id == home

    def test_drops_every_archive_once_the_source_ignores_them(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        _drop(nas, "kit.zip")
        library = make_external_library(nas, archive_mode=LIST)
        external_library.scan_library(library.id)
        library.archive_mode = ExternalLibraryArchiveMode.IGNORE
        db_session.add(library)
        db_session.commit()

        external_library.scan_library(library.id)

        assert _listed(db_session) == {}

    def test_folder_scan_keeps_archives_outside_its_folder(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        _drop(nas / "a", "a.zip")
        b = _drop(nas / "b", "b.zip")
        library = make_external_library(nas, archive_mode=LIST)
        external_library.scan_library(library.id)
        b.unlink()

        external_library.scan_library(library.id, relative_path="a")

        assert list(_listed(db_session)) == ["a/a.zip", "b/b.zip"]

    def test_folder_scan_drops_an_archive_gone_from_its_folder(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        drop_gcode(nas / "a", "keep.gcode", marker="folder-keep")
        a = _drop(nas / "a", "a.zip")
        _drop(nas / "b", "b.zip")
        library = make_external_library(nas, archive_mode=LIST)
        external_library.scan_library(library.id)
        a.unlink()

        external_library.scan_library(library.id, relative_path="a")

        assert list(_listed(db_session)) == ["b/b.zip"]

    def test_blocked_scan_keeps_every_archive(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        model = drop_gcode(nas, "only.gcode", marker="only")
        archive = _drop(nas, "kit.zip")
        library = make_external_library(nas, archive_mode=LIST)
        external_library.scan_library(library.id)
        model.unlink()
        archive.unlink()

        summary = external_library.scan_library(library.id)

        assert summary["error"] == "mass_removal_blocked"
        assert list(_listed(db_session)) == ["kit.zip"]

    def test_removing_the_source_drops_its_archives(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        _drop(nas, "kit.zip")
        library = make_external_library(nas, archive_mode=LIST)
        external_library.scan_library(library.id)

        db_session.delete(library)
        db_session.commit()

        assert _listed(db_session) == {}


class _Source:
    """A remote listing served one page at a time; archives are never read."""

    def __init__(self, *pages: SourcePage) -> None:
        self.pages = list(pages)

    def list_page(self, _prefix: str, *, cursor: str | None, limit: int) -> SourcePage:
        return self.pages.pop(0)

    @contextmanager
    def materialize(self, key: str, *, expected=None):
        raise AssertionError(f"a scan read {key}")
        yield


def _page(*entries: SourceEntry, complete: bool = True) -> SourcePage:
    return SourcePage(
        entries=entries,
        next_cursor=None if complete else "next",
        complete=complete,
        metadata_ops=1,
    )


def _entry(key: str, size: int = 10) -> SourceEntry:
    return SourceEntry(
        key, size, datetime(2026, 1, 1, tzinfo=timezone.utc), etag=f"etag-{key}"
    )


@pytest.fixture
def remote(db_session: Session, make_external_library, monkeypatch):
    enable_feature(db_session)
    library = make_external_library(
        "",
        source_kind=LibrarySourceKind.S3,
        source_prefix="models",
        archive_mode=LIST,
        root_identity=None,
    )

    def serve(*pages: SourcePage) -> None:
        source = _Source(*pages)
        monkeypatch.setattr(remote_scan, "source_for_library", lambda _library: source)

    return library, serve


class TestRemoteListing:
    def test_lists_archives_in_their_folders_without_reading_them(
        self, db_session: Session, remote
    ) -> None:
        library, serve = remote
        serve(_page(_entry("models/kit.zip"), _entry("models/parts/arm.7z")))

        external_library.scan_remote_library(library.id)

        assert _listed(db_session) == {
            "models/kit.zip": None,
            "models/parts/arm.7z": "parts",
        }

    def test_drops_an_archive_a_completed_epoch_did_not_see(
        self, db_session: Session, remote
    ) -> None:
        library, serve = remote
        serve(_page(_entry("models/kept.zip"), _entry("models/gone.zip")))
        external_library.scan_remote_library(library.id)
        serve(_page(_entry("models/kept.zip")))

        external_library.scan_remote_library(library.id)

        assert list(_listed(db_session)) == ["models/kept.zip"]

    def test_keeps_archives_until_the_epoch_completes(
        self, db_session: Session, remote
    ) -> None:
        library, serve = remote
        serve(_page(_entry("models/a.zip"), _entry("models/b.zip")))
        external_library.scan_remote_library(library.id)
        serve(_page(_entry("models/a.zip"), complete=False))

        external_library.scan_remote_library(library.id)

        assert list(_listed(db_session)) == ["models/a.zip", "models/b.zip"]

    def test_keeps_an_archive_seen_on_an_earlier_page_of_the_epoch(
        self, db_session: Session, remote
    ) -> None:
        library, serve = remote
        serve(
            _page(_entry("models/a.zip"), complete=False),
            _page(_entry("models/b.zip")),
        )

        external_library.scan_remote_library(library.id)
        external_library.scan_remote_library(library.id)

        assert list(_listed(db_session)) == ["models/a.zip", "models/b.zip"]

    def test_lists_nothing_for_a_remote_source_that_ignores_archives(
        self, db_session: Session, remote
    ) -> None:
        library, serve = remote
        library.archive_mode = ExternalLibraryArchiveMode.IGNORE
        db_session.add(library)
        db_session.commit()
        serve(_page(_entry("models/kit.zip")))

        external_library.scan_remote_library(library.id)

        assert _listed(db_session) == {}
