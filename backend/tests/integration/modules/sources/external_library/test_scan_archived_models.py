"""A source that indexes archives indexes the models inside them where they lie (#696).

A scan of a source whose ``archive_mode`` is ``index`` reads each archive it
holds, and the archives inside those up to the layer limit, and indexes every
model file inside as a linked Artifact named with each archive as a folder.
Nothing is extracted into the source, and an archive is read again only when
its size or mtime changed. A part that cannot be read is skipped with its
reason while the rest is indexed; an archive the limits refuse loses its
models like a deleted file; a vanished archive is one absence, however many
models it held; a moved archive keeps its Artifacts.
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

from app.core.config import _overlay
from app.db.models import (
    ArchiveIndexSkip,
    ArchiveMember,
    Collection,
    ExternalLibraryArchiveMode,
    ExternalLibraryCollectionMode,
    ExternalLibraryTombstone,
    File,
    LibrarySourceKind,
    Model,
    SourceArchive,
)
from app.db.scopes import live
from app.modules.sources import archived_models, external_library
from app.modules.sources.external_library import remote_scan, remote_slice
from app.modules.sources.library_source import (
    LibrarySourceError,
    SourceContent,
    SourceEntry,
    SourcePage,
)
from tests._env import use_local_storage
from tests.factories.content import (
    encrypted_zip_bytes,
    rar_bytes,
    seven_zip_bytes,
    tar_bytes,
    zip_bytes,
)
from tests.integration.modules.sources.external_library._helpers import (
    CUBE_STL,
    drop_gcode,
    enable_feature,
    make_read_only,
    make_writable,
    tree_snapshot,
)

INDEX = ExternalLibraryArchiveMode.INDEX


@pytest.fixture
def nas(tmp_path: Path, db_session: Session) -> Iterator[Path]:
    use_local_storage(tmp_path)
    enable_feature(db_session)
    root = tmp_path / "nas"
    root.mkdir()
    yield root
    make_writable(root)


def stl(marker: str) -> bytes:
    """A valid STL whose bytes (and so whose Model) are this marker's own."""
    return CUBE_STL.replace(b"solid cube", f"solid {marker}".encode(), 1)


def _drop(folder: Path, name: str, data: bytes) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    target.write_bytes(data)
    return target


def _indexed(session: Session) -> dict[str, File]:
    """Live linked files by source key."""
    session.expire_all()
    rows = session.exec(
        select(File).where(File.is_external == True, live(File))  # noqa: E712
    ).all()
    return {row.source_key or row.path: row for row in rows}


def _collection_path(session: Session, row: File) -> str | None:
    model = session.get(Model, row.model_id)
    assert model is not None
    if model.collection_id is None:
        return None
    collection = session.get(Collection, model.collection_id)
    assert collection is not None
    return collection.path


def _skips(session: Session) -> set[tuple[str, str | None, str]]:
    session.expire_all()
    return {
        (key, path, reason.value)
        for key, path, reason in session.exec(
            select(
                SourceArchive.source_key, ArchiveIndexSkip.path, ArchiveIndexSkip.reason
            ).join(SourceArchive)
        ).all()
    }


def _bump(path: Path, data: bytes) -> None:
    """Rewrite *path* with a later mtime, as an edit on the share would."""
    stat = path.stat()
    path.write_bytes(data)
    os.utime(path, (stat.st_atime + 10, stat.st_mtime + 10))


