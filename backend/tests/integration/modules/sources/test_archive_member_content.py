"""A model indexed inside a source's archive is read from that archive (#696).

Its bytes are extracted on demand, only along its own chain of archives, into
a temporary file the caller owns, verified against the indexed size and hash.
Nothing is kept: no extracted copy is written into the source or the vault. An
archive that changed or vanished since the scan refuses the read instead of
serving other bytes. A new file or revision for such a model goes to the vault.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlmodel import Session, select

from app.db.models import ExternalLibraryArchiveMode, File, LibrarySourceKind
from app.db.scopes import live
from app.modules.ingestion.ingestion import (
    ExternalWriteback,
    VaultDestination,
    add_gcode_revision_to_model,
    resolve_write_target,
)
from app.modules.library import design_versions
from app.modules.sources import archive_member_content, external_library
from app.modules.sources.external_library import remote_scan
from app.modules.sources.library_source import (
    LibrarySourceError,
    SourceContent,
    SourceEntry,
    SourcePage,
)
from app.modules.storage import artifact_content
from tests._env import use_local_storage
from tests.factories.content import rar_bytes, seven_zip_bytes, zip_bytes
from tests.integration.modules.sources.external_library._helpers import (
    CUBE_STL,
    drop_gcode,
    enable_feature,
    gcode_bytes,
    make_read_only,
    make_writable,
    stage,
    tree_snapshot,
)

INDEX = ExternalLibraryArchiveMode.INDEX
DEEP = CUBE_STL.replace(b"solid cube", b"solid deep", 1)
TOP = CUBE_STL.replace(b"solid cube", b"solid top", 1)


@pytest.fixture
def nas(tmp_path: Path, db_session: Session) -> Iterator[Path]:
    use_local_storage(tmp_path)
    enable_feature(db_session)
    root = tmp_path / "nas"
    root.mkdir()
    yield root
    make_writable(root)


@pytest.fixture
def scratch(tmp_path: Path) -> Path:
    directory = tmp_path / "reads"
    directory.mkdir()
    return directory


def _kit() -> bytes:
    """zip → rar → 7z, with a model at the top and one at the bottom."""
    bottom = seven_zip_bytes({"deep.stl": DEEP})
    middle = rar_bytes({"v2/inner.7z": bottom})
    return zip_bytes({"top.stl": TOP, "parts/arm.rar": middle}, compress=False)


def _row(session: Session, key: str) -> File:
    session.expire_all()
    row = session.exec(select(File).where(File.source_key == key, live(File))).one()
    return row


def _scanned(nas: Path, make_external_library, **overrides):
    (nas / "kit.zip").write_bytes(_kit())
    library = make_external_library(nas, archive_mode=INDEX, **overrides)
    external_library.scan_library(library.id)
    return library


class TestReading:
    @pytest.mark.parametrize(
        ("key", "payload"),
        [
            ("kit.zip/top.stl", TOP),
            ("kit.zip/parts/arm.rar/v2/inner.7z/deep.stl", DEEP),
        ],
        ids=["top-layer", "third-layer"],
    )
    def test_streams_the_model_bytes_from_inside_the_archive(
        self, nas: Path, db_session: Session, make_external_library, key, payload
    ) -> None:
        _scanned(nas, make_external_library)

        streamed = b"".join(artifact_content.resolve(_row(db_session, key)).stream())

        assert streamed == payload

    def test_the_extracted_copy_is_temporary(
        self, nas: Path, db_session: Session, make_external_library, scratch: Path
    ) -> None:
        _scanned(nas, make_external_library)
        row = _row(db_session, "kit.zip/parts/arm.rar/v2/inner.7z/deep.stl")

        with artifact_content.resolve(row).materialize(directory=scratch) as path:
            assert path.read_bytes() == DEEP
            assert path.parent == scratch

        assert list(scratch.iterdir()) == []

    def test_reading_leaves_a_read_only_share_byte_for_byte_unchanged(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        _scanned(nas, make_external_library)
        before = tree_snapshot(nas)
        make_read_only(nas)
        row = _row(db_session, "kit.zip/parts/arm.rar/v2/inner.7z/deep.stl")

        streamed = b"".join(artifact_content.resolve(row).stream())

        make_writable(nas)
        assert streamed == DEEP
        assert tree_snapshot(nas) == before

    def test_a_changed_archive_refuses_the_read(
        self, nas: Path, db_session: Session, make_external_library, scratch: Path
    ) -> None:
        _scanned(nas, make_external_library)
        archive = nas / "kit.zip"
        stat = archive.stat()
        archive.write_bytes(zip_bytes({"top.stl": DEEP, "parts/arm.rar": b"x"}))
        os.utime(archive, (stat.st_atime + 10, stat.st_mtime + 10))
        row = _row(db_session, "kit.zip/top.stl")

        with pytest.raises(artifact_content.ArtifactContentChangedError):
            with artifact_content.resolve(row).materialize(directory=scratch):
                pass

        assert list(scratch.iterdir()) == []

    def test_a_member_whose_bytes_changed_in_place_is_refused(
        self, nas: Path, db_session: Session, make_external_library, scratch: Path
    ) -> None:
        _scanned(nas, make_external_library)
        archive = nas / "kit.zip"
        stat = archive.stat()
        original = archive.read_bytes()
        forged = original.replace(b"solid top", b"solid toq")
        assert forged != original and len(forged) == len(original)
        archive.write_bytes(forged)
        os.utime(archive, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        row = _row(db_session, "kit.zip/top.stl")

        with pytest.raises(artifact_content.ArtifactContentChangedError):
            with artifact_content.resolve(row).materialize(directory=scratch):
                pass

        assert list(scratch.iterdir()) == []

    def test_a_deleted_archive_reports_missing_content(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        _scanned(nas, make_external_library)
        row = _row(db_session, "kit.zip/top.stl")
        (nas / "kit.zip").unlink()

        with pytest.raises(artifact_content.ArtifactContentMissingError):
            b"".join(artifact_content.resolve(row).stream())

    def test_an_archive_replaced_by_a_link_is_never_followed(
        self, nas: Path, tmp_path: Path, db_session: Session, make_external_library
    ) -> None:
        _scanned(nas, make_external_library)
        row = _row(db_session, "kit.zip/top.stl")
        outside = tmp_path / "outside.zip"
        (nas / "kit.zip").rename(outside)
        (nas / "kit.zip").symlink_to(outside)

        with pytest.raises(artifact_content.ArtifactContentMissingError):
            b"".join(artifact_content.resolve(row).stream())


class _Bucket:
    """One remote archive; ``changed`` swaps its bytes after the scan."""

    def __init__(self, scratch: Path, data: bytes) -> None:
        self.scratch = scratch
        self.data: bytes | None = data

    def entry(self) -> SourceEntry:
        assert self.data is not None
        return SourceEntry(
            "models/kit.zip",
            len(self.data),
            datetime(2026, 1, 1, tzinfo=timezone.utc),
            etag=hashlib.md5(self.data).hexdigest(),
        )

    def list_page(self, _prefix: str, *, cursor: str | None, limit: int) -> SourcePage:
        return SourcePage(
            entries=(self.entry(),), next_cursor=None, complete=True, metadata_ops=1
        )

    @contextmanager
    def materialize(self, key: str, *, expected=None, directory=None):
        if self.data is None:
            raise LibrarySourceError("library_source_missing")
        actual = self.entry()
        if expected is not None and expected.etag not in (None, actual.etag):
            raise LibrarySourceError("library_source_changed")
        path = Path(directory or self.scratch) / "object.zip"
        path.write_bytes(self.data)
        try:
            yield SourceContent(path, actual)
        finally:
            path.unlink(missing_ok=True)


class TestRemoteReading:
    @pytest.fixture
    def bucket(
        self, tmp_path: Path, db_session: Session, make_external_library, monkeypatch
    ):
        use_local_storage(tmp_path)
        enable_feature(db_session)
        objects = tmp_path / "objects"
        objects.mkdir()
        source = _Bucket(objects, _kit())
        monkeypatch.setattr(remote_scan, "source_for_library", lambda _l: source)
        monkeypatch.setattr(
            archive_member_content,
            "source_for_library",
            lambda _l, **_kwargs: source,
        )
        library = make_external_library(
            "",
            source_kind=LibrarySourceKind.S3,
            source_prefix="models",
            archive_mode=INDEX,
            root_identity=None,
        )
        external_library.scan_remote_library(library.id)
        return source

    def test_streams_a_model_from_inside_a_remote_archive(
        self, db_session: Session, bucket, scratch: Path
    ) -> None:
        row = _row(db_session, "models/kit.zip/parts/arm.rar/v2/inner.7z/deep.stl")

        with artifact_content.resolve(row).materialize(directory=scratch) as path:
            assert path.read_bytes() == DEEP

        assert list(scratch.iterdir()) == []

    def test_a_changed_remote_archive_refuses_the_read(
        self, db_session: Session, bucket, scratch: Path
    ) -> None:
        row = _row(db_session, "models/kit.zip/top.stl")
        bucket.data = zip_bytes({"top.stl": DEEP})

        with pytest.raises(artifact_content.ArtifactContentChangedError):
            with artifact_content.resolve(row).materialize(directory=scratch):
                pass

    def test_a_deleted_remote_archive_reports_missing_content(
        self, db_session: Session, bucket
    ) -> None:
        row = _row(db_session, "models/kit.zip/top.stl")
        bucket.data = None

        with pytest.raises(artifact_content.ArtifactContentMissingError):
            b"".join(artifact_content.resolve(row).stream())


class TestResolveWriteTarget:
    def test_new_files_for_an_archived_model_go_to_the_vault(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        library = _scanned(nas, make_external_library, writeback_enabled=True)
        row = _row(db_session, "kit.zip/top.stl")
        model = row.model
        assert model is not None

        target = resolve_write_target(
            db_session,
            model=model,
            original_filename="top.gcode",
            collection=None,
            target_library_id=library.id,
        )

        assert target == VaultDestination()

    def test_revision_preserves_the_indexed_archive(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        library = _scanned(nas, make_external_library, writeback_enabled=True)
        archived = _row(db_session, "kit.zip/top.stl")
        assert archived.model is not None
        before = tree_snapshot(nas)

        revision = add_gcode_revision_to_model(
            session=db_session,
            model=archived.model,
            staged_path=stage("top.gcode", gcode_bytes("revision")),
            original_filename="top.gcode",
            revision_label=None,
            revision_status=None,
            revision_notes=None,
            is_recommended=False,
            design=design_versions.revision_target(db_session, archived.model.id, None),
        )

        assert not revision.is_external
        assert revision.external_library_id is None
        assert Path(revision.path).read_bytes() == gcode_bytes("revision")
        assert tree_snapshot(nas) == before
        indexed = _row(db_session, "kit.zip/top.stl")
        assert indexed.model_id == revision.model_id
        assert indexed.external_library_id == library.id
        assert b"".join(artifact_content.resolve(indexed).stream()) == TOP

    def test_a_model_with_a_plain_linked_file_still_writes_back(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        drop_gcode(nas, "plain.gcode", marker="writes-back")
        library = _scanned(nas, make_external_library, writeback_enabled=True)
        model = _row(db_session, "plain.gcode").model
        assert model is not None

        target = resolve_write_target(
            db_session,
            model=model,
            original_filename="plain-2.gcode",
            collection=None,
            target_library_id=library.id,
        )

        assert target == ExternalWriteback(str(nas / "plain-2.gcode"), library.id)