class TestFormats:
    @pytest.mark.parametrize(
        ("name", "build"),
        [
            ("kit.zip", zip_bytes),
            ("kit.7z", seven_zip_bytes),
            ("kit.rar", rar_bytes),
            ("kit.tar.gz", tar_bytes),
            ("kit.tar", lambda entries: tar_bytes(entries, compression="")),
        ],
        ids=["zip", "7z", "rar", "tar.gz", "tar"],
    )
    def test_indexes_the_models_inside_each_format(
        self, nas: Path, db_session: Session, make_external_library, name, build
    ) -> None:
        _drop(
            nas / "Kits", name, build({"parts/arm.stl": stl(name), "notes.txt": b"n"})
        )
        library = make_external_library(nas, archive_mode=INDEX)

        summary = external_library.scan_library(library.id)

        indexed = _indexed(db_session)
        assert list(indexed) == [f"Kits/{name}/parts/arm.stl"]
        assert summary["added"] == 1
        row = indexed[f"Kits/{name}/parts/arm.stl"]
        assert row.path == str(nas.resolve() / f"Kits/{name}/parts/arm.stl")
        assert _collection_path(db_session, row) is not None

    def test_the_archive_becomes_a_collection_like_a_folder(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        _drop(nas / "Kits", "Bundle.zip", zip_bytes({"Parts/Arm.stl": stl("arm")}))
        library = make_external_library(nas, archive_mode=INDEX)

        external_library.scan_library(library.id)

        row = _indexed(db_session)["Kits/Bundle.zip/Parts/Arm.stl"]
        model = db_session.get(Model, row.model_id)
        assert model is not None and model.name == "Arm"
        names: list[str] = []
        collection = db_session.get(Collection, model.collection_id)
        while collection is not None:
            names.append(collection.name)
            collection = (
                db_session.get(Collection, collection.parent_id)
                if collection.parent_id
                else None
            )
        assert names[::-1] == ["Kits", "Bundle.zip", "Parts"]

    def test_files_a_single_collection_source_in_its_target(
        self, nas: Path, db_session: Session, make_external_library, make_collection
    ) -> None:
        target = make_collection(name="Inbox")
        _drop(nas, "kit.zip", zip_bytes({"a/b.stl": stl("single")}))
        library = make_external_library(
            nas,
            archive_mode=INDEX,
            collection_mode=ExternalLibraryCollectionMode.SINGLE,
            target_collection_id=target.id,
        )

        external_library.scan_library(library.id)

        row = _indexed(db_session)["kit.zip/a/b.stl"]
        assert _collection_path(db_session, row) == target.path

    def test_indexes_plain_files_beside_archives(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        drop_gcode(nas, "plain.gcode", marker="plain")
        _drop(nas, "kit.zip", zip_bytes({"arm.stl": stl("beside")}))
        library = make_external_library(nas, archive_mode=INDEX)

        external_library.scan_library(library.id)

        assert set(_indexed(db_session)) == {"plain.gcode", "kit.zip/arm.stl"}

    def test_records_where_each_model_is_inside_its_archive(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        inner = rar_bytes({"v2/arm.stl": stl("deep")})
        _drop(nas, "kit.zip", zip_bytes({"parts/arm.rar": inner}))
        library = make_external_library(nas, archive_mode=INDEX)

        external_library.scan_library(library.id)

        row = _indexed(db_session)["kit.zip/parts/arm.rar/v2/arm.stl"]
        member = db_session.exec(
            select(ArchiveMember).where(ArchiveMember.file_id == row.id)
        ).one()
        assert member.archive_key == "kit.zip"
        assert member.chain == ["parts/arm.rar", "v2/arm.stl"]
        assert member.archive_size == (nas / "kit.zip").stat().st_size

    def test_lists_the_archive_for_download_too(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        _drop(nas, "kit.zip", zip_bytes({"arm.stl": stl("listed")}))
        library = make_external_library(nas, archive_mode=INDEX)

        summary = external_library.scan_library(library.id)

        assert summary["archives"] == 1
        assert db_session.exec(select(SourceArchive.source_key)).all() == ["kit.zip"]


class TestLayers:
    @staticmethod
    def _nest(marker: str) -> bytes:
        """zip (1) → rar (2) → 7z (3) → zip (4), a model at every layer."""
        layer4 = zip_bytes({"l4.stl": stl(f"{marker}-4")})
        layer3 = seven_zip_bytes({"l3.stl": stl(f"{marker}-3"), "deep.zip": layer4})
        layer2 = rar_bytes({"l2.stl": stl(f"{marker}-2"), "inner.7z": layer3})
        return zip_bytes({"l1.stl": stl(f"{marker}-1"), "parts/mid.rar": layer2})

    def test_opens_mixed_formats_down_to_the_layer_limit(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        _drop(nas, "kit.zip", self._nest("default"))
        library = make_external_library(nas, archive_mode=INDEX)

        summary = external_library.scan_library(library.id)

        assert set(_indexed(db_session)) == {
            "kit.zip/l1.stl",
            "kit.zip/parts/mid.rar/l2.stl",
            "kit.zip/parts/mid.rar/inner.7z/l3.stl",
        }
        assert _skips(db_session) == {
            ("kit.zip", "parts/mid.rar/inner.7z/deep.zip", "layer_limit")
        }
        assert summary["archive_skips"] == {"layer_limit": 1}
        assert summary["archive_skip_sample"] == [
            "kit.zip/parts/mid.rar/inner.7z/deep.zip: layer_limit"
        ]

    @pytest.mark.parametrize(
        ("layers", "deepest"),
        [(1, "l1"), (2, "l2"), (4, "l4")],
    )
    def test_follows_the_configured_layer_limit(
        self,
        nas: Path,
        db_session: Session,
        make_external_library,
        monkeypatch,
        layers: int,
        deepest: str,
    ) -> None:
        monkeypatch.setitem(_overlay, "max_archive_layers", layers)
        _drop(nas, "kit.zip", self._nest(f"limit-{layers}"))
        library = make_external_library(nas, archive_mode=INDEX)

        external_library.scan_library(library.id)

        names = sorted(key.rsplit("/", 1)[-1] for key in _indexed(db_session))
        assert names[-1] == f"{deepest}.stl"
        assert len(names) == layers
        if layers < 4:
            assert {reason for *_rest, reason in _skips(db_session)} == {"layer_limit"}
        else:
            assert _skips(db_session) == set()


class TestSkips:
    def test_an_encrypted_inner_archive_skips_only_itself(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        locked = seven_zip_bytes({"secret.stl": stl("secret")}, password="pw")
        _drop(
            nas,
            "kit.zip",
            zip_bytes({"locked.7z": locked, "open.stl": stl("open-sibling")}),
        )
        library = make_external_library(nas, archive_mode=INDEX)

        external_library.scan_library(library.id)

        assert set(_indexed(db_session)) == {"kit.zip/open.stl"}
        assert _skips(db_session) == {("kit.zip", "locked.7z", "encrypted")}

    def test_an_encrypted_entry_skips_only_itself(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        locked = encrypted_zip_bytes({"secret.stl": b"solid secret"})
        _drop(
            nas,
            "kit.zip",
            zip_bytes({"inner.zip": locked, "open.stl": stl("open-entry")}),
        )
        library = make_external_library(nas, archive_mode=INDEX)

        external_library.scan_library(library.id)

        assert set(_indexed(db_session)) == {"kit.zip/open.stl"}
        assert _skips(db_session) == {("kit.zip", "inner.zip/secret.stl", "encrypted")}

    @pytest.mark.parametrize(
        "damage",
        [
            lambda data: b"PK\x03\x04" + b"\x00" * 64,
            lambda data: data[: len(data) // 2],
        ],
        ids=["corrupt", "truncated"],
    )
    def test_a_damaged_archive_skips_only_itself(
        self, nas: Path, db_session: Session, make_external_library, damage
    ) -> None:
        _drop(nas, "bad.zip", damage(zip_bytes({"bad.stl": stl("bad")})))
        _drop(nas, "good.zip", zip_bytes({"good.stl": stl("good")}))
        library = make_external_library(nas, archive_mode=INDEX)

        summary = external_library.scan_library(library.id)

        assert set(_indexed(db_session)) == {"good.zip/good.stl"}
        assert _skips(db_session) == {("bad.zip", None, "corrupt")}
        assert summary["errors"] == []

    def test_a_damaged_inner_archive_skips_only_itself(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        _drop(
            nas,
            "kit.zip",
            zip_bytes({"broken.7z": b"7z\xbc\xaf\x27\x1c broken", "ok.stl": stl("ok")}),
        )
        library = make_external_library(nas, archive_mode=INDEX)

        external_library.scan_library(library.id)

        assert set(_indexed(db_session)) == {"kit.zip/ok.stl"}
        assert _skips(db_session) == {("kit.zip", "broken.7z", "corrupt")}

    def test_reports_an_archive_format_it_cannot_open(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        _drop(nas, "kit.zip", zip_bytes({"part.zst": b"z", "ok.stl": stl("zst")}))
        library = make_external_library(nas, archive_mode=INDEX)

        external_library.scan_library(library.id)

        assert set(_indexed(db_session)) == {"kit.zip/ok.stl"}
        assert _skips(db_session) == {("kit.zip", "part.zst", "unsupported_format")}

    def test_a_missing_rar_extractor_skips_only_the_rar(
        self, nas: Path, db_session: Session, make_external_library, monkeypatch
    ) -> None:
        import rarfile

        def unavailable(*_args, **_kwargs):
            raise rarfile.RarCannotExec("no unrar")

        monkeypatch.setattr(rarfile.RarFile, "infolist", unavailable)
        _drop(
            nas,
            "kit.zip",
            zip_bytes({"parts.rar": rar_bytes({"x.stl": b"x"}), "ok.stl": stl("rar")}),
        )
        library = make_external_library(nas, archive_mode=INDEX)

        external_library.scan_library(library.id)

        assert set(_indexed(db_session)) == {"kit.zip/ok.stl"}
        assert _skips(db_session) == {("kit.zip", "parts.rar", "format_unavailable")}

    @pytest.mark.parametrize(
        ("setting", "value", "reason"),
        [
            ("max_archive_entries", 2, "too_many_entries"),
            ("max_archive_uncompressed_mb", 1, "too_large"),
            ("max_archive_depth", 1, "path_too_deep"),
        ],
    )
    def test_a_limit_refuses_only_the_archive_over_it(
        self,
        nas: Path,
        db_session: Session,
        make_external_library,
        monkeypatch,
        setting: str,
        value: int,
        reason: str,
    ) -> None:
        monkeypatch.setitem(_overlay, setting, value)
        if setting == "max_archive_uncompressed_mb":
            monkeypatch.setitem(_overlay, "max_archive_entry_mb", 1)
        big = {
            "a/b/c.stl": stl("over") + b" " * (1024 * 1024),
            "x.stl": stl("over-2"),
            "y.stl": stl("over-3"),
        }
        _drop(nas, "over.zip", zip_bytes(big))
        _drop(nas, "fine.zip", zip_bytes({"fine.stl": stl(f"fine-{setting}")}))
        library = make_external_library(nas, archive_mode=INDEX)

        external_library.scan_library(library.id)

        assert set(_indexed(db_session)) == {"fine.zip/fine.stl"}
        assert _skips(db_session) == {("over.zip", None, reason)}

    def test_refuses_an_archive_over_the_compression_ratio(
        self, nas: Path, db_session: Session, make_external_library, monkeypatch
    ) -> None:
        monkeypatch.setitem(_overlay, "max_archive_compression_ratio", 10)
        _drop(nas, "bomb.zip", zip_bytes({"bomb.stl": b"\0" * (2 * 1024 * 1024)}))
        _drop(nas, "fine.zip", zip_bytes({"fine.stl": stl("ratio-fine")}))
        library = make_external_library(nas, archive_mode=INDEX)

        external_library.scan_library(library.id)

        assert set(_indexed(db_session)) == {"fine.zip/fine.stl"}
        assert _skips(db_session) == {("bomb.zip", None, "compression_ratio")}

    def test_never_follows_a_link_inside_an_archive(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        data = tar_bytes(
            {"real.stl": stl("tar-real")}, links={"link.stl": "/etc/passwd"}
        )
        _drop(nas, "kit.tar.gz", data)
        library = make_external_library(nas, archive_mode=INDEX)

        external_library.scan_library(library.id)

        assert set(_indexed(db_session)) == {"kit.tar.gz/real.stl"}

    def test_refuses_an_archive_with_an_unsafe_entry(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        _drop(nas, "evil.zip", zip_bytes({"../escape.stl": stl("evil")}))
        library = make_external_library(nas, archive_mode=INDEX)

        external_library.scan_library(library.id)

        assert _indexed(db_session) == {}
        assert _skips(db_session) == {("evil.zip", None, "unsafe_entry")}


class TestRescans:
    def test_an_unchanged_archive_is_not_read_again(
        self, nas: Path, db_session: Session, make_external_library, monkeypatch
    ) -> None:
        _drop(
            nas, "kit.zip", zip_bytes({"a.stl": stl("same-a"), "b.stl": stl("same-b")})
        )
        library = make_external_library(nas, archive_mode=INDEX)
        external_library.scan_library(library.id)
        before = {key: row.id for key, row in _indexed(db_session).items()}

        def unread(*_args, **_kwargs):
            raise AssertionError("an unchanged archive was read")

        monkeypatch.setattr(archived_models, "read_archive", unread)
        summary = external_library.scan_library(library.id)

        assert {key: row.id for key, row in _indexed(db_session).items()} == before
        assert summary["errors"] == []

    def test_a_changed_archive_reconciles_only_what_changed(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        archive = _drop(
            nas,
            "kit.zip",
            zip_bytes(
                {
                    "keep.stl": stl("keep"),
                    "edit.stl": stl("edit-1"),
                    "drop.stl": stl("drop"),
                }
            ),
        )
        library = make_external_library(nas, archive_mode=INDEX)
        external_library.scan_library(library.id)
        before = {
            key: (row.id, row.sha256) for key, row in _indexed(db_session).items()
        }
        _bump(
            archive,
            zip_bytes(
                {
                    "keep.stl": stl("keep"),
                    "edit.stl": stl("edit-2"),
                    "new.stl": stl("new"),
                }
            ),
        )

        summary = external_library.scan_library(library.id)

        after = _indexed(db_session)
        assert set(after) == {"kit.zip/keep.stl", "kit.zip/edit.stl", "kit.zip/new.stl"}
        assert after["kit.zip/keep.stl"].id == before["kit.zip/keep.stl"][0]
        assert after["kit.zip/edit.stl"].id == before["kit.zip/edit.stl"][0]
        assert after["kit.zip/edit.stl"].sha256 != before["kit.zip/edit.stl"][1]
        assert (summary["added"], summary["updated"], summary["removed"]) == (1, 1, 1)

    def test_a_deleted_archive_removes_its_models(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        drop_gcode(nas, "plain.gcode", marker="stays")
        archive = _drop(nas, "kit.zip", zip_bytes({"a.stl": stl("gone-a")}))
        library = make_external_library(nas, archive_mode=INDEX)
        external_library.scan_library(library.id)
        model_id = _indexed(db_session)["kit.zip/a.stl"].model_id
        archive.unlink()

        summary = external_library.scan_library(library.id)

        assert set(_indexed(db_session)) == {"plain.gcode"}
        assert summary["removed"] == 1
        model = db_session.get(Model, model_id)
        assert model is not None and model.deleted_at is not None

    def test_an_archive_that_became_encrypted_loses_its_models(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        archive = _drop(nas, "kit.7z", seven_zip_bytes({"a.stl": stl("open-then")}))
        drop_gcode(nas, "plain.gcode", marker="encrypted-later")
        library = make_external_library(nas, archive_mode=INDEX)
        external_library.scan_library(library.id)
        _bump(archive, seven_zip_bytes({"a.stl": stl("open-then")}, password="pw"))

        external_library.scan_library(library.id)

        assert set(_indexed(db_session)) == {"plain.gcode"}
        assert _skips(db_session) == {("kit.7z", None, "encrypted")}

    def test_an_archive_that_cannot_be_read_now_keeps_its_models(
        self, nas: Path, db_session: Session, make_external_library, monkeypatch
    ) -> None:
        archive = _drop(nas, "kit.zip", zip_bytes({"a.stl": stl("io")}))
        library = make_external_library(nas, archive_mode=INDEX)
        external_library.scan_library(library.id)
        _bump(archive, zip_bytes({"a.stl": stl("io"), "b.stl": stl("io-b")}))

        def unreadable(*_args, **_kwargs):
            raise OSError(5, "Input/output error")

        monkeypatch.setattr(archived_models, "read_archive", unreadable)
        summary = external_library.scan_library(library.id)

        assert set(_indexed(db_session)) == {"kit.zip/a.stl"}
        assert summary["errors"] and "kit.zip" in summary["errors"][0]

    def test_a_vanished_archive_is_one_absence_however_many_models_it_held(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        for index in range(6):
            drop_gcode(nas, f"plain-{index}.gcode", marker=f"plain-{index}")
        archive = _drop(
            nas,
            "kit.zip",
            zip_bytes({f"m{index}.stl": stl(f"many-{index}") for index in range(30)}),
        )
        library = make_external_library(nas, archive_mode=INDEX)
        external_library.scan_library(library.id)
        archive.unlink()

        summary = external_library.scan_library(library.id)

        assert summary["error"] is None
        assert summary["removed"] == 30
        assert len(_indexed(db_session)) == 6

    def test_vanished_archives_past_the_guard_wait_for_approval(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        drop_gcode(nas, "plain.gcode", marker="guard")
        archives = [
            _drop(nas, f"kit-{index}.zip", zip_bytes({"a.stl": stl(f"guard-{index}")}))
            for index in range(6)
        ]
        library = make_external_library(nas, archive_mode=INDEX)
        external_library.scan_library(library.id)
        for archive in archives:
            archive.unlink()

        summary = external_library.scan_library(library.id)

        assert summary["error"] == "mass_removal_blocked"
        assert summary["pending_removals"] == 6
        assert "kit-0.zip" in summary["missing_sample"]
        assert len(_indexed(db_session)) == 7

    def test_a_moved_archive_keeps_its_artifacts(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        archive = _drop(
            nas / "Old", "kit.zip", zip_bytes({"parts/a.stl": stl("moving")})
        )
        library = make_external_library(nas, archive_mode=INDEX)
        external_library.scan_library(library.id)
        before = _indexed(db_session)["Old/kit.zip/parts/a.stl"].id
        (nas / "New").mkdir()
        archive.rename(nas / "New" / "renamed.zip")

        summary = external_library.scan_library(library.id)

        after = _indexed(db_session)
        assert list(after) == ["New/renamed.zip/parts/a.stl"]
        moved = after["New/renamed.zip/parts/a.stl"]
        assert moved.id == before
        assert moved.path == str(nas.resolve() / "New/renamed.zip/parts/a.stl")
        assert summary["moved"] == 1 and summary["removed"] == 0
        assert _collection_path(db_session, moved) == "new/renamed-zip/parts"

    def test_a_trashed_model_is_not_indexed_again(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        archive = _drop(nas, "kit.zip", zip_bytes({"a.stl": stl("trash-a")}))
        library = make_external_library(nas, archive_mode=INDEX)
        external_library.scan_library(library.id)
        db_session.add(
            ExternalLibraryTombstone(library_id=library.id, source_key="kit.zip/a.stl")
        )
        row = _indexed(db_session)["kit.zip/a.stl"]
        row.deleted_at = row.uploaded_at
        db_session.add(row)
        db_session.commit()
        _bump(archive, zip_bytes({"a.stl": stl("trash-a"), "b.stl": stl("trash-b")}))

        external_library.scan_library(library.id)

        assert set(_indexed(db_session)) == {"kit.zip/b.stl"}

    def test_a_folder_scan_reads_only_the_archives_inside_it(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        _drop(nas / "In", "kit.zip", zip_bytes({"a.stl": stl("scope-in")}))
        outside = _drop(nas / "Out", "kit.zip", zip_bytes({"a.stl": stl("scope-out")}))
        library = make_external_library(nas, archive_mode=INDEX)
        external_library.scan_library(library.id)
        outside.unlink()

        external_library.scan_library(library.id, relative_path="In")

        assert set(_indexed(db_session)) == {"In/kit.zip/a.stl", "Out/kit.zip/a.stl"}


class TestModes:
    def test_a_source_that_lists_archives_indexes_nothing_inside(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        _drop(nas, "kit.zip", zip_bytes({"a.stl": stl("list-only")}))
        library = make_external_library(
            nas, archive_mode=ExternalLibraryArchiveMode.LIST
        )

        external_library.scan_library(library.id)

        assert _indexed(db_session) == {}

    def test_leaving_index_mode_removes_the_models(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        _drop(nas, "kit.zip", zip_bytes({"a.stl": stl("leave")}))
        library = make_external_library(nas, archive_mode=INDEX)
        external_library.scan_library(library.id)
        library.archive_mode = ExternalLibraryArchiveMode.LIST
        db_session.add(library)
        db_session.commit()

        external_library.scan_library(library.id)

        assert _indexed(db_session) == {}

    def test_returning_to_index_mode_reads_unchanged_archives_again(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        _drop(nas, "kit.zip", zip_bytes({"a.stl": stl("return")}))
        library = make_external_library(nas, archive_mode=INDEX)
        external_library.scan_library(library.id)
        library.archive_mode = ExternalLibraryArchiveMode.LIST
        db_session.add(library)
        db_session.commit()
        external_library.scan_library(library.id)
        library.archive_mode = INDEX
        db_session.add(library)
        db_session.commit()

        external_library.scan_library(library.id)

        assert set(_indexed(db_session)) == {"kit.zip/a.stl"}


class TestSourceIsUntouched:
    def test_a_read_only_share_is_byte_for_byte_unchanged(
        self, nas: Path, db_session: Session, make_external_library
    ) -> None:
        inner = seven_zip_bytes({"deep.stl": stl("ro-deep")})
        _drop(nas / "Kits", "kit.zip", zip_bytes({"a.stl": stl("ro"), "in.7z": inner}))
        before = tree_snapshot(nas)
        make_read_only(nas)
        library = make_external_library(nas, archive_mode=INDEX)

        summary = external_library.scan_library(library.id)

        assert summary["errors"] == []
        assert len(_indexed(db_session)) == 2
        make_writable(nas)
        assert tree_snapshot(nas) == before


class _Bucket:
    """A remote source holding real bytes; it records every object it reads."""

    def __init__(self, scratch: Path) -> None:
        self.scratch = scratch
        self.objects: dict[str, tuple[bytes, datetime]] = {}
        self.reads: list[str] = []
        self.complete = True

    def put(self, key: str, data: bytes, *, day: int = 1) -> None:
        self.objects[key] = (data, datetime(2026, 1, day, tzinfo=timezone.utc))

    def entry(self, key: str) -> SourceEntry:
        data, at = self.objects[key]
        return SourceEntry(key, len(data), at, etag=hashlib.md5(data).hexdigest())

    def list_page(self, _prefix: str, *, cursor: str | None, limit: int) -> SourcePage:
        return SourcePage(
            entries=tuple(self.entry(key) for key in sorted(self.objects)),
            next_cursor=None if self.complete else "next",
            complete=self.complete,
            metadata_ops=1,
        )

    @contextmanager
    def materialize(self, key: str, *, expected=None, directory=None):
        if key not in self.objects:
            raise LibrarySourceError("library_source_missing")
        actual = self.entry(key)
        if expected is not None and (
            expected.size != actual.size
            or (expected.etag is not None and expected.etag != actual.etag)
        ):
            raise LibrarySourceError("library_source_changed")
        self.reads.append(key)
        path = self.scratch / f"read-{len(self.reads)}{Path(key).suffix}"
        path.write_bytes(self.objects[key][0])
        try:
            yield SourceContent(path, actual)
        finally:
            path.unlink(missing_ok=True)


@pytest.fixture
def bucket(tmp_path: Path, db_session: Session, make_external_library, monkeypatch):
    use_local_storage(tmp_path)
    enable_feature(db_session)
    scratch = tmp_path / "remote-reads"
    scratch.mkdir()
    source = _Bucket(scratch)
    monkeypatch.setattr(remote_scan, "source_for_library", lambda _lib: source)
    library = make_external_library(
        "",
        source_kind=LibrarySourceKind.S3,
        source_prefix="models",
        archive_mode=INDEX,
        root_identity=None,
    )
    return library, source


class TestRemote:
    def test_indexes_the_models_inside_a_remote_archive(
        self, db_session: Session, bucket
    ) -> None:
        library, source = bucket
        inner = seven_zip_bytes({"deep.stl": stl("remote-deep")})
        source.put(
            "models/kits/kit.zip",
            zip_bytes({"parts/arm.stl": stl("remote-arm"), "in.7z": inner}),
        )

        summary = external_library.scan_remote_library(library.id)

        indexed = _indexed(db_session)
        assert set(indexed) == {
            "models/kits/kit.zip/parts/arm.stl",
            "models/kits/kit.zip/in.7z/deep.stl",
        }
        assert summary["added"] == 2
        assert indexed["models/kits/kit.zip/parts/arm.stl"].path.startswith("source://")
        member = db_session.exec(select(ArchiveMember)).first()
        assert member is not None and member.archive_etag is not None

    def test_an_unchanged_remote_archive_is_not_downloaded_again(
        self, db_session: Session, bucket
    ) -> None:
        library, source = bucket
        source.put("models/kit.zip", zip_bytes({"a.stl": stl("remote-same")}))
        external_library.scan_remote_library(library.id)
        before = {key: row.id for key, row in _indexed(db_session).items()}

        external_library.scan_remote_library(library.id)

        assert source.reads == ["models/kit.zip"]
        assert {key: row.id for key, row in _indexed(db_session).items()} == before

    def test_a_changed_remote_archive_is_read_again(
        self, db_session: Session, bucket
    ) -> None:
        library, source = bucket
        source.put("models/kit.zip", zip_bytes({"a.stl": stl("remote-v1")}))
        external_library.scan_remote_library(library.id)
        source.put(
            "models/kit.zip",
            zip_bytes({"a.stl": stl("remote-v1"), "b.stl": stl("remote-v2")}),
            day=2,
        )

        external_library.scan_remote_library(library.id)

        assert set(_indexed(db_session)) == {
            "models/kit.zip/a.stl",
            "models/kit.zip/b.stl",
        }

    def test_a_remote_archive_gone_at_the_end_of_an_epoch_loses_its_models(
        self, db_session: Session, bucket
    ) -> None:
        library, source = bucket
        source.put("models/kit.zip", zip_bytes({"a.stl": stl("remote-gone")}))
        source.put("models/plain.stl", stl("remote-plain"))
        external_library.scan_remote_library(library.id)
        del source.objects["models/kit.zip"]

        summary = external_library.scan_remote_library(library.id)

        assert set(_indexed(db_session)) == {"models/plain.stl"}
        assert summary["removed"] == 1

    def test_an_unfinished_epoch_keeps_an_unseen_archive(
        self, db_session: Session, bucket
    ) -> None:
        library, source = bucket
        source.put("models/kit.zip", zip_bytes({"a.stl": stl("remote-wait")}))
        external_library.scan_remote_library(library.id)
        del source.objects["models/kit.zip"]
        source.complete = False

        external_library.scan_remote_library(library.id)

        assert set(_indexed(db_session)) == {"models/kit.zip/a.stl"}

    def test_a_moved_remote_archive_keeps_its_artifacts(
        self, db_session: Session, bucket
    ) -> None:
        library, source = bucket
        data = zip_bytes({"a.stl": stl("remote-move")})
        source.put("models/old/kit.zip", data)
        external_library.scan_remote_library(library.id)
        before = _indexed(db_session)["models/old/kit.zip/a.stl"].id
        del source.objects["models/old/kit.zip"]
        source.put("models/new/kit.zip", data)

        summary = external_library.scan_remote_library(library.id)

        after = _indexed(db_session)
        assert list(after) == ["models/new/kit.zip/a.stl"]
        assert after["models/new/kit.zip/a.stl"].id == before
        assert summary["moved"] == 1 and summary["removed"] == 0

    def test_refuses_an_archive_larger_than_a_scan_slice_without_reading_it(
        self, db_session: Session, bucket, monkeypatch
    ) -> None:
        library, source = bucket
        monkeypatch.setattr(remote_slice, "SLICE_MAX_BYTES", 4096)
        source.put(
            "models/huge.zip", zip_bytes({"a.stl": stl("huge") * 8}, compress=False)
        )
        source.put("models/plain.stl", stl("remote-small"))

        external_library.scan_remote_library(library.id)

        assert "models/huge.zip" not in source.reads
        assert set(_indexed(db_session)) == {"models/plain.stl"}
        assert _skips(db_session) == {("models/huge.zip", None, "too_large")}

    def test_a_remote_source_that_lists_archives_does_not_read_them(
        self, db_session: Session, bucket
    ) -> None:
        library, source = bucket
        library.archive_mode = ExternalLibraryArchiveMode.LIST
        db_session.add(library)
        db_session.commit()
        source.put("models/kit.zip", zip_bytes({"a.stl": stl("remote-list")}))

        external_library.scan_remote_library(library.id)

        assert source.reads == []
        assert _indexed(db_session) == {}

    def test_leaving_index_mode_removes_the_remote_models(
        self, db_session: Session, bucket
    ) -> None:
        library, source = bucket
        source.put("models/kit.zip", zip_bytes({"a.stl": stl("remote-leaving")}))
        external_library.scan_remote_library(library.id)
        library.archive_mode = ExternalLibraryArchiveMode.LIST
        db_session.add(library)
        db_session.commit()

        summary = external_library.scan_remote_library(library.id)

        assert _indexed(db_session) == {}
        assert (summary["removed"], summary["error"]) == (1, None)
        assert summary["archives"] == 1
